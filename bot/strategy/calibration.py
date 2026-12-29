"""Calibrate ZwiftInsider performance charts into physics Bike inputs.

ZwiftInsider detail pages embed a Google-Charts performance table:
seconds saved per hour vs a baseline setup, for a 75 kg / 183 cm rider
at 300 W on tarmac (see ``data/bikes.json`` ``zi.detail.performance``).

* Frames: rows ``Stage 0``..``Stage 5``. Stage 5 is the max-upgraded
  frame vs the Stage 5 baseline frame (Zwift Carbon for road/gravel/MTB,
  Zwift TT for TT), on the same wheels. ZIMetrics are also Stage 5.
* Wheels: rows ``Road`` / ``TT`` vs the 32mm Carbon wheelset on a
  Stage 0 Zwift Carbon / Zwift TT frame. Gravel wheelsets have a single
  ``Gravel Frame on Pavement`` row.

Calibration inverts each component's (flat, climb) seconds-saved pair
into a (delta CdA, delta mass) pair with :func:`invert_component`,
against a canonical baseline setup (``BASELINE_MASS_KG`` bike mass,
CdA delta 0). Gravity and rolling resistance act on rider + bike, so
the inversion evaluates speeds at the system mass
(``TEST_WEIGHT_KG + BASELINE_MASS_KG``); ``d_mass`` is still a
bike-mass delta, since the rider mass is constant. Using bike mass
alone understates gravity ~9x and compresses every mass delta toward
zero (e.g. Alta 3532 came out +0.28 kg instead of -0.30 kg).

ZwiftInsider's climb test is Alpe du Zwift (8.5% average gradient,
12.2 km) at 75 kg / 183 cm / 300 W, so ``CLIMB_GRADIENT`` is 0.085.
The constant-gradient model is an approximation of the real Alpe
profile, but with system mass it reproduces an Alpe-profile inversion
to ~0.03 kg on the checked components. See phase-3-audit.md.

A complete setup's ``Bike`` is then the sum of its frame and wheel
deltas, re-referenced to the frozen reference setup (Zwift Steel
Stage 5 + Baseline Wheels, ``REFERENCE_MASS_KG``). Only matched,
calibrated components are rankable; halo/recumbent/funny frames are
excluded because ZwiftInsider cannot separate their bundled wheels
from the frame, and MTB frames are excluded because ZwiftInsider
tests them on tarmac with MTB wheelsets, confounding frame with
wheel Crr. Their measurements cannot be fit by the road-Crr calibration
model and are omitted rather than approximated at a mass bound.

Compatibility: gravel wheelsets (ZwiftInsider ``type == "Gravel"`` —
BlackInc SIXTY FOUR, Roval Terra Aero CLX, Zipp 303 XPLR SW,
Reserve 25 GR, Enve G23, Cadex AR 35, Roval Terra CLX, Zwift Gravel)
may only be combined with gravel frames (``type == "Gravel"``).
``build_bike`` raises on any other pairing; ranking filters them out.
Road wheels may be used on any frame type.
"""
from __future__ import annotations

import math

from bot.physics import Bike, rider_cda, speed_at_power

# ZwiftInsider test conditions.
TEST_WEIGHT_KG = 75.0
TEST_HEIGHT_CM = 183.0
TEST_POWER_W = 300.0
TEST_CRR = 0.004  # Tarmac / Road

# Canonical baseline for inversion: Stage 5 Zwift Carbon + 32mm Carbon
# (frames) / 32mm Carbon on a Stage 0 frame (wheels). Absolute mass is
# an anchor assumption; only deltas are observable from the charts.
BASELINE_MASS_KG = 9.0

# Frozen reference setup for Bike.aero_delta_m2 / mass reporting.
REFERENCE_FRAME_NAME = "Zwift Steel"
REFERENCE_WHEELSET_FRONT_NAME = "Zwift Zwift Baseline Wheels"
REFERENCE_MASS_KG = 10.0

# ZwiftInsider climb test: Alpe du Zwift, 8.5% average gradient
# (zwiftinsider.com/rider-weight-speed, /wkg-tests, /charts-wheels).
CLIMB_GRADIENT = 0.085

# System mass for inversion: rider + canonical baseline bike.
BASELINE_SYSTEM_MASS_KG = TEST_WEIGHT_KG + BASELINE_MASS_KG

# Frames whose ZI performance cannot be separated from bundled wheels
# (Halo/Recumbent/Funny) or from MTB wheel Crr on tarmac (MTB).
EXCLUDED_FRAME_TYPES = {"Halo Road", "Halo TT", "Recumbent", "Funny", "MTB"}

_DCDA_BOUNDS = (-0.08, 0.08)
_DMASS_BOUNDS = (-6.0, 6.0)


