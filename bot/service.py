"""Presentation-independent service layer for the Discord commands.

Consumes Phases 1-3 through their contracts only: catalog lookups,
``bot.physics.simulate`` and ``bot.strategy.ranking.rank_setups``.
No Discord imports, no network, no file I/O beyond the catalog.
"""
from __future__ import annotations

from bot.catalog import (
    EntryNotFoundError,
    NoStreamError,
    find_entry,
    get_calibration,
    get_segments,
    resolve_frame,
    resolve_wheelset,
)
from bot.physics import Rider, simulate
from bot.strategy.calibration import build_bike
from bot.strategy.ranking import rank_setups

__all__ = [
    "EntryNotFoundError",
    "NoStreamError",
    "route_info",
    "race_plan",
    "bike_ranking",
    "compare_setups",
    "route_overview",
    "format_duration",
    "format_top5",
]


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_top5(ranking: list[dict]) -> str:
    """Ranked target list: pick the highest-ranked setup you own."""
    lines = []
    for i, entry in enumerate(ranking, 1):
        lines.append(
            f"**{i}.** {entry['frame']} + {entry['wheelset']} — "
            f"{format_duration(entry['time_s'])} "
            f"(+{entry['gain_vs_best_s']:.0f}s vs #1, "
            f"+{entry['gain_vs_reference_s']:.0f}s vs Zwift Steel/Baseline)"
        )
    return "\n".join(lines)


def route_info(catalog: dict, query: str) -> dict:
    """Metadata + stream/surface summary for /route. Works without a stream."""
    entry = find_entry(catalog, query)
    meta = entry["meta"]
    info = {
        "kind": entry["kind"],
        "slug": entry["slug"],
        "name": meta["name"],
        "world": meta.get("world"),
        "distance_km": meta.get("distance"),
        "elevation_m": meta.get("elevation"),
        "has_stream": entry["stream"] is not None,
        "surface_km": None,
        "stream_distance_km": None,
    }
    if entry["stream"]:
        info["stream_distance_km"] = entry["stream"]["distance"][-1] / 1000.0
    pre = entry.get("preprocessed")
    if pre and pre.get("segments"):
        surface_km: dict[str, float] = {}
        for seg in pre["segments"]:
            surface_km[seg["surface"]] = surface_km.get(seg["surface"], 0.0) + seg["distance_m"] / 1000.0
        info["surface_km"] = surface_km
    return info


def _resolve_segment_meta(catalog: dict, slug: str) -> dict | None:
    """Segment metadata by slug, tolerating -rev/-forward/-reverse variants."""
    by_slug = {s["slug"]: s for s in catalog["zwift"]["segments"]}
    if slug in by_slug:
        return by_slug[slug]
    for suffix in ("-rev", "-forward", "-reverse"):
        if slug.endswith(suffix) and slug[: -len(suffix)] in by_slug:
            return by_slug[slug[: -len(suffix)]]
    return None


def route_overview(catalog: dict, rider: Rider, query: str) -> dict:
    """Assemble the VacMasters overview-card data for a route/segment.

    Requires a rider profile (material card = top-1 setup for that
    rider). Entries without a stream still produce an overview, but
    without map/profile/material data.
    """
    entry = find_entry(catalog, query)
    meta = entry["meta"]
    world_name = next(
        (w["name"] for w in catalog["zwift"]["worlds"] if w["slug"] == meta.get("world")),
        meta.get("world", "?"),
    )
    stream = entry["stream"]
    if stream:
        altitude = stream["altitude"]
        elevation_m = sum(max(0.0, b - a) for a, b in zip(altitude, altitude[1:]))
        distance_km = stream["distance"][-1] / 1000.0
    else:
        elevation_m = float(meta.get("elevation") or 0)
        distance_km = float(meta.get("distance") or 0)

    segments_on_route = []
    for number, sor in enumerate(meta.get("segmentsOnRoute") or [], 1):
        seg_meta = _resolve_segment_meta(catalog, sor["segment"])
        segments_on_route.append({
            "number": number,
            "name": (seg_meta["name"].removesuffix(" Rev.").removesuffix(" Rev")
                     if seg_meta else sor["segment"].replace("-", " ").title()),
            "distance_km": (seg_meta["distance"] if seg_meta
                            else sor["to"] - sor["from"]),
            "avg_incline_pct": (seg_meta.get("avgIncline") if seg_meta else None),
            "type": seg_meta.get("type") if seg_meta else None,
            "from_km": sor["from"],
            "to_km": sor["to"],
        })

    surface_km: dict[str, float] = {}
    preprocessed_segments: list[dict] = []
    material = None
    if entry.get("preprocessed") and entry["preprocessed"].get("segments"):
        preprocessed_segments = entry["preprocessed"]["segments"]
        for seg in preprocessed_segments:
            surface_km[seg["surface"]] = surface_km.get(seg["surface"], 0.0) + seg["distance_m"] / 1000.0
        top = bike_ranking(catalog, rider, query)["ranking"][0]
        frame = resolve_frame(catalog, top["frame"])
        wheelset = resolve_wheelset(catalog, top["wheelset"])
        material = {
            "frame_name": frame["name"],
            "frame_level": frame.get("zi", {}).get("level"),
            "wheelset_name": wheelset["front"]["name"],
            "wheelset_level": wheelset.get("zi", {}).get("level"),
        }

    return {
        "name": meta["name"],
        "world_name": world_name,
        "distance_km": distance_km,
        "elevation_m": elevation_m,
        "lead_in_km": meta.get("leadInDistance") or None,
        "stream": stream,
        "preprocessed_segments": preprocessed_segments,
        "segments_on_route": segments_on_route,
        "surface_km": surface_km,
        "material": material,
    }


