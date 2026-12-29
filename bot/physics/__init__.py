"""Pure physics core (no Discord, no I/O). See bot.physics.core."""

from .core import (
    Bike,
    Rider,
    crr_for,
    power_at_speed,
    rider_cda,
    simulate,
    speed_at_power,
    sustainable_fraction,
)

__all__ = [
    "Bike",
    "Rider",
    "crr_for",
    "power_at_speed",
    "rider_cda",
    "simulate",
    "speed_at_power",
    "sustainable_fraction",
]