def _target_speed(baseline_speed: float, saved_s_per_hour: float) -> float:
    """Speed needed to save ``saved_s_per_hour`` over the distance the
    baseline covers in one hour: saved = 3600 * (1 - v_base / v)."""
    factor = 1.0 - saved_s_per_hour / 3600.0
    if factor <= 0:
        raise ValueError(f"saved_s_per_hour {saved_s_per_hour} impossible")
    return baseline_speed / factor


def _solve_dcda_for_flat(
    target_speed: float, mass_kg: float, *, cda_base: float
) -> float:
    """CdA delta that yields ``target_speed`` on the flat at test power."""
    lo, hi = _DCDA_BOUNDS
    v_lo = speed_at_power(
        TEST_POWER_W, cda=cda_base + lo, mass_kg=mass_kg, crr=TEST_CRR, gradient=0.0
    )
    v_hi = speed_at_power(
        TEST_POWER_W, cda=cda_base + hi, mass_kg=mass_kg, crr=TEST_CRR, gradient=0.0
    )
    if not (v_hi <= target_speed <= v_lo):
        raise ValueError(
            f"flat target speed {target_speed} outside CdA bounds "
            f"[{v_hi}, {v_lo}] at mass {mass_kg}"
        )
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        v = speed_at_power(
            TEST_POWER_W, cda=cda_base + mid, mass_kg=mass_kg, crr=TEST_CRR, gradient=0.0
        )
        if v > target_speed:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def invert_component(
    flat_s_per_hour: float,
    climb_s_per_hour: float,
    *,
    gradient: float = CLIMB_GRADIENT,
    baseline_mass_kg: float = BASELINE_SYSTEM_MASS_KG,
) -> tuple[float, float]:
    """Invert (flat, climb) seconds saved per hour into (delta CdA,
    delta mass) vs the canonical baseline setup.

    ``baseline_mass_kg`` is the *system* mass (rider + baseline bike);
    the returned ``d_mass`` is a bike-mass delta. Nested bisection:
    for each candidate delta mass, solve delta CdA from the flat
    equation, then bisect delta mass on the climb residual (monotone
    decreasing in mass over the search bounds). Raises ``ValueError``
    when the measurements cannot be fit within the calibration bounds.
    """
    cda_base = rider_cda(TEST_WEIGHT_KG, TEST_HEIGHT_CM)
    v_flat_base = speed_at_power(
        TEST_POWER_W, cda=cda_base, mass_kg=baseline_mass_kg, crr=TEST_CRR, gradient=0.0
    )
    v_climb_base = speed_at_power(
        TEST_POWER_W,
        cda=cda_base,
        mass_kg=baseline_mass_kg,
        crr=TEST_CRR,
        gradient=gradient,
    )
    v_flat_t = _target_speed(v_flat_base, flat_s_per_hour)
    v_climb_t = _target_speed(v_climb_base, climb_s_per_hour)

    def climb_residual(dmass: float) -> float:
        dcda = _solve_dcda_for_flat(v_flat_t, baseline_mass_kg + dmass, cda_base=cda_base)
        v = speed_at_power(
            TEST_POWER_W,
            cda=cda_base + dcda,
            mass_kg=baseline_mass_kg + dmass,
            crr=TEST_CRR,
            gradient=gradient,
        )
        return v - v_climb_t

    lo, hi = _DMASS_BOUNDS
    r_lo, r_hi = climb_residual(lo), climb_residual(hi)
    if r_lo == 0.0:
        return _solve_dcda_for_flat(v_flat_t, baseline_mass_kg + lo, cda_base=cda_base), lo
    if r_hi == 0.0:
        return _solve_dcda_for_flat(v_flat_t, baseline_mass_kg + hi, cda_base=cda_base), hi
    if (r_lo > 0) == (r_hi > 0):
        raise ValueError(
            "component measurements cannot be fit within calibration bounds "
            f"(mass residuals {r_lo:.6g}, {r_hi:.6g})"
        )
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        r = climb_residual(mid)
        if (r > 0) == (r_lo > 0):
            lo, r_lo = mid, r
        else:
            hi = mid
    dmass = 0.5 * (lo + hi)
    return _solve_dcda_for_flat(v_flat_t, baseline_mass_kg + dmass, cda_base=cda_base), dmass


def _frame_stage5(frame_entry: dict) -> tuple[float, float] | None:
    detail = (frame_entry.get("zi") or {}).get("detail") or {}
    for row in detail.get("performance") or []:
        if row["label"] == "Stage 5":
            return row["flat_s_per_hour"], row["climb_s_per_hour"]
    return None


def _wheel_row(wheelset_entry: dict, label: str) -> tuple[float, float] | None:
    detail = (wheelset_entry.get("zi") or {}).get("detail") or {}
    for row in detail.get("performance") or []:
        if row["label"] == label:
            return row["flat_s_per_hour"], row["climb_s_per_hour"]
    return None


