"""Phase 3 gate tests: calibration + ranking.

Loads the generated snapshot (data/bikes.json, data/routes-preprocessed.json)
and checks calibration round-trip fidelity, archetype rankings, and
aggregation fidelity. Run with: pytest tests/test_strategy.py
"""
import copy
import json
from pathlib import Path

import pytest

import bot.strategy.calibration as calibration_module
from bot.physics import Rider, rider_cda, simulate
from bot.strategy.calibration import (
    BASELINE_MASS_KG,
    BASELINE_SYSTEM_MASS_KG,
    CLIMB_GRADIENT,
    build_bike,
    calibrate,
    invert_component,
)
from bot.strategy.ranking import aggregate_segments, rank_setups

DATA = Path(__file__).resolve().parent.parent / "data"
BIKES = json.loads((DATA / "bikes.json").read_text())
ROUTES = json.loads((DATA / "routes-preprocessed.json").read_text())
CAL = calibrate(BIKES)
RIDER = Rider(weight_kg=75, height_cm=183, ftp_w=250)


def _saved(dcda, dmass, gradient):
    cda_base = rider_cda(75, 183)
    from bot.physics import speed_at_power

    # System mass (rider + bike): gravity/rolling act on the total.
    vb = speed_at_power(300, cda=cda_base, mass_kg=BASELINE_SYSTEM_MASS_KG, crr=0.004, gradient=gradient)
    vc = speed_at_power(300, cda=cda_base + dcda, mass_kg=BASELINE_SYSTEM_MASS_KG + dmass, crr=0.004, gradient=gradient)
    return 3600 * (1 - vb / vc)


def _frame_entry(name):
    return next(f for f in BIKES["frames"] if f["name"] == name)


def _wheel_entry(key_prefix):
    return next(w for w in BIKES["wheelsets"] if w["key"].startswith(key_prefix))


# --- Calibration -------------------------------------------------------

def test_calibration_counts_and_exclusions():
    assert len(CAL["frames"]) == 139  # 145 minus 6 MTB (wheel-Crr confound)
    assert len(CAL["wheelsets"]) == 73
    assert all(cal["type"] not in ("Halo Road", "Halo TT", "Recumbent", "Funny", "MTB")
               for cal in CAL["frames"].values())
    # Duplicate names are distinct ids (Cervelo P5 2015 and 2026).
    p5 = [cal for cal in CAL["frames"].values() if cal["name"] == "Cervelo P5"]
    assert len(p5) == 2


def test_uncalibratable_mtb_measurements_are_omitted(monkeypatch):
    monkeypatch.setattr(calibration_module, "EXCLUDED_FRAME_TYPES", set())
    calibration = calibrate(BIKES)
    assert not any(frame["type"] == "MTB" for frame in calibration["frames"].values())

    mtb = next(
        frame for frame in BIKES["frames"]
        if (frame.get("zi") or {}).get("type") == "MTB"
    )
    stage5 = next(
        row for row in mtb["zi"]["detail"]["performance"] if row["label"] == "Stage 5"
    )
    with pytest.raises(ValueError, match="cannot be fit within calibration bounds"):
        invert_component(stage5["flat_s_per_hour"], stage5["climb_s_per_hour"])


def test_reference_setup_is_identity():
    bike = build_bike(_frame_entry("Zwift Steel"), _wheel_entry("baseline|"), CAL)
    assert bike.mass_kg == pytest.approx(10.0)
    assert bike.aero_delta_m2 == pytest.approx(0.0)
    assert bike.wheel_category == "Road"
    assert bike.is_tt is False


def test_inversion_round_trips_all_components():
    for cal in list(CAL["frames"].values()) + list(CAL["wheelsets"].values()):
        assert abs(_saved(cal["d_cda"], cal["d_mass"], 0.0) - cal["flat_s_per_hour"]) < 0.01
        assert abs(_saved(cal["d_cda"], cal["d_mass"], CLIMB_GRADIENT) - cal["climb_s_per_hour"]) < 0.01


def test_invert_component_recovers_known_delta():
    dcda, dmass = invert_component(_saved(-0.01, -1.0, 0.0), _saved(-0.01, -1.0, CLIMB_GRADIENT))
    assert dcda == pytest.approx(-0.01, abs=1e-4)
    assert dmass == pytest.approx(-1.0, abs=1e-3)


def test_build_bike_rejects_uncalibrated():
    unmatched = next(f for f in BIKES["frames"] if not f["zi_matched"])
    with pytest.raises(ValueError):
        build_bike(unmatched, _wheel_entry("baseline|"), CAL)


def test_gravel_wheelsets_are_exactly_the_eight():
    gravel_keys = {
        key for key, cal in CAL["wheelsets"].items() if cal["wheel_category"] == "Gravel"
    }
    assert gravel_keys == {
        "sixtyfour|Wheel_BlackInc642026",      # BlackInc SIXTY FOUR
        "terraaeroclx|Wheel_RovalTerraAeroCLX",  # Roval Terra Aero CLX
        "303xplrsw|Wheel_Zipp303XPLR",         # Zipp 303 XPLR SW
        "25gr|Wheel_Reserve25GR",              # Reserve 25 GR
        "g23|Wheel_EnveG23",                   # Enve G23
        "ar35|Wheel_CadexAR35",                # Cadex AR 35
        "terraclx|Wheel_RovalTerraCLX",        # Roval Terra CLX
        "gravel|Wheel_ZwiftGravel",            # Zwift Gravel
    }