def _lapped(segments: list[dict], laps: int) -> list[dict]:
    if laps < 1:
        raise ValueError("laps must be >= 1")
    return segments * laps if laps > 1 else segments


def race_plan(catalog: dict, rider: Rider, query: str, *, mode: str = "race",
              laps: int = 1, surge: dict | None = None) -> dict:
    """Top-5 ranking + full simulation of the #1 setup (with surge what-if).

    ``mode`` is "race" (default: sustainable pacing + draft) or "tt"
    (all-out FTP, no draft). ``surge`` defaults to the physics default
    (30 s at +15% above base power) when omitted.
    """
    entry = find_entry(catalog, query)
    segments = _lapped(get_segments(catalog, entry), laps)
    ranking = rank_setups(
        segments, rider, catalog["bikes"], get_calibration(catalog),
        catalog["bikes"]["crr"], mode=mode, top_n=5,
    )
    top = ranking[0]
    frame = resolve_frame(catalog, top["frame"])
    wheelset = resolve_wheelset(catalog, top["wheelset"])
    bike = build_bike(frame, wheelset, get_calibration(catalog))
    sim = simulate(segments, rider, bike, catalog["bikes"]["crr"],
                   mode=mode, surge=surge if surge is not None else {})
    return {
        "entry": entry,
        "mode": mode,
        "laps": laps,
        "ranking": ranking,
        "top_sim": sim,
        "top_bike": bike,
    }


def bike_ranking(catalog: dict, rider: Rider, query: str, *, mode: str = "race") -> dict:
    """Top-5 ranking only (no surge/pacing simulation)."""
    entry = find_entry(catalog, query)
    ranking = rank_setups(
        get_segments(catalog, entry), rider, catalog["bikes"],
        get_calibration(catalog), catalog["bikes"]["crr"], mode=mode, top_n=5,
    )
    return {"entry": entry, "mode": mode, "ranking": ranking}


def compare_setups(catalog: dict, rider: Rider, query: str, frame_a: str,
                   frame_b: str, wheelset_name: str, *, mode: str = "race") -> dict:
    """Simulate two frames on the same wheelset; return both sims + delta."""
    entry = find_entry(catalog, query)
    segments = get_segments(catalog, entry)
    wheelset = resolve_wheelset(catalog, wheelset_name)
    calibration = get_calibration(catalog)
    sims = {}
    for label, frame_name in (("a", frame_a), ("b", frame_b)):
        bike = build_bike(resolve_frame(catalog, frame_name), wheelset, calibration)
        sims[label] = {
            "frame": frame_name,
            "wheelset": wheelset_name,
            "bike": bike,
            "sim": simulate(segments, rider, bike, catalog["bikes"]["crr"], mode=mode),
        }
    delta_s = sims["a"]["sim"]["time_s"] - sims["b"]["sim"]["time_s"]
    return {"entry": entry, "mode": mode, "a": sims["a"], "b": sims["b"],
            "delta_s": delta_s}  # >0 means B is faster
