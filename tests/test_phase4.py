"""Phase 4 gate tests: store, catalog, visuals, service, command registration.

End-to-end scenario (without a Discord gateway): set profile -> race_plan
-> top 5 + expected duration + surge panel; visuals render with and
without a stream; no network imports in the bot layers.
"""
import json
from pathlib import Path

import pytest

from bot.catalog import EntryNotFoundError, NoStreamError, find_entry, load_catalog
from bot.physics import Rider
from bot.service import (bike_ranking, compare_setups, format_duration, race_plan,
                         route_info, route_overview)
from bot.store import get_profile, profile_to_rider, set_profile
from bot.visuals import elevation_profile, pacing_chart, schematic_map, surface_breakdown

DATA = Path(__file__).resolve().parent.parent / "data"
CATALOG = load_catalog(DATA)
RIDER = Rider(weight_kg=75, height_cm=183, ftp_w=250)


def _is_png(buf) -> bool:
    return buf.getvalue()[:8] == b"\x89PNG\r\n\x1a\n" and len(buf.getvalue()) > 1000


# --- Store ---------------------------------------------------------------

def test_store_roundtrip_and_upsert(tmp_path):
    db = tmp_path / "profiles.db"
    assert get_profile(db, 42) is None
    set_profile(db, 42, 75, 183, 250)
    profile = get_profile(db, 42)
    assert profile == {"user_id": 42, "weight_kg": 75.0, "height_cm": 183.0, "ftp_w": 250.0}
    set_profile(db, 42, 80, 180, 300)  # upsert, not duplicate
    assert get_profile(db, 42)["ftp_w"] == 300.0
    assert profile_to_rider(get_profile(db, 42)) == Rider(80, 180, 300)


@pytest.mark.parametrize("args", [(10, 183, 250), (75, 100, 250), (75, 183, 10), (75, 183, 999)])
def test_store_rejects_implausible_values(tmp_path, args):
    with pytest.raises(ValueError):
        set_profile(tmp_path / "p.db", 1, *args)


# --- Catalog -------------------------------------------------------------

def test_find_entry_by_slug_name_and_substring():
    assert find_entry(CATALOG, "alpe-du-zwift")["slug"] == "alpe-du-zwift"
    assert find_entry(CATALOG, "Alpe du Zwift")["slug"] == "alpe-du-zwift"
    assert find_entry(CATALOG, "big flat")["slug"] == "big-flat-8"
    with pytest.raises(EntryNotFoundError):
        find_entry(CATALOG, "definitely-not-a-route-xyz")


def test_no_stream_entry_has_no_segments():
    entry = find_entry(CATALOG, "country-sprint")
    assert entry["stream"] is None
    with pytest.raises(NoStreamError):
        from bot.catalog import get_segments
        get_segments(CATALOG, entry)


# --- Visuals -------------------------------------------------------------

def test_gradient_color_buckets():
    from bot.visuals.charts import gradient_color
    assert gradient_color(-0.10) == "#2166ac"  # steep descent
    assert gradient_color(-0.03) == "#92c5de"
    assert gradient_color(0.0) == "#4daf4a"    # flat
    assert gradient_color(0.03) == "#fee08b"
    assert gradient_color(0.06) == "#fdae61"
    assert gradient_color(0.12) == "#d73027"   # steep climb


def test_visuals_render_with_stream():
    entry = find_entry(CATALOG, "alpe-du-zwift")
    assert _is_png(elevation_profile(entry["stream"], "Alpe du Zwift", entry["meta"]))
    assert _is_png(schematic_map(entry["stream"], "Alpe du Zwift", entry["meta"]))
    assert _is_png(surface_breakdown({"Tarmac": 12.2}, "Alpe du Zwift"))


def test_visuals_render_without_stream():
    entry = find_entry(CATALOG, "country-sprint")
    assert entry["stream"] is None
    assert _is_png(elevation_profile(None, "Country Sprint", entry["meta"]))
    assert _is_png(schematic_map(None, "Country Sprint", entry["meta"]))
    assert _is_png(surface_breakdown(None, "Country Sprint"))


