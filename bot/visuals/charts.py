"""Matplotlib charts for routes/segments. Each returns a PNG ``BytesIO``.

Streams are ``{"latlng": [[lat, lng], ...], "distance": [m, ...],
"altitude": [m, ...]}`` from ``data/zwift-data.json``. When a stream is
missing, elevation/map fall back to a metadata-only figure so the bot
still renders something honest instead of failing.
"""
from __future__ import annotations

import io
from collections.abc import Mapping

import matplotlib

matplotlib.use("Agg")  # headless: no display, no network
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

MAX_POINTS = 1200
DPI = 150


def _png(fig) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def _decimate(values, max_points: int = MAX_POINTS):
    if len(values) <= max_points:
        return values
    step = len(values) / max_points
    return [values[int(i * step)] for i in range(max_points)]


def _no_stream_figure(title: str, meta: Mapping | None) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(10, 3.5))
    ax.axis("off")
    lines = [title, "", "No stream data for this entry — geometry unavailable."]
    if meta:
        if meta.get("distance") is not None:
            lines.append(f"Metadata distance: {meta['distance']} km")
        if meta.get("elevation") is not None:
            lines.append(f"Metadata elevation: {meta['elevation']} m")
        if meta.get("world"):
            lines.append(f"World: {meta['world']}")
    ax.text(0.5, 0.5, "\n".join(lines), ha="center", va="center", fontsize=12)
    return _png(fig)


# Gradient buckets: (upper bound exclusive, colour, legend label).
# Gradient is rise/run as a fraction (0.05 = 5%).
GRADIENT_BUCKETS = [
    (-0.05, "#2166ac", "< -5% descent"),
    (-0.02, "#92c5de", "-5% to -2%"),
    (0.02, "#4daf4a", "-2% to +2% (flat)"),
    (0.05, "#fee08b", "+2% to +5%"),
    (0.08, "#fdae61", "+5% to +8%"),
    (float("inf"), "#d73027", "> +8% climb"),
]


def gradient_color(gradient: float) -> str:
    """Colour for a gradient (rise/run fraction), per GRADIENT_BUCKETS."""
    for upper, color, _label in GRADIENT_BUCKETS:
        if gradient < upper:
            return color
    return GRADIENT_BUCKETS[-1][1]


def elevation_profile(stream: Mapping | None, title: str,
                      meta: Mapping | None = None) -> io.BytesIO:
    """Altitude vs distance (km) from a raw stream, colour-coded by gradient.

    Each segment between consecutive (decimated) points is coloured by
    its rise/run gradient; a legend maps colours to gradient bands.
    """
    if not stream or not stream.get("distance"):
        return _no_stream_figure(title, meta)
    distance_m = _decimate(list(stream["distance"]))
    distance_km = [d / 1000.0 for d in distance_m]
    altitude = _decimate(list(stream["altitude"]))
    gain = sum(max(0.0, b - a) for a, b in zip(altitude, altitude[1:]))
    fig, ax = plt.subplots(figsize=(10, 4))
    # Colour by gradient smoothed over a 15-point window: raw per-point
    # gradients jitter around band thresholds and look striped.
    half = 7
    colors = []
    for i in range(len(distance_m) - 1):
        lo, hi = max(0, i - half), min(len(distance_m), i + 1 + half + 1)
        run = distance_m[hi - 1] - distance_m[lo]
        colors.append(gradient_color((altitude[hi - 1] - altitude[lo]) / run)
                      if run > 0 else gradient_color(0.0))
    # Fill under the profile with the same gradient colour as each segment.
    baseline = min(0.0, min(altitude))
    for (x0, y0, x1, y1), color in zip(
        zip(distance_km, altitude, distance_km[1:], altitude[1:]), colors
    ):
        ax.fill([x0, x1, x1, x0], [baseline, baseline, y1, y0],
                color=color, alpha=0.35, linewidth=0)
    segments = [
        [(x0, y0), (x1, y1)]
        for x0, y0, x1, y1 in zip(distance_km, altitude, distance_km[1:], altitude[1:])
    ]
    ax.add_collection(LineCollection(segments, colors=colors, linewidth=2.5))
    ax.set_xlim(distance_km[0], distance_km[-1])
    ax.set_ylim(min(altitude), max(altitude))
    ax.set_xlabel("Distance (km)")
    ax.set_ylabel("Elevation (m)")
    ax.set_title(f"{title} — elevation profile\n"
                 f"{distance_km[-1]:.2f} km · gain {gain:.0f} m · "
                 f"{altitude[0]:.0f} → {altitude[-1]:.0f} m")
    ax.legend(
        handles=[Line2D([0], [0], color=color, linewidth=3, label=label)
                 for _upper, color, label in GRADIENT_BUCKETS],
        title="Gradient", loc="best", fontsize=8,
    )
    ax.grid(True, alpha=0.3)
    return _png(fig)


