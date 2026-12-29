"""Slash commands: /profile, /route, /race, /bike, /compare.

Handlers are thin: they resolve the profile, call ``bot.service`` (in a
thread, since ranking simulates), render ``bot.visuals`` charts, and
reply with embeds + PNG attachments. No network calls beyond Discord.
"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from bot import service
from bot.catalog import search_names
from bot.physics import Rider
from bot.store import get_profile, profile_to_rider, set_profile
from bot.visuals import elevation_profile, pacing_chart, schematic_map, surface_breakdown
from bot.visuals.overview import build_route_overview

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DB_PATH = Path(__file__).resolve().parent.parent.parent / "profiles.db"


def _file(buf: io.BytesIO, filename: str) -> discord.File:
    return discord.File(buf, filename=filename)


def _require_profile(user_id: int) -> Rider:
    profile = get_profile(DB_PATH, user_id)
    if not profile:
        raise ValueError("No profile set yet — use `/profile set` first.")
    return profile_to_rider(profile)


async def _route_autocomplete(interaction: discord.Interaction, current: str):
    return [
        app_commands.Choice(name=name, value=name)
        for name in search_names(interaction.client.catalog, current)
    ]


class ProfileGroup(app_commands.Group):
    """``/profile set`` and ``/profile show`` subcommands."""

    @app_commands.command(name="set", description="Set weight (kg), height (cm) and FTP (W)")
    @app_commands.describe(weight="Weight in kg", height="Height in cm", ftp="FTP in watts")
    async def set(self, interaction: discord.Interaction,
                  weight: float, height: float, ftp: float) -> None:
        try:
            profile = set_profile(DB_PATH, interaction.user.id, weight, height, ftp)
        except ValueError as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"✅ Profile saved: {profile['weight_kg']:g} kg, "
            f"{profile['height_cm']:g} cm, FTP {profile['ftp_w']:g} W."
        )

    @app_commands.command(name="show", description="Show your saved rider profile")
    async def show(self, interaction: discord.Interaction) -> None:
        profile = get_profile(DB_PATH, interaction.user.id)
        if not profile:
            await interaction.response.send_message(
                "No profile yet — use `/profile set` first.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Your profile: {profile['weight_kg']:g} kg, "
            f"{profile['height_cm']:g} cm, FTP {profile['ftp_w']:g} W."
        )


class ZwiftCog(commands.Cog):
    profile = ProfileGroup(name="profile", description="Manage your rider profile")

    def __init__(self, bot: discord.Client) -> None:
        self.bot = bot

    # --- /route ---------------------------------------------------------
    @app_commands.command(name="route", description="Route/segment info with elevation and map")
    @app_commands.describe(name="Route or segment name")
    @app_commands.autocomplete(name=_route_autocomplete)
    async def route(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer()
        try:
            rider = _require_profile(interaction.user.id)
            overview = await asyncio.to_thread(
                service.route_overview, self.bot.catalog, rider, name)
            info = service.route_info(self.bot.catalog, name)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        entry = service.find_entry(self.bot.catalog, name)
        embed = discord.Embed(
            title=f"{info['name']} ({info['kind']})",
            description=(
                f"World: {info['world'] or '?'}\n"
                f"Distance: {info['distance_km']} km · Elevation: {info['elevation_m']} m\n"
                f"Stream: {'yes' if info['has_stream'] else 'no (metadata only)'}"
            ),
        )
        files = [_file(build_route_overview(overview), "overview.png")]
        if entry["stream"]:
            files.append(_file(elevation_profile(entry["stream"], info["name"], entry["meta"]), "elevation.png"))
            files.append(_file(schematic_map(entry["stream"], info["name"], entry["meta"]), "map.png"))
        if info["surface_km"]:
            files.append(_file(surface_breakdown(info["surface_km"], info["name"]), "surfaces.png"))
        await interaction.followup.send(embed=embed, files=files)

    # --- /race ----------------------------------------------------------
    @app_commands.command(name="race", description="Top-5 bikes + expected duration + surge panel")
    @app_commands.describe(name="Route or segment name", laps="Number of laps (default 1)",
                           tt="TT mode: all-out FTP, no draft (default: race mode)")
    @app_commands.autocomplete(name=_route_autocomplete)
    async def race(self, interaction: discord.Interaction, name: str,
                   laps: int = 1, tt: bool = False) -> None:
        await interaction.response.defer()
        try:
            rider = _require_profile(interaction.user.id)
            plan = await asyncio.to_thread(
                service.race_plan, self.bot.catalog, rider, name,
                mode="tt" if tt else "race", laps=laps)
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        sim = plan["top_sim"]
        surge = sim.get("surge")
        surge_text = (
            f"Surge {surge['duration_s']:.0f}s @ {surge['power_w']:.0f} W "
            f"saves {surge['time_saved_s']:.1f}s vs base power."
            if surge else "No surge data."
        )
        embed = discord.Embed(
            title=f"🏁 {plan['entry']['meta']['name']} — {'TT' if tt else 'Race'} mode"
                  + (f" × {laps} laps" if laps > 1 else ""),
            description=(
                f"**#1 expected:** {service.format_duration(sim['time_s'])} "
                f"at {sim['power_w']:.0f} W ({sim['fraction_ftp']:.0%} FTP)"
                f"{' · draft on' if sim['draft_applied'] else ' · no draft'}\n\n"
                f"{service.format_top5(plan['ranking'])}\n\n"
                f"💡 Pick the highest-ranked setup you actually own.\n"
                f"⚡ {surge_text}"
            ),
        )
        files = [
            _file(pacing_chart(sim, plan["entry"]["meta"]["name"]), "pacing.png"),
            _file(elevation_profile(plan["entry"]["stream"], plan["entry"]["meta"]["name"],
                                    plan["entry"]["meta"]), "elevation.png"),
        ]
        await interaction.followup.send(embed=embed, files=files)

    # --- /bike ----------------------------------------------------------
    @app_commands.command(name="bike", description="Top-5 bike setups for a route/segment")
    @app_commands.describe(name="Route or segment name",
                           tt="TT mode: all-out FTP, no draft (default: race mode)")
    @app_commands.autocomplete(name=_route_autocomplete)
    async def bike(self, interaction: discord.Interaction, name: str, tt: bool = False) -> None:
        await interaction.response.defer()
        try:
            rider = _require_profile(interaction.user.id)
            result = await asyncio.to_thread(
                service.bike_ranking, self.bot.catalog, rider, name,
                mode="tt" if tt else "race")
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        embed = discord.Embed(
            title=f"🚲 {result['entry']['meta']['name']} — top 5 setups",
            description=service.format_top5(result["ranking"]),
        )
        await interaction.followup.send(embed=embed)

    # --- /compare -------------------------------------------------------
    @app_commands.command(name="compare", description="Compare two frames on the same wheelset")
    @app_commands.describe(name="Route or segment name", frame_a="First frame",
                           frame_b="Second frame", wheelset="Wheelset (front-wheel name)",
                           tt="TT mode: all-out FTP, no draft (default: race mode)")
    @app_commands.autocomplete(name=_route_autocomplete)
    async def compare(self, interaction: discord.Interaction, name: str,
                      frame_a: str, frame_b: str, wheelset: str, tt: bool = False) -> None:
        await interaction.response.defer()
        try:
            rider = _require_profile(interaction.user.id)
            result = await asyncio.to_thread(
                service.compare_setups, self.bot.catalog, rider, name,
                frame_a, frame_b, wheelset, mode="tt" if tt else "race")
        except ValueError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        a, b = result["a"], result["b"]
        faster = "A" if result["delta_s"] > 0 else "B"
        embed = discord.Embed(
            title=f"⚖️ {result['entry']['meta']['name']} — {frame_a} vs {frame_b}",
            description=(
                f"Wheelset: {wheelset} · {'TT' if tt else 'Race'} mode\n\n"
                f"**A — {a['frame']}:** {service.format_duration(a['sim']['time_s'])} "
                f"({a['sim']['avg_speed_kmh']:.1f} km/h)\n"
                f"**B — {b['frame']}:** {service.format_duration(b['sim']['time_s'])} "
                f"({b['sim']['avg_speed_kmh']:.1f} km/h)\n\n"
                f"**{faster} is faster by {abs(result['delta_s']):.1f}s.**"
            ),
        )
        await interaction.followup.send(embed=embed)


async def setup(bot: discord.Client) -> None:
    await bot.add_cog(ZwiftCog(bot))
