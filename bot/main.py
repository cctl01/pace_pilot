"""Bot entry point. Token comes from the DISCORD_TOKEN env var, or from
a local .env file in the project root — never hardcoded. Run:
DISCORD_TOKEN=... .venv/bin/python -m bot.main"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import discord
from discord.ext import commands

from bot.catalog import load_catalog
from bot.commands.handlers import DATA_DIR, DB_PATH
from bot.store import delete_profile


def build_bot() -> commands.Bot:
    intents = discord.Intents.default()
    intents.members = True
    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.catalog = load_catalog(DATA_DIR)  # type: ignore[attr-defined]

    @bot.event
    async def on_ready() -> None:
        await bot.tree.sync()
        print(f"Logged in as {bot.user} (catalog: {DATA_DIR})")

    @bot.event
    async def on_raw_member_remove(payload: discord.RawMemberRemoveEvent) -> None:
        delete_profile(DB_PATH, payload.user.id)

    return bot


async def _run(token: str) -> None:
    bot = build_bot()
    await bot.load_extension("bot.commands.handlers")
    await bot.start(token)


def _clean_token(raw: str | None) -> str | None:
    """Strip whitespace and accidental surrounding quotes from a token.

    A paste that drags in a newline, space, or quote makes discord.py
    reject the token as "improper" before any login attempt; cleaning
    here fixes the common copy/paste cases without masking a genuinely
    wrong token.
    """
    if not raw:
        return None
    cleaned = raw.strip().strip('"').strip("'").strip()
    return cleaned or None


def _load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ.

    Only sets variables that are not already set, so a real environment
    variable always wins. Handles `export KEY=...`, quotes, comments,
    and blank lines. No external dependency. This makes the token
    persistent across terminal sessions — unlike `export`, which dies
    with the shell that set it.
    """
    path = path or Path(__file__).resolve().parent.parent / ".env"
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        os.environ[key] = value.strip().strip('"').strip("'").strip()


def main() -> None:
    _load_dotenv()
    token = _clean_token(os.environ.get("DISCORD_TOKEN"))
    if not token:
        print("DISCORD_TOKEN is not set; refusing to start.", file=sys.stderr)
        raise SystemExit(1)
    asyncio.run(_run(token))


if __name__ == "__main__":
    main()
