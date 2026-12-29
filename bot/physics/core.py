"""Pure steady-state physics core.

Consumes only preprocessed simulation-ready segments
``{distance_m, gradient, surface, elevation_start_m, elevation_end_m}``
(see Phase 1). No Discord imports, no I/O, no lat/lng, no surface
classification, no gradient calculation — those happen once, in the
export pipeline. The input segment list is never mutated.

Model:  P = v * (0.5 * rho * CdA_eff * v^2 + Crr * m * g * cos(theta)
                  + m * g * sin(theta)),  theta = atan(gradient)

Draft (race mode, non-TT frames only): fixed 30% reduction of the aero
term (single rider ahead, per ZwiftInsider). TT mode and TT frames get
no draft. The benefit emerges from the solved speed — negligible on
steep climbs, large on the flat — with no gradient cutoff.

Pacing: race mode uses a sustainable %FTP curve by estimated duration
(<=30 min 90%, 30-60 min 87%, 60-90 min 84%, 90-120 min 82%,
>120 min 80%), resolved by fixed-point iteration. TT mode is all-out
FTP. Surge what-if: +15% above base power for 30 s by default
(range 10-120 s, capped at 1.1x FTP), applied to the opening segments
of the ride; steady-state only, no inertia or energy modelling.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

RHO = 1.225  # kg/m^3, air density
G = 9.81  # m/s^2
DRAFT_AERO_CUT = 0.30
CDA_BSA_FACTOR = 0.156  # CdA_rider = factor * body surface area (DuBois)

SURGE_MIN_S = 10
SURGE_MAX_S = 120
SURGE_DEFAULT_S = 30
SURGE_DEFAULT_BONUS = 0.15
SURGE_CAP_FTP = 1.10


@dataclass(frozen=True)
class Rider:
    weight_kg: float
    height_cm: float
    ftp_w: float


@dataclass(frozen=True)
class Bike:
    """Bike performance inputs. ``aero_delta_m2`` is relative to the
    reference setup (Zwift Steel + Baseline Wheels); calibration of
    stars/speed tests into deltas is Phase 3. ``mass_kg`` is bike mass
    only (rider mass is added here)."""

    mass_kg: float
    aero_delta_m2: float = 0.0
    wheel_category: str = "Road"  # "Road" | "Gravel" | "MTB"
    is_tt: bool = False


def rider_cda(weight_kg: float, height_cm: float) -> float:
    """Rider CdA from height/weight via the DuBois body-surface-area
    formula. 183 cm / 75 kg -> ~0.307 m^2."""
    if weight_kg <= 0 or height_cm <= 0:
        raise ValueError("weight_kg and height_cm must be positive")
    bsa = 0.007184 * height_cm**0.725 * weight_kg**0.425
    return CDA_BSA_FACTOR * bsa


def crr_for(crr_table: dict, surface: str, category: str) -> float:
    """Crr lookup by surface + wheel category. Fails loudly on unknown
    surface/category — the snapshot table is the single source."""
    try:
        return float(crr_table[surface][category])
    except KeyError as exc:
        raise ValueError(
            f"No Crr for surface={surface!r} category={category!r}"
        ) from exc


def power_at_speed(
    speed_mps: float,
    *,
    cda: float,
    mass_kg: float,
    crr: float,
    gradient: float,
    draft: bool = False,
) -> float:
    """Steady-state power required at a given speed."""
    if speed_mps < 0:
        raise ValueError("speed_mps must be >= 0")
    theta = math.atan(gradient)
    cda_eff = cda * (1.0 - DRAFT_AERO_CUT) if draft else cda
    return speed_mps * (
        0.5 * RHO * cda_eff * speed_mps**2
        + crr * mass_kg * G * math.cos(theta)
        + mass_kg * G * math.sin(theta)
    )


def _cbrt(x: float) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def speed_at_power(
    power_w: float,
    *,
    cda: float,
    mass_kg: float,
    crr: float,
    gradient: float,
    draft: bool = False,
) -> float:
    """Steady-state speed at a given power.

    Solves the depressed cubic ``a*v^3 + b*v - P = 0`` in closed form
    (Cardano / trigonometric form). On descents ``b`` can be negative
    and the cubic has three real roots; the largest (fastest, stable)
    root is returned. Closed form keeps full-snapshot simulations
    fast enough for ranking (707k segments)."""
    if power_w < 0:
        raise ValueError("power_w must be >= 0")
    if power_w == 0:
        return 0.0
    theta = math.atan(gradient)
    cda_eff = cda * (1.0 - DRAFT_AERO_CUT) if draft else cda
    a = 0.5 * RHO * cda_eff
    if a <= 0:
        raise ValueError("cda must be positive to solve for speed")
    b = crr * mass_kg * G * math.cos(theta) + mass_kg * G * math.sin(theta)
    p = b / a
    q = -power_w / a
    disc = (q / 2.0) ** 2 + (p / 3.0) ** 3
    if disc >= 0.0:
        root = _cbrt(-q / 2.0 + math.sqrt(disc)) + _cbrt(-q / 2.0 - math.sqrt(disc))
    else:
        # Three real roots (descents): pick the largest.
        radius = 2.0 * math.sqrt(-p / 3.0)
        angle = math.acos(max(-1.0, min(1.0, (3.0 * q / (2.0 * p)) * math.sqrt(-3.0 / p))))
        root = max(
            radius * math.cos((angle - 2.0 * math.pi * k) / 3.0) for k in range(3)
        )
    if root <= 0:
        raise ValueError(f"No positive steady-state speed for power {power_w} W")
    return root


def sustainable_fraction(duration_s: float) -> float:
    """Sustainable %FTP by estimated duration (race mode)."""
    if duration_s <= 30 * 60:
        return 0.90
    if duration_s <= 60 * 60:
        return 0.87
    if duration_s <= 90 * 60:
        return 0.84
    if duration_s <= 120 * 60:
        return 0.82
    return 0.80


def _simulate_at_power(
    segments: list[dict],
    *,
    rider: Rider,
    bike: Bike,
    crr_table: dict,
    power_w: float,
    draft: bool,
    surge: tuple[float, float] | None = None,
) -> dict:
    """Simulate at a constant power. ``surge`` = (duration_s, power_w):
    segments starting before the surge window elapses use surge power."""
    cda = rider_cda(rider.weight_kg, rider.height_cm) + bike.aero_delta_m2
    mass = rider.weight_kg + bike.mass_kg
    per_segment: list[dict] = []
    surface_km: dict[str, float] = {}
    total_time = 0.0
    total_distance = 0.0
    for seg in segments:
        p = power_w
        if surge is not None and total_time < surge[0]:
            p = surge[1]
        speed = speed_at_power(
            p,
            cda=cda,
            mass_kg=mass,
            crr=crr_for(crr_table, seg["surface"], bike.wheel_category),
            gradient=seg["gradient"],
            draft=draft,
        )
        if speed <= 0:
            raise ValueError("Zero speed on a segment; cannot complete route")
        seg_time = seg["distance_m"] / speed
        per_segment.append(
            {
                "distance_m": seg["distance_m"],
                "gradient": seg["gradient"],
                "surface": seg["surface"],
                "speed_mps": speed,
                "power_w": p,
                "time_s": seg_time,
            }
        )
        surface_km[seg["surface"]] = (
            surface_km.get(seg["surface"], 0.0) + seg["distance_m"] / 1000.0
        )
        total_time += seg_time
        total_distance += seg["distance_m"]
    return {
        "time_s": total_time,
        "distance_m": total_distance,
        "avg_speed_kmh": total_distance / total_time * 3.6 if total_time else 0.0,
        "surface_km": surface_km,
        "per_segment": per_segment,
    }


def simulate(
    segments: list[dict],
    rider: Rider,
    bike: Bike,
    crr_table: dict,
    mode: str = "race",
    surge: dict | None = None,
) -> dict:
    """Simulate a preprocessed route for one rider/bike.

    ``mode``: "race" (sustainable %FTP + draft for non-TT frames) or
    "tt" (all-out FTP, no draft). ``surge``: optional
    ``{"duration_s": 30, "bonus_fraction": 0.15}`` what-if; defaults
    applied for missing keys. Returns plain data only.
    """
    if mode not in ("race", "tt"):
        raise ValueError(f"mode must be 'race' or 'tt', got {mode!r}")
    if not segments:
        raise ValueError("segments must be non-empty")
    if rider.ftp_w <= 0:
        raise ValueError("ftp_w must be positive")
    if bike.mass_kg < 0:
        raise ValueError("mass_kg must be >= 0")

    draft = mode == "race" and not bike.is_tt

    if mode == "tt":
        fraction, power_w, iterations = 1.0, rider.ftp_w, 1
        result = _simulate_at_power(
            segments, rider=rider, bike=bike, crr_table=crr_table,
            power_w=power_w, draft=False,
        )
    else:
        # Fixed-point iteration on the duration-dependent fraction.
        fraction, iterations = 0.90, 0
        result = None
        for iterations in range(1, 11):
            power_w = fraction * rider.ftp_w
            result = _simulate_at_power(
                segments, rider=rider, bike=bike, crr_table=crr_table,
                power_w=power_w, draft=draft,
            )
            new_fraction = sustainable_fraction(result["time_s"])
            if new_fraction == fraction:
                break
            fraction = new_fraction
        else:
            raise RuntimeError("Pacing iteration did not converge in 10 steps")
        power_w = fraction * rider.ftp_w
        if result["per_segment"][0]["power_w"] != power_w:
            # Fraction changed on the final iteration; re-simulate once.
            result = _simulate_at_power(
                segments, rider=rider, bike=bike, crr_table=crr_table,
                power_w=power_w, draft=draft,
            )

    surge_result = None
    if surge is not None:
        duration_s = surge.get("duration_s", SURGE_DEFAULT_S)
        bonus = surge.get("bonus_fraction", SURGE_DEFAULT_BONUS)
        if not (SURGE_MIN_S <= duration_s <= SURGE_MAX_S):
            raise ValueError(
                f"surge duration_s must be {SURGE_MIN_S}-{SURGE_MAX_S}, got {duration_s}"
            )
        if bonus <= 0:
            raise ValueError("surge bonus_fraction must be positive")
        surge_power = min(power_w * (1.0 + bonus), SURGE_CAP_FTP * rider.ftp_w)
        surged = _simulate_at_power(
            segments, rider=rider, bike=bike, crr_table=crr_table,
            power_w=power_w, draft=draft, surge=(duration_s, surge_power),
        )
        surge_result = {
            "duration_s": duration_s,
            "power_w": surge_power,
            "time_s": surged["time_s"],
            "time_saved_s": result["time_s"] - surged["time_s"],
        }

    return {
        "mode": mode,
        "draft_applied": draft,
        "fraction_ftp": fraction,
        "power_w": power_w,
        "pacing_iterations": iterations,
        "time_s": result["time_s"],
        "distance_m": result["distance_m"],
        "avg_speed_kmh": result["avg_speed_kmh"],
        "surface_km": result["surface_km"],
        "per_segment": result["per_segment"],
        "surge": surge_result,
    }
