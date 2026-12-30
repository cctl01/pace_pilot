"""Branded VacMasters route-overview card (Dutch).

One high-DPI figure: header with logo + stat pills, surface-coloured
schematic map with numbered segment markers, segment cards, material
card (top-1 setup for the rider's profile), surface bar, and a
gradient-coloured elevation profile with segment markers and a surface
strip. Presentation only — data comes from ``bot.service``.
"""
from __future__ import annotations

import bisect
import io
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # headless: no display, no network
import matplotlib.image as mpimg  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle  # noqa: E402

from .charts import (BACKGROUND, GRID, INK, MUTED, NAVY, ORANGE,  # noqa: E402
                     _decimate, gradient_color)

DEFAULT_LOGO_PATH = Path(__file__).resolve().parent.parent.parent / "vac.jpeg"

BG = BACKGROUND
CARD = "#ffffff"

SURFACE_COLORS = {
    "Tarmac": "#526893", "Dirt": "#8a6d3b", "Gravel": "#a08c5b",
    "Brick": "#7d6b8f", "Wood": "#6b8f71", "Grass": "#7cb342",
    "Cobbles": "#6e7f8a", "Snow": "#cfe3f5", "Sand": "#e3c878",
}
SURFACE_NL = {
    "Tarmac": "asfalt", "Dirt": "dirt", "Gravel": "grind",
    "Brick": "klinkers", "Wood": "hout", "Grass": "gras",
    "Cobbles": "kasseien", "Snow": "sneeuw", "Sand": "zand",
}


def _nl(value: float, digits: int = 1) -> str:
    """Dutch decimal formatting: 23.7 -> '23,7'."""
    return f"{value:.{digits}f}".replace(".", ",")


def _point_at_distance(stream: dict, distance_m: float) -> tuple[float, float]:
    """Interpolate a [lat, lng] point at a cumulative distance (m)."""
    distances = stream["distance"]
    if distance_m <= distances[0]:
        return tuple(stream["latlng"][0])
    if distance_m >= distances[-1]:
        return tuple(stream["latlng"][-1])
    i = bisect.bisect_left(distances, distance_m)
    d0, d1 = distances[i - 1], distances[i]
    frac = 0.0 if d1 == d0 else (distance_m - d0) / (d1 - d0)
    lat0, lng0 = stream["latlng"][i - 1]
    lat1, lng1 = stream["latlng"][i]
    return (lat0 + frac * (lat1 - lat0), lng0 + frac * (lng1 - lng0))


def _surface_runs(preprocessed_segments: list[dict]) -> list[tuple[float, float, str]]:
    """Merge consecutive preprocessed segments by surface.

    Returns [(start_m, end_m, surface), ...] in cumulative distance.
    """
    runs: list[list] = []
    cumulative = 0.0
    for seg in preprocessed_segments:
        start, cumulative = cumulative, cumulative + seg["distance_m"]
        if runs and runs[-1][2] == seg["surface"]:
            runs[-1][1] = cumulative
        else:
            runs.append([start, cumulative, seg["surface"]])
    return [(s, e, surf) for s, e, surf in runs]


def _card(ax, x: float, y: float, w: float, h: float, accent: str = ORANGE) -> None:
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h, boxstyle="round,pad=0.008,rounding_size=0.02",
        facecolor=CARD, edgecolor="#d8dee6", linewidth=1, transform=ax.transAxes,
        clip_on=False, zorder=1))
    ax.add_patch(Rectangle((x, y + 0.02), 0.012, h - 0.04, facecolor=accent,
                           edgecolor="none", transform=ax.transAxes, clip_on=False, zorder=2))


def _number_badge(ax, x: float, y: float, number: int, *, data: bool = False) -> None:
    if data:
        ax.scatter([x], [y], s=200, color=ORANGE, edgecolors="white", linewidths=1.5,
                   zorder=6, clip_on=False)
        ax.text(x, y, str(number), ha="center", va="center", color="white",
                fontsize=8.5, fontweight="bold", zorder=7, clip_on=False)
    else:
        ax.add_patch(Circle((x, y), 0.028, facecolor=ORANGE, edgecolor="white",
                            linewidth=1.5, transform=ax.transAxes, clip_on=False, zorder=6))
        ax.text(x, y, str(number), ha="center", va="center", color="white",
                fontsize=9, fontweight="bold", transform=ax.transAxes, zorder=7)