def calibrate(bikes_data: dict) -> dict:
    """Calibrate every matched frame/wheelset in ``bikes.json`` data.

    Returns ``{"frames": {name: {...}}, "wheelsets": {key: {...}},
    "reference": {...}}`` with per-component ``d_cda`` / ``d_mass``
    vs the canonical baseline, plus the reference setup's deltas.
    Unmatched or uncalibratable entries are omitted (not invented).
    """
    frames: dict[str, dict] = {}
    for entry in bikes_data["frames"]:
        if not entry.get("zi_matched"):
            continue
        zi = entry["zi"]
        if zi["type"] in EXCLUDED_FRAME_TYPES:
            continue
        stage5 = _frame_stage5(entry)
        if stage5 is None:
            continue
        try:
            d_cda, d_mass = invert_component(*stage5)
        except ValueError:
            continue
        # Key by id: duplicate names exist (e.g. Cervelo P5 2015/2026).
        frames[str(entry["id"])] = {
            "name": entry["name"],
            "d_cda": d_cda,
            "d_mass": d_mass,
            "is_tt": bool(entry["isTT"]),
            "type": zi["type"],
            "flat_s_per_hour": stage5[0],
            "climb_s_per_hour": stage5[1],
        }

    wheelsets: dict[str, dict] = {}
    for entry in bikes_data["wheelsets"]:
        if not entry.get("zi_matched"):
            continue
        zi = entry["zi"]
        # Road row is the primary calibration (TT row differs for disc
        # wheels, which get a CdA bonus on TT frames).
        row = _wheel_row(entry, "Road") or _wheel_row(entry, "Gravel Frame on Pavement")
        if row is None:
            continue
        try:
            d_cda, d_mass = invert_component(*row)
        except ValueError:
            continue
        wheelsets[entry["key"]] = {
            "d_cda": d_cda,
            "d_mass": d_mass,
            "wheel_category": zi["type"] if zi["type"] in ("Road", "Gravel", "MTB") else "Road",
            "flat_s_per_hour": row[0],
            "climb_s_per_hour": row[1],
        }

    ref_frame = next(
        (v for k, v in frames.items() if v.get("name") == REFERENCE_FRAME_NAME), None
    )
    ref_wheel = next(
        (v for k, v in wheelsets.items() if k.startswith("baseline|")), None
    )
    if ref_frame is None or ref_wheel is None:
        raise ValueError("Reference setup (Zwift Steel + Baseline Wheels) not calibrated")
    return {
        "frames": frames,
        "wheelsets": wheelsets,
        "reference": {
            "frame_d_cda": ref_frame["d_cda"],
            "frame_d_mass": ref_frame["d_mass"],
            "wheel_d_cda": ref_wheel["d_cda"],
            "wheel_d_mass": ref_wheel["d_mass"],
        },
    }


def is_compatible(frame_cal: dict, wheel_cal: dict) -> bool:
    """Whether a calibrated frame + wheelset may be combined.

    Gravel wheelsets require a gravel frame; all other wheelsets may
    be used on any frame type.
    """
    return wheel_cal["wheel_category"] != "Gravel" or frame_cal["type"] == "Gravel"


def build_bike(
    frame_entry: dict, wheelset_entry: dict, calibration: dict
) -> Bike:
    """Build a physics ``Bike`` for a frame + wheelset pair.

    Deltas are re-referenced to Zwift Steel Stage 5 + Baseline Wheels
    (aero_delta 0, mass ``REFERENCE_MASS_KG``). Raises on uncalibrated
    or incompatible (gravel wheel on non-gravel frame) setups.
    """
    frame_cal = calibration["frames"].get(str(frame_entry["id"]))
    wheel_cal = calibration["wheelsets"].get(wheelset_entry["key"])
    if frame_cal is None or wheel_cal is None:
        raise ValueError(
            f"Uncalibrated setup: frame={frame_entry['name']!r} "
            f"wheelset={wheelset_entry['key']!r}"
        )
    if not is_compatible(frame_cal, wheel_cal):
        raise ValueError(
            f"Incompatible setup: gravel wheelset {wheelset_entry['front']['name']!r} "
            f"requires a gravel frame, not {frame_entry['name']!r} "
            f"(type {frame_cal['type']!r})"
        )
    ref = calibration["reference"]
    return Bike(
        mass_kg=REFERENCE_MASS_KG
        + (frame_cal["d_mass"] - ref["frame_d_mass"])
        + (wheel_cal["d_mass"] - ref["wheel_d_mass"]),
        aero_delta_m2=(frame_cal["d_cda"] - ref["frame_d_cda"])
        + (wheel_cal["d_cda"] - ref["wheel_d_cda"]),
        wheel_category=wheel_cal["wheel_category"],
        is_tt=frame_cal["is_tt"],
    )