def schematic_map(stream: Mapping | None, title: str,
                  meta: Mapping | None = None) -> io.BytesIO:
    """Schematic lat/lng trace (not to scale, no basemap)."""
    if not stream or not stream.get("latlng"):
        return _no_stream_figure(title, meta)
    latlng = _decimate(list(stream["latlng"]))
    lats = [p[0] for p in latlng]
    lngs = [p[1] for p in latlng]
    fig, ax = plt.subplots(figsize=(8, 6))
    ax.plot(lngs, lats, linewidth=1.2)
    ax.scatter([lngs[0]], [lats[0]], color="green", zorder=5, label="Start")
    ax.scatter([lngs[-1]], [lats[-1]], color="red", zorder=5, label="Finish")
    ax.set_xlabel("Longitude")
    ax.set_ylabel("Latitude")
    ax.set_title(f"{title} — schematic map")
    ax.legend()
    ax.grid(True, alpha=0.3)
    return _png(fig)


def pacing_chart(sim: Mapping, title: str) -> io.BytesIO:
    """Speed and power vs cumulative distance from a ``simulate()`` result.

    ``per_segment`` is downsampled for plotting; the surge (if any) is
    annotated in the title/subtitle rather than re-plotted.
    """
    per_segment = sim.get("per_segment") or []
    if not per_segment:
        raise ValueError("pacing_chart needs a simulation with per_segment data")
    sampled = _decimate(per_segment)
    distance_km, speeds, powers = [], [], []
    cumulative = 0.0
    for seg in sampled:
        cumulative += seg["distance_m"] / 1000.0
        distance_km.append(cumulative)
        speeds.append(seg["speed_mps"] * 3.6)
        powers.append(seg["power_w"])
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(distance_km, speeds, label="Speed (km/h)", linewidth=1.2)
    ax.set_xlabel("Distance (km)")
    ax.set_ylabel("Speed (km/h)")
    ax2 = ax.twinx()
    ax2.plot(distance_km, powers, color="tab:orange", label="Power (W)", linewidth=1.2)
    ax2.set_ylabel("Power (W)")
    subtitle = (f"{sim['avg_speed_kmh']:.1f} km/h avg · {sim['power_w']:.0f} W base "
                f"({sim['fraction_ftp']:.0%} FTP, {sim['mode']} mode)")
    if sim.get("surge"):
        s = sim["surge"]
        subtitle += (f" · surge {s['duration_s']:.0f}s @ {s['power_w']:.0f} W "
                     f"saves {s['time_saved_s']:.1f}s")
    ax.set_title(f"{title} — pacing\n{subtitle}")
    ax.grid(True, alpha=0.3)
    return _png(fig)


def surface_breakdown(surface_km: Mapping[str, float] | None, title: str) -> io.BytesIO:
    """Horizontal bar chart of distance per surface (km + %)."""
    if not surface_km:
        fig, ax = plt.subplots(figsize=(8, 3))
        ax.axis("off")
        ax.text(0.5, 0.5, f"{title}\nNo surface data available.",
                ha="center", va="center", fontsize=12)
        return _png(fig)
    items = sorted(surface_km.items(), key=lambda kv: -kv[1])
    total = sum(v for _, v in items) or 1.0
    fig, ax = plt.subplots(figsize=(8, max(3.0, 0.55 * len(items) + 1.5)))
    ax.barh([k for k, _ in items][::-1], [v for _, v in items][::-1])
    for y, (name, km) in enumerate(items[::-1]):
        ax.text(km + total * 0.01, y, f"{km:.2f} km ({km / total:.0%})", va="center")
    ax.set_xlabel("Distance (km)")
    ax.set_title(f"{title} — surface breakdown")
    ax.set_xlim(0, total * 1.25)
    return _png(fig)