def _header(fig, overview: dict, logo_path: Path | None) -> None:
    ax = fig.add_axes([0, 0.89, 1, 0.11])
    ax.axis("off")
    ax.add_patch(Rectangle((0, 0), 1, 1, facecolor=NAVY, edgecolor="none",
                           transform=ax.transAxes, clip_on=False))
    if logo_path and Path(logo_path).is_file():
        logo_ax = fig.add_axes([0.015, 0.905, 0.058, 0.093])
        logo_ax.axis("off")
        logo_ax.imshow(mpimg.imread(str(logo_path)))
    ax.text(0.085, 0.72, "VACMASTERS  ·  ROUTEOVERZICHT", color="#ffad7d",
            fontsize=9, fontweight="bold", transform=ax.transAxes, va="center")
    ax.text(0.085, 0.32, overview["name"], color="white",
            fontsize=22 if len(overview["name"]) <= 18 else 18,
            fontweight="bold", transform=ax.transAxes, va="center")
    # (x, width, label, main value, optional sub-value)
    pills = [
        (0.47, 0.18, "AFSTAND", f"{_nl(overview['distance_km'])} km",
         f"+ {_nl(overview['lead_in_km'])} km aanloop" if overview.get("lead_in_km") else None),
        (0.68, 0.11, "HOOGTE", f"{overview['elevation_m']:.0f} m", None),
        (0.82, 0.13, "WERELD", overview["world_name"], None),
    ]
    for x, w, label, value, sub in pills:
        ax.add_patch(FancyBboxPatch(
            (x, 0.18), w, 0.64, boxstyle="round,pad=0.005,rounding_size=0.03",
            facecolor="white", edgecolor="none", transform=ax.transAxes, clip_on=False))
        ax.text(x + w / 2, 0.70, label, ha="center", va="center", color=MUTED,
                fontsize=7.5, fontweight="bold", transform=ax.transAxes)
        if sub:
            ax.text(x + w / 2, 0.44, value, ha="center", va="center", color=INK,
                    fontsize=11, fontweight="bold", transform=ax.transAxes)
            ax.text(x + w / 2, 0.24, sub, ha="center", va="center", color=MUTED,
                    fontsize=8, transform=ax.transAxes)
        else:
            ax.text(x + w / 2, 0.36, value, ha="center", va="center", color=INK,
                    fontsize=11, fontweight="bold", transform=ax.transAxes)


def _map_panel(fig, overview: dict) -> None:
    ax = fig.add_axes([0.04, 0.315, 0.42, 0.535])
    ax.set_facecolor("white")
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_xticks([]); ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_color("#d8dee6")
    stream = overview["stream"]
    if stream:
        latlng = _decimate(list(stream["latlng"]))
        distances = _decimate(list(stream["distance"]))
        # Surface lookup by cumulative distance from preprocessed segments.
        ends: list[float] = []
        surfaces: list[str] = []
        cumulative = 0.0
        for seg in overview.get("preprocessed_segments") or []:
            cumulative += seg["distance_m"]
            ends.append(cumulative)
            surfaces.append(seg["surface"])
        for (lat0, lng0), (lat1, lng1), d0, d1 in zip(
                latlng, latlng[1:], distances, distances[1:]):
            if ends:
                idx = bisect.bisect_right(ends, (d0 + d1) / 2.0)
                surface = surfaces[min(idx, len(surfaces) - 1)]
            else:
                surface = "Tarmac"
            ax.plot([lng0, lng1], [lat0, lat1],
                    color=SURFACE_COLORS.get(surface, "#9aa5b1"), linewidth=2.2)
        plotted: list[tuple[float, float]] = []
        for seg in overview["segments_on_route"]:
            lat, lng = _point_at_distance(stream, seg["from_km"] * 1000.0)
            # Repeated segments (e.g. a loop ridden twice) start at the
            # same spot — nudge later badges so they don't overlap.
            for plat, plng in plotted:
                if abs(lat - plat) < 0.002 and abs(lng - plng) < 0.002:
                    lat, lng = lat + 0.0035, lng + 0.0035
            plotted.append((lat, lng))
            _number_badge(ax, lng, lat, seg["number"], data=True)
        lngs = [p[1] for p in latlng]; lats = [p[0] for p in latlng]
        ax.set_xlim(min(lngs) - 0.05 * (max(lngs) - min(lngs) or 1),
                    max(lngs) + 0.05 * (max(lngs) - min(lngs) or 1))
        ax.set_ylim(min(lats) - 0.05 * (max(lats) - min(lats) or 1),
                    max(lats) + 0.05 * (max(lats) - min(lats) or 1))
        ax.set_title("KAART", loc="left", fontsize=10, fontweight="bold", color=INK, pad=8)
    else:
        ax.axis("off")
        ax.text(0.5, 0.5, "Geen streamdata\nvoor deze route.", ha="center", va="center",
                fontsize=12, color=MUTED, transform=ax.transAxes)


