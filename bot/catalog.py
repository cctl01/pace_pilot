"""Local snapshot catalog: the only data source for the bot.

Loads the Phase 1 JSON snapshot (``data/zwift-data.json``,
``data/bikes.json``, ``data/routes-preprocessed.json``) from disk.
No network calls — refreshing the snapshot is the Phase 1 export's job.
"""
from __future__ import annotations

import json
from pathlib import Path

from bot.strategy.calibration import calibrate


class EntryNotFoundError(ValueError):
    """No route/segment in the snapshot matches the query."""


class NoStreamError(ValueError):
    """Entry exists but has no stream / preprocessed segments."""


def load_catalog(data_dir: str | Path) -> dict:
    """Load all snapshot files once. Calibration is computed lazily
    via :func:`get_calibration` so importing the catalog stays cheap."""
    data_dir = Path(data_dir)
    return {
        "data_dir": data_dir,
        "zwift": json.loads((data_dir / "zwift-data.json").read_text()),
        "bikes": json.loads((data_dir / "bikes.json").read_text()),
        "preprocessed": json.loads((data_dir / "routes-preprocessed.json").read_text()),
        "_calibration": None,
    }


def get_calibration(catalog: dict) -> dict:
    if catalog["_calibration"] is None:
        catalog["_calibration"] = calibrate(catalog["bikes"])
    return catalog["_calibration"]


def _normalize(text: str) -> str:
    return " ".join(text.strip().lower().replace("-", " ").replace("_", " ").split())


def find_entry(catalog: dict, query: str) -> dict:
    """Resolve a user query to a route or segment entry.

    Returns ``{"kind", "slug", "meta", "preprocessed", "stream"}`` where
    ``stream`` is the raw ``{latlng, distance, altitude}`` dict or None.
    Matching: exact slug, then exact name, then substring (name or slug).
    """
    zwift = catalog["zwift"]
    needle = _normalize(query)
    candidates = []
    for kind, key in (("route", "routes"), ("segment", "segments")):
        for meta in zwift[key]:
            candidates.append((kind, meta))

    def score(kind: str, meta: dict) -> int:
        if _normalize(meta["slug"]) == needle:
            return 0
        if _normalize(meta["name"]) == needle:
            return 1
        if needle in _normalize(meta["name"]) or needle in _normalize(meta["slug"]):
            return 2
        return 3

    ranked = sorted(candidates, key=lambda km: score(*km))
    if not ranked or score(*ranked[0]) == 3:
        raise EntryNotFoundError(f"No route or segment matching {query!r}")

    kind, meta = ranked[0]
    slug = meta["slug"]
    stream = zwift["streams"].get(kind + "s", {}).get(slug)
    return {
        "kind": kind,
        "slug": slug,
        "meta": meta,
        "preprocessed": catalog["preprocessed"].get(slug),
        "stream": stream,
    }


def get_segments(catalog: dict, entry: dict) -> list[dict]:
    """Preprocessed segments for an entry, or raise NoStreamError."""
    pre = entry.get("preprocessed")
    if not pre or not pre.get("segments"):
        raise NoStreamError(
            f"{entry['meta']['name']} has no stream data; "
            "bike/race advice needs a stream. Use /route for metadata only."
        )
    return pre["segments"]


def resolve_frame(catalog: dict, name: str) -> dict:
    """Resolve a frame by name (case-insensitive). Raises on no match
    or on duplicate names (e.g. Cervelo P5 2015 vs 2026)."""
    matches = [f for f in catalog["bikes"]["frames"] if f["name"].lower() == name.lower()]
    if not matches:
        raise ValueError(f"No frame named {name!r}")
    if len(matches) > 1:
        years = ", ".join(str(f.get("modelYear", "?")) for f in matches)
        raise ValueError(f"Frame {name!r} is ambiguous (model years: {years}); use a different frame")
    return matches[0]


def _collapse_dup_words(text: str) -> str:
    words = text.lower().split()
    return " ".join(w for i, w in enumerate(words) if i == 0 or w != words[i - 1])


def resolve_wheelset(catalog: dict, name: str) -> dict:
    """Resolve a wheelset by front-wheel name (case-insensitive).

    Collapses duplicated consecutive words, e.g. the snapshot's
    "Zwift Zwift Baseline Wheels" also matches "Zwift Baseline Wheels".
    """
    target = _collapse_dup_words(name)
    matches = [w for w in catalog["bikes"]["wheelsets"]
               if _collapse_dup_words(w["front"]["name"]) == target]
    if not matches:
        raise ValueError(f"No wheelset with front wheel {name!r}")
    if len(matches) > 1:
        raise ValueError(f"Wheelset {name!r} is ambiguous")
    return matches[0]


def search_names(catalog: dict, query: str, limit: int = 25) -> list[str]:
    """Autocomplete helper: route/segment names matching ``query``."""
    needle = _normalize(query)
    names = []
    for key in ("routes", "segments"):
        for meta in catalog["zwift"][key]:
            if needle in _normalize(meta["name"]) or needle in _normalize(meta["slug"]):
                names.append(meta["name"])
    return names[:limit]
