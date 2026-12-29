"""Phase 2 gate tests: golden cases, draft, pacing, segment reuse."""
import copy
import json
import math
from pathlib import Path

import pytest

from bot.physics import (
    Bike,
    Rider,
    crr_for,
    power_at_speed,
    rider_cda,
    simulate,
    speed_at_power,
    sustainable_fraction,
)

ROOT = Path(__file__).resolve().parent.parent
CRR = json.loads((ROOT / "data" / "bikes.json").read_text())["crr"]
PREPROCESSED = json.loads((ROOT / "data" / "routes-preprocessed.json").read_text())

RIDER = Rider(weight_kg=75.0, height_cm=183.0, ftp_w=250.0)
ROAD_BIKE = Bike(mass_kg=8.0)  # reference-like: aero delta 0, Road
TT_BIKE = Bike(mass_kg=8.0, is_tt=True)


def flat_segments(km: float, surface: str = "Tarmac") -> list[dict]:
    return [
        {
            "distance_m": km * 1000.0,
            "gradient": 0.0,
            "surface": surface,
            "elevation_start_m": 0.0,
            "elevation_end_m": 0.0,
        }
    ]


# --- Golden cases (independent Newton calculation, hardcoded) ---

def test_flat_250w_golden():
    v = speed_at_power(250.0, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.0)
    assert v == pytest.approx(10.062384178688937, abs=1e-6)


def test_flat_250w_draft_golden():
    v = speed_at_power(250.0, cda=0.35, mass_kg=80.0, crr=0.004,
                       gradient=0.0, draft=True)
    assert v == pytest.approx(11.266956121398305, abs=1e-6)


def test_draft_saving_flat_40kmh_over_50w():
    v = 40.0 / 3.6
    saving = power_at_speed(v, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.0) - \
        power_at_speed(v, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.0, draft=True)
    assert saving == pytest.approx(88.22016460905354, abs=1e-6)
    assert saving > 50.0


def test_draft_saving_10pct_climb_under_3w():
    v = speed_at_power(250.0, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.10)
    assert v == pytest.approx(3.0065443584206237, abs=1e-6)
    saving = power_at_speed(v, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.10) - \
        power_at_speed(v, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.10, draft=True)
    assert saving == pytest.approx(1.7478261771456403, abs=1e-6)
    assert saving < 3.0


def test_dirt_flat_250w_golden():
    v = speed_at_power(250.0, cda=0.35, mass_kg=80.0, crr=0.016, gradient=0.0)
    assert v == pytest.approx(8.693288265368437, abs=1e-6)


def test_power_speed_round_trip():
    for power in (100.0, 200.0, 250.0, 350.0):
        for gradient in (-0.05, 0.0, 0.05, 0.10):
            v = speed_at_power(power, cda=0.35, mass_kg=80.0, crr=0.004,
                               gradient=gradient)
            assert power_at_speed(v, cda=0.35, mass_kg=80.0, crr=0.004,
                                  gradient=gradient) == pytest.approx(power, abs=1e-6)


def test_speed_monotonic_in_power():
    speeds = [
        speed_at_power(p, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.03)
        for p in (50.0, 100.0, 150.0, 200.0, 250.0, 300.0, 400.0)
    ]
    assert speeds == sorted(speeds)
    assert len(set(speeds)) == len(speeds)


def test_rider_cda_reference():
    assert rider_cda(75.0, 183.0) == pytest.approx(0.3066683800044066, abs=1e-9)
    assert rider_cda(75.0, 183.0) == pytest.approx(0.307, abs=0.005)


def test_crr_lookup_and_unknown():
    assert crr_for(CRR, "Tarmac", "Road") == 0.004
    assert crr_for(CRR, "Dirt", "Gravel") == 0.009
    assert crr_for(CRR, "Snow", "MTB") == 0.014
    with pytest.raises(ValueError):
        crr_for(CRR, "Lava", "Road")
    with pytest.raises(ValueError):
        crr_for(CRR, "Tarmac", "Trike")


# --- Pacing curve ---

@pytest.mark.parametrize("duration_s,expected", [
    (0.0, 0.90), (1800.0, 0.90), (1801.0, 0.87), (3600.0, 0.87),
    (3601.0, 0.84), (5400.0, 0.84), (5401.0, 0.82), (7200.0, 0.82),
    (7201.0, 0.80), (10_000.0, 0.80),
])
def test_sustainable_fraction_bands(duration_s, expected):
    assert sustainable_fraction(duration_s) == expected


# --- simulate() on synthetic routes ---

def test_race_flat_10km_uses_90pct_and_draft():
    result = simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR, mode="race")
    assert result["fraction_ftp"] == 0.90
    assert result["power_w"] == pytest.approx(225.0)
    assert result["draft_applied"] is True
    assert result["pacing_iterations"] <= 10
    assert result["distance_m"] == pytest.approx(10_000.0)
    assert result["surface_km"] == pytest.approx({"Tarmac": 10.0})
    assert len(result["per_segment"]) == 1