def _right_panel(fig, overview: dict) -> None:
    ax = fig.add_axes([0.50, 0.315, 0.46, 0.555])
    ax.axis("off")
    segments = overview["segments_on_route"]
    cols = 1 if len(segments) <= 4 else 2
    rows = math.ceil(len(segments) / cols) if segments else 0
    # Segment cards occupy 0.55..0.98 of the panel; material card top is 0.52.
    gap = 0.015
    card_h = min(0.14, (0.98 - 0.55 - (rows - 1) * gap) / rows) if rows else 0.0
    for idx, seg in enumerate(segments):
        col, row = idx % cols, idx // cols
        x = 0.0 if col == 0 else 0.52
        y = 0.98 - (row + 1) * card_h - row * gap
        _card(ax, x, y, 0.46, card_h)
        _number_badge(ax, x + 0.045, y + card_h / 2, seg["number"])
        ax.text(x + 0.09, y + card_h * 0.68, seg["name"],
                fontsize=11 if len(seg["name"]) <= 20 else 9.5,
                fontweight="bold", color=INK, transform=ax.transAxes, va="center")
        detail = f"{seg['distance_km'] * 1000:.0f} m"
        if seg.get("avg_incline_pct") is not None:
            detail += f", {_nl(seg['avg_incline_pct'])}%"
        detail += f"  ·  bij {_nl(seg['from_km'])} km"
        ax.text(x + 0.09, y + card_h * 0.30, detail, fontsize=9, color=MUTED,
                transform=ax.transAxes, va="center")
        if seg.get("type"):
            ax.text(x + 0.46 - 0.02, y + card_h * 0.68, seg["type"].upper(),
                    ha="right", fontsize=7.5, fontweight="bold", color=ORANGE,
                    transform=ax.transAxes, va="center")

    # Material card.
    mat_y = 0.30
    _card(ax, 0.0, mat_y, 1.0, 0.22)
    ax.text(0.03, mat_y + 0.16, "MATERIAAL", fontsize=9, fontweight="bold",
            color=INK, transform=ax.transAxes, va="center")
    material = overview.get("material")
    if material:
        ax.text(0.03, mat_y + 0.09, material["frame_name"], fontsize=11,
                fontweight="bold", color=INK, transform=ax.transAxes, va="center")
        ax.text(0.97, mat_y + 0.09, f"LVL {material['frame_level']}" if material.get("frame_level") else "",
                ha="right", fontsize=9, color=MUTED, transform=ax.transAxes, va="center")
        ax.text(0.03, mat_y + 0.03, material["wheelset_name"], fontsize=11,
                fontweight="bold", color=INK, transform=ax.transAxes, va="center")
        ax.text(0.97, mat_y + 0.03, f"LVL {material['wheelset_level']}" if material.get("wheelset_level") else "",
                ha="right", fontsize=9, color=MUTED, transform=ax.transAxes, va="center")
    else:
        ax.text(0.03, mat_y + 0.08, "Geen materiaaladvies (geen streamdata).",
                fontsize=10, color=MUTED, transform=ax.transAxes, va="center")

    # Surface bar.
    surf_y = 0.02
    _card(ax, 0.0, surf_y, 1.0, 0.20)
    ax.text(0.03, surf_y + 0.15, "ONDERGROND", fontsize=9, fontweight="bold",
            color=INK, transform=ax.transAxes, va="center")
    surface_km = overview.get("surface_km") or {}
    if surface_km:
        total = sum(surface_km.values()) or 1.0
        x = 0.03
        for surface, km in sorted(surface_km.items(), key=lambda kv: -kv[1]):
            w = 0.94 * km / total
            ax.add_patch(Rectangle((x, surf_y + 0.07), w, 0.045,
                                   facecolor=SURFACE_COLORS.get(surface, "#9aa5b1"),
                                   edgecolor="none", transform=ax.transAxes, clip_on=False))
            x += w
        ax.text(0.03, surf_y + 0.025,
                "  ·  ".join(f"{SURFACE_NL.get(s, s)} {_nl(km, 1)} km"
                             for s, km in sorted(surface_km.items(), key=lambda kv: -kv[1])),
                fontsize=8.5, color=MUTED, transform=ax.transAxes, va="center")
    else:
        ax.text(0.03, surf_y + 0.07, "Geen ondergronddata.", fontsize=9, color=MUTED,
                transform=ax.transAxes, va="center")