def test_route_overview_data_and_render_with_stream():
    from bot.visuals import build_route_overview
    ov = route_overview(CATALOG, RIDER, "climb-control")
    assert ov["name"] == "Climb Control"
    assert ov["world_name"] == "Watopia"
    assert ov["lead_in_km"] == pytest.approx(0.301)
    assert [s["number"] for s in ov["segments_on_route"]] == [1, 2, 3, 4]
    assert ov["segments_on_route"][0]["name"] == "Acropolis Sprint"  # no " Rev." suffix
    assert ov["material"]["frame_name"] and ov["material"]["frame_level"]
    assert ov["material"]["wheelset_name"] and ov["material"]["wheelset_level"]
    assert ov["surface_km"] and sum(ov["surface_km"].values()) == pytest.approx(23.66, abs=0.1)
    assert _is_png(build_route_overview(ov))


def test_route_overview_render_without_stream():
    from bot.visuals import build_route_overview
    ov = route_overview(CATALOG, RIDER, "country-sprint")
    assert ov["stream"] is None and ov["material"] is None and ov["surface_km"] == {}
    assert _is_png(build_route_overview(ov))


def test_pacing_chart_from_simulation():
    plan = race_plan(CATALOG, RIDER, "big-flat-8", mode="race")
    assert _is_png(pacing_chart(plan["top_sim"], "Big Flat 8"))


# --- Service / end-to-end scenario ---------------------------------------

def test_end_to_end_profile_to_race(tmp_path):
    # Set profile, then /race equivalent: top 5 + duration + surge panel.
    db = tmp_path / "profiles.db"
    set_profile(db, 7, 75, 183, 250)
    rider = profile_to_rider(get_profile(db, 7))
    plan = race_plan(CATALOG, rider, "Big Flat 8", mode="race")
    assert len(plan["ranking"]) == 5
    assert plan["top_sim"]["time_s"] > 0
    assert plan["top_sim"]["surge"] is not None
    assert plan["top_sim"]["surge"]["time_saved_s"] > 0
    assert plan["top_sim"]["draft_applied"] is True
    assert format_duration(plan["top_sim"]["time_s"]).count(":") == 1


def test_race_tt_mode_no_draft_and_differs():
    race = race_plan(CATALOG, RIDER, "big-flat-8", mode="race")
    tt = race_plan(CATALOG, RIDER, "big-flat-8", mode="tt")
    assert tt["top_sim"]["draft_applied"] is False
    assert tt["top_sim"]["fraction_ftp"] == pytest.approx(1.0)
    assert (race["ranking"][0]["frame"], race["ranking"][0]["wheelset"]) != \
           (tt["ranking"][0]["frame"], tt["ranking"][0]["wheelset"])


def test_bike_ranking_and_route_info():
    assert len(bike_ranking(CATALOG, RIDER, "jungle-circuit")["ranking"]) == 5
    info = route_info(CATALOG, "country-sprint")
    assert info["has_stream"] is False and info["surface_km"] is None
    assert route_info(CATALOG, "alpe-du-zwift")["surface_km"]


def test_compare_setups_reports_faster_frame():
    result = compare_setups(CATALOG, RIDER, "big-flat-8",
                            "Zwift Steel", "Specialized S-Works Tarmac SL9",
                            "Zwift Baseline Wheels")
    assert result["delta_s"] != 0
    assert result["a"]["sim"]["time_s"] > result["b"]["sim"]["time_s"]  # aero frame wins on flat


def test_race_rejects_no_stream_entry():
    with pytest.raises(NoStreamError):
        race_plan(CATALOG, RIDER, "country-sprint")


# --- Command registration / no network -----------------------------------

def test_all_commands_registered():
    from bot.commands.handlers import ZwiftCog
    names = {c.name for c in ZwiftCog.__cog_app_commands__}
    assert names == {"profile", "route", "race", "bike", "compare"}
    profile = next(c for c in ZwiftCog.__cog_app_commands__ if c.name == "profile")
    assert {s.name for s in profile.commands} == {"set", "show"}


def test_bot_layers_make_no_network_calls():
    root = Path(__file__).resolve().parent.parent / "bot"
    for path in root.rglob("*.py"):
        text = path.read_text()
        assert "import requests" not in text and "urllib" not in text, path
        assert "http://" not in text and "https://" not in text, path