def test_tt_mode_all_out_no_draft():
    result = simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR, mode="tt")
    assert result["fraction_ftp"] == 1.0
    assert result["power_w"] == pytest.approx(250.0)
    assert result["draft_applied"] is False
    # With no draft in either mode (TT frame), all-out TT beats the
    # sustainable race pace. On the flat, race draft outweighs the
    # 90% vs 100% FTP difference, so a drafted road bike is faster
    # than a TT bike at FTP — that is the draft model working.
    tt_bike_tt = simulate(flat_segments(10.0), RIDER, TT_BIKE, CRR, mode="tt")
    tt_bike_race = simulate(flat_segments(10.0), RIDER, TT_BIKE, CRR, mode="race")
    assert tt_bike_tt["time_s"] < tt_bike_race["time_s"]
    assert simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR,
                    mode="race")["time_s"] < result["time_s"]


def test_tt_frame_gets_no_draft_in_race():
    result = simulate(flat_segments(10.0), RIDER, TT_BIKE, CRR, mode="race")
    assert result["draft_applied"] is False


def test_crr_slows_on_dirt():
    tarmac = simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR, mode="tt")
    dirt = simulate(flat_segments(10.0, "Dirt"), RIDER, ROAD_BIKE, CRR, mode="tt")
    assert dirt["time_s"] > tarmac["time_s"]


def test_gravel_wheel_category_beats_road_on_dirt():
    road = simulate(flat_segments(10.0, "Dirt"), RIDER, ROAD_BIKE, CRR, mode="tt")
    gravel = simulate(flat_segments(10.0, "Dirt"), RIDER,
                      Bike(mass_kg=8.0, wheel_category="Gravel"), CRR, mode="tt")
    assert gravel["time_s"] < road["time_s"]


def test_surge_default_saves_time():
    result = simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR,
                      mode="race", surge={})
    assert result["surge"]["duration_s"] == 30
    assert result["surge"]["power_w"] == pytest.approx(225.0 * 1.15)
    assert result["surge"]["time_saved_s"] > 0.0
    assert result["surge"]["time_s"] < result["time_s"]


def test_surge_power_capped_at_1_1x_ftp():
    result = simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR,
                      mode="race", surge={"duration_s": 30, "bonus_fraction": 0.5})
    assert result["surge"]["power_w"] == pytest.approx(1.10 * 250.0)


@pytest.mark.parametrize("duration_s", [5, 121, 0])
def test_surge_duration_out_of_range_raises(duration_s):
    with pytest.raises(ValueError):
        simulate(flat_segments(10.0), RIDER, ROAD_BIKE, CRR,
                 mode="race", surge={"duration_s": duration_s})


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        simulate([], RIDER, ROAD_BIKE, CRR)
    with pytest.raises(ValueError):
        simulate(flat_segments(1.0), RIDER, ROAD_BIKE, CRR, mode="crit")
    with pytest.raises(ValueError):
        speed_at_power(-1.0, cda=0.35, mass_kg=80.0, crr=0.004, gradient=0.0)


# --- Real snapshot routes ---

def test_alpe_du_zwift_race_and_tt():
    entry = PREPROCESSED["alpe-du-zwift"]
    segments = entry["segments"]
    assert segments
    race = simulate(segments, RIDER, ROAD_BIKE, CRR, mode="race")
    tt = simulate(segments, RIDER, ROAD_BIKE, CRR, mode="tt")
    assert race["distance_m"] == pytest.approx(entry["distance_m"], abs=1e-6)
    assert race["time_s"] > tt["time_s"]  # TT all-out beats sustainable race pace
    assert race["pacing_iterations"] <= 10
    assert len(race["per_segment"]) == len(segments)
    assert sum(race["surface_km"].values()) == pytest.approx(
        entry["distance_m"] / 1000.0, abs=1e-6)
    assert race["avg_speed_kmh"] == pytest.approx(
        race["distance_m"] / race["time_s"] * 3.6, rel=1e-9)


def test_segment_list_reused_unchanged_across_bikes():
    segments = PREPROCESSED["alpe-du-zwift"]["segments"]
    snapshot = copy.deepcopy(segments)
    simulate(segments, RIDER, ROAD_BIKE, CRR, mode="race")
    simulate(segments, RIDER, Bike(mass_kg=6.5, aero_delta_m2=-0.02,
                                   wheel_category="Gravel"), CRR, mode="tt")
    assert segments == snapshot


def test_all_streamed_routes_simulate():
    """Every streamed route/segment simulates without error in both modes."""
    for slug, entry in PREPROCESSED.items():
        if not entry["segments"]:
            continue
        for mode in ("race", "tt"):
            result = simulate(entry["segments"], RIDER, ROAD_BIKE, CRR, mode=mode)
            assert math.isfinite(result["time_s"]) and result["time_s"] > 0
            assert result["distance_m"] == pytest.approx(entry["distance_m"], abs=1e-6)
