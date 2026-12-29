"""Rank complete bike setups (frame + wheelset) for a route.

Ranking simulates every Pareto-optimal frame x wheelset combination
with :func:`bot.physics.simulate` under the mode's draft model
(race: sustainable %FTP + draft for non-TT frames; tt: all-out FTP,
no draft) and returns the top N with gains vs the best setup and vs
the frozen reference setup (Zwift Steel + Baseline Wheels).

Dominance pruning is exact: a frame dominated by another frame with
the same ``is_tt`` *and* frame type (worse or equal in both delta CdA
and delta mass) can never win, because physics is monotone in both
inputs and compatibility (gravel wheels only on gravel frames) is
identical within the group; likewise for wheelsets within the same
wheel category. The top N of the pruned set therefore equals the top
N of the full set. Incompatible frame/wheelset pairs are skipped.
"""
from __future__ import annotations

from bot.physics import Rider, simulate
from bot.strategy.calibration import build_bike, is_compatible

GRADIENT_BUCKET = 0.005  # 0.5% gradient buckets for ranking aggregation


def aggregate_segments(segments: list[dict], step: float = GRADIENT_BUCKET) -> list[dict]:
    """Merge segments by (surface, gradient bucket) for ranking.

    Steady-state physics is order-independent, so merging preserves
    surface distances exactly and the gradient distribution to within
    ``step``; validated to ≤0.1 s on archetype routes vs full
    simulation. The input list is never mutated.
    """
    buckets: dict[tuple[str, float], list[float]] = {}
    for seg in segments:
        key = (seg["surface"], round(seg["gradient"] / step) * step)
        entry = buckets.setdefault(key, [0.0, 0.0])
        entry[0] += seg["distance_m"]
        entry[1] += seg["distance_m"] * seg["gradient"]
    return [
        {
            "distance_m": distance,
            "gradient": weighted_gradient / distance,
            "surface": surface,
            "elevation_start_m": 0.0,
            "elevation_end_m": 0.0,
        }
        for (surface, _bucket), (distance, weighted_gradient) in buckets.items()
    ]


def _pareto_frontier(items: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """Keep (key, cal) pairs not dominated on (d_cda, d_mass)."""
    kept = []
    for key, item in items:
        dominated = any(
            other_key != key
            and other["d_cda"] <= item["d_cda"]
            and other["d_mass"] <= item["d_mass"]
            and (other["d_cda"] < item["d_cda"] or other["d_mass"] < item["d_mass"])
            for other_key, other in items
        )
        if not dominated:
            kept.append((key, item))
    return kept


def _pruned_components(calibration: dict) -> tuple[list[str], list[str]]:
    """Return (frame ids, wheelset keys) on the Pareto frontier.

    Frames are pruned per (is_tt, type): a gravel frame dominated by a
    road frame can still win on gravel wheels, which the road frame
    cannot take, so type must be part of the pruning group.
    """
    frames_by_group: dict[tuple[bool, str], list[tuple[str, dict]]] = {}
    for frame_id, cal in calibration["frames"].items():
        frames_by_group.setdefault((cal["is_tt"], cal["type"]), []).append((frame_id, cal))
    frame_ids = [k for group in frames_by_group.values() for k, _ in _pareto_frontier(group)]

    wheels_by_cat: dict[str, list[tuple[str, dict]]] = {}
    for wheel_key, cal in calibration["wheelsets"].items():
        wheels_by_cat.setdefault(cal["wheel_category"], []).append((wheel_key, cal))
    wheel_keys = [k for group in wheels_by_cat.values() for k, _ in _pareto_frontier(group)]
    return frame_ids, wheel_keys


def rank_setups(
    segments: list[dict],
    rider: Rider,
    bikes_data: dict,
    calibration: dict,
    crr_table: dict,
    *,
    mode: str = "race",
    top_n: int = 5,
) -> list[dict]:
    """Return the top ``top_n`` complete setups for ``segments``.

    Each entry: ``frame``, ``wheelset``, ``time_s``, ``avg_speed_kmh``,
    ``gain_vs_best_s``, ``gain_vs_reference_s``, ``draft_applied``,
    ``fraction_ftp``, ``power_w``, ``bike``.
    """
    if mode not in ("race", "tt"):
        raise ValueError(f"mode must be 'race' or 'tt', got {mode!r}")
    if top_n < 1:
        raise ValueError("top_n must be >= 1")

    frame_entries = {str(f["id"]): f for f in bikes_data["frames"]}
    wheel_entries = {w["key"]: w for w in bikes_data["wheelsets"]}
    frame_ids, wheel_keys = _pruned_components(calibration)
    aggregated = aggregate_segments(segments)

    results: list[dict] = []
    for frame_id in frame_ids:
        for wheel_key in wheel_keys:
            if not is_compatible(calibration["frames"][frame_id],
                                 calibration["wheelsets"][wheel_key]):
                continue  # e.g. gravel wheelset on a road frame
            bike = build_bike(frame_entries[frame_id], wheel_entries[wheel_key], calibration)
            result = simulate(aggregated, rider, bike, crr_table, mode=mode)
            results.append(
                {
                    "frame": frame_entries[frame_id]["name"],
                    "wheelset": wheel_entries[wheel_key]["front"]["name"],
                    "time_s": result["time_s"],
                    "avg_speed_kmh": result["avg_speed_kmh"],
                    "draft_applied": result["draft_applied"],
                    "fraction_ftp": result["fraction_ftp"],
                    "power_w": result["power_w"],
                    "bike": bike,
                }
            )
    results.sort(key=lambda r: r["time_s"])

    # Reference setup gains (frozen: Zwift Steel + Baseline Wheels).
    ref_frame = next(f for f in frame_entries.values() if f["name"] == "Zwift Steel")
    ref_wheel = next(w for w in wheel_entries.values() if w["key"].startswith("baseline|"))
    ref_time = simulate(
        aggregated, rider, build_bike(ref_frame, ref_wheel, calibration), crr_table, mode=mode
    )["time_s"]

    best_time = results[0]["time_s"]
    for entry in results[:top_n]:
        entry["gain_vs_best_s"] = entry["time_s"] - best_time
        entry["gain_vs_reference_s"] = ref_time - entry["time_s"]
    return results[:top_n]