def test_build_bike_rejects_gravel_wheel_on_road_frame():
    with pytest.raises(ValueError, match="Incompatible setup"):
        build_bike(_frame_entry("Zwift Steel"), _wheel_entry("terraaeroclx|"), CAL)
    with pytest.raises(ValueError, match="Incompatible setup"):
        build_bike(_frame_entry("Specialized S-Works Tarmac SL9"),
                   _wheel_entry("sixtyfour|"), CAL)
    # Gravel wheel on a gravel frame is fine; road wheel on any frame is fine.
    assert build_bike(_frame_entry("Canyon Grail"),
                      _wheel_entry("terraaeroclx|"), CAL).wheel_category == "Gravel"
    assert build_bike(_frame_entry("Canyon Grail"),
                      _wheel_entry("baseline|"), CAL).wheel_category == "Road"


# --- Aggregation -------------------------------------------------------

def test_aggregation_preserves_surface_and_time():
    segments = ROUTES["jungle-circuit"]["segments"]
    aggregated = aggregate_segments(segments)
    assert len(aggregated) < len(segments)
    bike = build_bike(_frame_entry("Zwift Steel"), _wheel_entry("baseline|"), CAL)
    full = simulate(segments, RIDER, bike, BIKES["crr"])
    agg = simulate(aggregated, RIDER, bike, BIKES["crr"])
    assert abs(agg["time_s"] - full["time_s"]) < 0.5
    for surface, km in full["surface_km"].items():
        assert agg["surface_km"][surface] == pytest.approx(km, abs=1e-6)


def test_ranking_does_not_mutate_segments():
    segments = copy.deepcopy(ROUTES["big-flat-8"]["segments"])
    snapshot = copy.deepcopy(segments)
    rank_setups(segments, RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    assert segments == snapshot


# --- Archetype gates ---------------------------------------------------

def test_alpe_top5_are_light():
    top = rank_setups(ROUTES["alpe-du-zwift"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    assert len(top) == 5
    # System-mass inversion at 8.5% (Alpe test gradient): the Aethos
    # is the lightest calibrated frame and wins, as on ZwiftInsider.
    assert top[0]["frame"] == "Specialized Aethos S-Works"
    for entry in top:
        cal = next(c for c in CAL["frames"].values() if c["name"] == entry["frame"])
        assert cal["d_mass"] < -1.0  # light frames only
        assert not cal["is_tt"]


def test_flat_race_top5_are_aero():
    top = rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    assert "Disc" in top[0]["wheelset"]
    cal = next(c for c in CAL["frames"].values() if c["name"] == top[0]["frame"])
    assert cal["d_cda"] < -0.015
    assert all(e["draft_applied"] for e in top)


def test_jungle_top5_favour_gravel_wheels():
    top = rank_setups(ROUTES["jungle-circuit"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    gravel_names = {
        w["front"]["name"]
        for w in BIKES["wheelsets"]
        if CAL["wheelsets"].get(w["key"], {}).get("wheel_category") == "Gravel"
    }
    assert sum(1 for e in top if e["wheelset"] in gravel_names) >= 4


def test_ranking_never_pairs_gravel_wheels_with_non_gravel_frames():
    gravel_wheels = {
        w["front"]["name"]
        for w in BIKES["wheelsets"]
        if CAL["wheelsets"].get(w["key"], {}).get("wheel_category") == "Gravel"
    }
    gravel_frames = {cal["name"] for cal in CAL["frames"].values() if cal["type"] == "Gravel"}
    for slug in ("jungle-circuit", "climb-control"):
        for rider in (RIDER, Rider(weight_kg=75, height_cm=183, ftp_w=100)):
            top = rank_setups(ROUTES[slug]["segments"], rider, BIKES, CAL, BIKES["crr"], mode="race")
            for entry in top:
                if entry["wheelset"] in gravel_wheels:
                    assert entry["frame"] in gravel_frames, entry
    # Non-vacuous: Jungle's top 5 really do use gravel wheels.
    top = rank_setups(ROUTES["jungle-circuit"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    assert any(e["wheelset"] in gravel_wheels for e in top)


def test_tt_mode_uses_tt_frames_and_no_draft():
    top = rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="tt")
    assert all(not e["draft_applied"] for e in top)
    assert all(e["fraction_ftp"] == pytest.approx(1.0) for e in top)
    cal = next(c for c in CAL["frames"].values() if c["name"] == top[0]["frame"])
    assert cal["is_tt"]


def test_race_and_tt_rankings_differ_on_flat():
    race = rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    tt = rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="tt")
    assert (race[0]["frame"], race[0]["wheelset"]) != (tt[0]["frame"], tt[0]["wheelset"])


def test_gains_are_monotonic_and_reference_positive():
    top = rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="race")
    assert top[0]["gain_vs_best_s"] == pytest.approx(0.0)
    assert all(top[i]["gain_vs_best_s"] <= top[i + 1]["gain_vs_best_s"] for i in range(4))
    assert all(e["gain_vs_reference_s"] > 0 for e in top)


def test_ranking_works_on_segments_and_routes():
    # alpe-du-zwift is a segment entry; jungle-circuit is a route entry.
    assert ROUTES["alpe-du-zwift"]["kind"] == "segment"
    assert ROUTES["jungle-circuit"]["kind"] == "route"
    for slug in ("alpe-du-zwift", "jungle-circuit"):
        top = rank_setups(ROUTES[slug]["segments"], RIDER, BIKES, CAL, BIKES["crr"])
        assert len(top) == 5


def test_rank_setups_rejects_bad_mode():
    with pytest.raises(ValueError):
        rank_setups(ROUTES["big-flat-8"]["segments"], RIDER, BIKES, CAL, BIKES["crr"], mode="crit")
