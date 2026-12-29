"""Visuals (Phase 4): charts rendered from raw streams + simulation results.

Geometry comes from ``data/zwift-data.json`` streams; simulation results
come from ``bot.physics`` / ``bot.strategy``. No network calls.
"""
from .charts import (
    elevation_profile,
    pacing_chart,
    schematic_map,
    surface_breakdown,
)
from .overview import build_route_overview

__all__ = ["elevation_profile", "pacing_chart", "schematic_map", "surface_breakdown",
           "build_route_overview"]
