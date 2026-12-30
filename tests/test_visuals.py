"""Offline checks for the chart presentation."""
import pytest

from bot.visuals import charts
from bot.visuals.overview import build_route_overview


STREAM = {
    "distance": [0, 500, 1000, 1500],
    "altitude": [30, 45, 40, 60],
    "latlng": [[1, 1], [1.01, 1.02], [1.02, 1.01], [1.03, 1.03]],
}


@pytest.mark.parametrize("render", [
    lambda: charts.elevation_profile(STREAM, "Example route"),
    lambda: charts.schematic_map(STREAM, "Example route"),
    lambda: charts.surface_breakdown({"Tarmac": 1.2, "Gravel": 0.3}, "Example route"),
    lambda: charts.elevation_profile(None, "Example route", {"distance": 1.5}),
    lambda: charts.schematic_map(None, "Example route"),
    lambda: charts.surface_breakdown(None, "Example route"),
])
def test_charts_render_offline(render):
    assert render().getvalue().startswith(b"\x89PNG\r\n\x1a\n")


def test_pacing_chart_identifies_both_series(monkeypatch):
    original_png = charts._png
    labels = []

    def capture(fig):
        labels.extend(text.get_text() for text in fig.axes[0].get_legend().get_texts())
        return original_png(fig)

    monkeypatch.setattr(charts, "_png", capture)
    sim = {
        "per_segment": [
            {"distance_m": 500, "speed_mps": 10, "power_w": 200},
            {"distance_m": 500, "speed_mps": 11, "power_w": 240},
        ],
        "avg_speed_kmh": 37.8,
        "power_w": 220,
        "fraction_ftp": 0.88,
        "mode": "race",
        "surge": {"duration_s": 30, "power_w": 350, "time_saved_s": 2},
    }
    assert charts.pacing_chart(sim, "Example route").getvalue().startswith(b"\x89PNG\r\n\x1a\n")
    assert labels == ["Speed (km/h)", "Power (W)"]


def test_overview_renders_with_and_without_stream():
    overview = {
        "name": "Example route", "distance_km": 1.5, "elevation_m": 30,
        "world_name": "Watopia", "stream": STREAM, "segments_on_route": [],
        "preprocessed_segments": [{"distance_m": 1500, "surface": "Tarmac"}],
        "surface_km": {"Tarmac": 1.5},
    }
    assert build_route_overview(overview, logo_path=None).getvalue().startswith(b"\x89PNG\r\n\x1a\n")
    overview["stream"] = None
    assert build_route_overview(overview, logo_path=None).getvalue().startswith(b"\x89PNG\r\n\x1a\n")
