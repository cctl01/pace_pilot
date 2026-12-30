"""SQLite rider profiles (weight, height, FTP) keyed by Discord user id.

Stdlib only, no network. One row per user; ``set_profile`` upserts.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from bot.physics import Rider

# Plausible human ranges; reject typos instead of storing nonsense.
WEIGHT_RANGE = (30.0, 200.0)   # kg
HEIGHT_RANGE = (120.0, 230.0)  # cm
FTP_RANGE = (50.0, 600.0)      # W


def _validate(weight_kg: float, height_cm: float, ftp_w: float) -> None:
    for label, value, (lo, hi) in (
        ("weight", weight_kg, WEIGHT_RANGE),
        ("height", height_cm, HEIGHT_RANGE),
        ("ftp", ftp_w, FTP_RANGE),
    ):
        if not lo <= value <= hi:
            raise ValueError(f"{label} must be {lo:g}-{hi:g}, got {value:g}")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS profiles (
               user_id INTEGER PRIMARY KEY,
               weight_kg REAL NOT NULL,
               height_cm REAL NOT NULL,
               ftp_w REAL NOT NULL
           )"""
    )
    return conn


def set_profile(db_path: str | Path, user_id: int, weight_kg: float,
                height_cm: float, ftp_w: float) -> dict:
    """Validate and upsert a rider profile. Returns the stored profile."""
    _validate(weight_kg, height_cm, ftp_w)
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO profiles (user_id, weight_kg, height_cm, ftp_w) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "weight_kg=excluded.weight_kg, height_cm=excluded.height_cm, "
            "ftp_w=excluded.ftp_w",
            (int(user_id), float(weight_kg), float(height_cm), float(ftp_w)),
        )
    return get_profile(db_path, user_id)


def get_profile(db_path: str | Path, user_id: int) -> dict | None:
    """Return ``{user_id, weight_kg, height_cm, ftp_w}`` or None."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT user_id, weight_kg, height_cm, ftp_w FROM profiles WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    return dict(row) if row else None


def delete_profile(db_path: str | Path, user_id: int) -> None:
    """Delete a rider profile if one exists."""
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM profiles WHERE user_id = ?", (int(user_id),))


def profile_to_rider(profile: dict) -> Rider:
    return Rider(
        weight_kg=float(profile["weight_kg"]),
        height_cm=float(profile["height_cm"]),
        ftp_w=float(profile["ftp_w"]),
    )