def _elevation_panel(fig, overview: dict) -> None:
    # No footer: the profile takes the space it used to occupy.
    # Top (0.29) stays clear of the right panel's surface card (0.326).
    ax = fig.add_axes([0.05, 0.11, 0.90, 0.18])
    stream = overview["stream"]
    if not stream:
        ax.axis("off")
        ax.text(0.5, 0.5, "Geen hoogteprofiel beschikbaar.", ha="center", va="center",
                fontsize=12, color=MUTED, transform=ax.transAxes)
        return
    distance_m = _decimate(list(stream["distance"]))
    distance_km = [d / 1000.0 for d in distance_m]
    altitude = _decimate(list(stream["altitude"]))
    half = 7
    colors = []
    for i in range(len(distance_m) - 1):
        lo, hi = max(0, i - half), min(len(distance_m), i + 1 + half + 1)
        run = distance_m[hi - 1] - distance_m[lo]
        colors.append(gradient_color((altitude[hi - 1] - altitude[lo]) / run)
                      if run > 0 else gradient_color(0.0))
    for seg in overview["segments_on_route"]:
        ax.axvspan(seg["from_km"], seg["to_km"], color=ORANGE, alpha=0.10, zorder=0)
    baseline = min(0.0, min(altitude))
    for (x0, y0, x1, y1), color in zip(
        zip(distance_km, altitude, distance_km[1:], altitude[1:]), colors
    ):
        ax.fill([x0, x1, x1, x0], [baseline, baseline, y1, y0],
                color=color, alpha=0.35, linewidth=0)
    ax.add_collection(LineCollection(
        [[(x0, y0), (x1, y1)] for x0, y0, x1, y1
         in zip(distance_km, altitude, distance_km[1:], altitude[1:])],
        colors=colors, linewidth=2.0))
    ax.set_xlim(distance_km[0] - 0.4, distance_km[-1] + 0.4)
    ax.tick_params(labelsize=8)
    pad = max(5.0, 0.14 * (max(altitude) - min(altitude) or 1))
    ax.set_ylim(min(altitude) - pad, max(altitude) + pad)
    ax.set_ylabel("Hoogte (m)", fontsize=9)
    ax.set_facecolor(CARD)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.tick_params(colors=MUTED, length=0, pad=5)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_title("HOOGTEPROFIEL", loc="right", fontsize=10, fontweight="bold",
                 color=INK, pad=6)
    for seg in overview["segments_on_route"]:
        _number_badge(ax, seg["from_km"], max(altitude) + pad * 0.55, seg["number"], data=True)
    # Surface strip under the profile (transparent, below the tick
    # labels so it cannot cover them).
    strip = fig.add_axes([0.05, 0.045, 0.90, 0.018])
    strip.set_facecolor("none")
    strip.axis("off")
    strip.set_xlim(distance_km[0], distance_km[-1])
    strip.set_ylim(0, 1)
    for start_m, end_m, surface in _surface_runs(overview["preprocessed_segments"]):
        strip.add_patch(Rectangle((start_m / 1000.0, 0), (end_m - start_m) / 1000.0, 1,
                                  facecolor=SURFACE_COLORS.get(surface, "#9aa5b1"),
                                  edgecolor="none"))


def build_route_overview(overview: dict, logo_path: Path | None = DEFAULT_LOGO_PATH) -> io.BytesIO:
    """Render the VacMasters route-overview card. Returns a PNG BytesIO."""
    n_segments = len(overview.get("segments_on_route", []))
    fig = plt.figure(figsize=(12, 8.2 if n_segments > 4 else 7.5), facecolor=BG)
    _header(fig, overview, logo_path)
    _map_panel(fig, overview)
    _right_panel(fig, overview)
    _elevation_panel(fig, overview)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=150, facecolor=BG)
    plt.close(fig)
    buf.seek(0)
    return buf
