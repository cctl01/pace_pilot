"""Phase 5 offline smoke tests: bot builds, cog loads, commands register,
and the entry point refuses to start without a token.

No gateway connection, no token, no network — the live smoke test
(logging in and syncing commands) needs a real DISCORD_TOKEN and is
done manually per README.md.
"""
import asyncio
import os
from types import SimpleNamespace

import pytest


def test_member_removal_deletes_only_departing_users_profile(tmp_path, monkeypatch):
    from bot import main
    from bot.store import get_profile, set_profile

    db = tmp_path / "profiles.db"
    monkeypatch.setattr(main, "DB_PATH", db)
    monkeypatch.setattr(main, "load_catalog", lambda _: {})
    set_profile(db, 42, 75, 183, 250)
    set_profile(db, 43, 80, 180, 300)
    bot = main.build_bot()
    assert bot.intents.members

    asyncio.run(bot.on_raw_member_remove(SimpleNamespace(user=SimpleNamespace(id=42))))
    assert get_profile(db, 42) is None
    assert get_profile(db, 43) is not None
    asyncio.run(bot.on_raw_member_remove(SimpleNamespace(user=SimpleNamespace(id=42))))
    assert get_profile(db, 43) is not None


def test_bot_builds_and_cog_loads():
    from bot.main import build_bot

    async def _load():
        bot = build_bot()
        await bot.load_extension("bot.commands.handlers")
        return bot

    bot = asyncio.run(_load())
    assert "ZwiftCog" in bot.cogs
    assert bot.catalog["data_dir"].name == "data"


def test_all_app_commands_registered_on_bot():
    from bot.main import build_bot

    async def _load():
        bot = build_bot()
        await bot.load_extension("bot.commands.handlers")
        return bot

    bot = asyncio.run(_load())
    names = {c.name for c in bot.tree.get_commands()}
    assert names == {"profile", "route", "race", "bike", "compare"}
    profile = next(c for c in bot.tree.get_commands() if c.name == "profile")
    assert {s.name for s in profile.commands} == {"set", "show"}


def test_main_refuses_without_token(monkeypatch, capsys):
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    from bot.main import main

    with pytest.raises(SystemExit) as excinfo:
        main()
    assert excinfo.value.code == 1
    assert "DISCORD_TOKEN is not set" in capsys.readouterr().err


def test_clean_token_strips_paste_artifacts():
    from bot.main import _clean_token

    assert _clean_token(None) is None
    assert _clean_token("") is None
    assert _clean_token("   ") is None
    assert _clean_token('  "abc.def.ghi"\n') == "abc.def.ghi"
    assert _clean_token("'abc.def.ghi'") == "abc.def.ghi"
    assert _clean_token("abc.def.ghi") == "abc.def.ghi"


def test_load_dotenv_sets_token(tmp_path, monkeypatch):
    from bot.main import _load_dotenv

    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\n\nexport DISCORD_TOKEN="abc.def.ghi"\nOTHER=1\n')
    _load_dotenv(env_file)
    assert os.environ["DISCORD_TOKEN"] == "abc.def.ghi"
    assert os.environ["OTHER"] == "1"


def test_load_dotenv_does_not_override_real_env(tmp_path, monkeypatch):
    from bot.main import _load_dotenv

    monkeypatch.setenv("DISCORD_TOKEN", "real.token.value")
    env_file = tmp_path / ".env"
    env_file.write_text("DISCORD_TOKEN=file.token.value\n")
    _load_dotenv(env_file)
    assert os.environ["DISCORD_TOKEN"] == "real.token.value"


def test_load_dotenv_missing_file_is_ok(tmp_path):
    from bot.main import _load_dotenv

    _load_dotenv(tmp_path / "nope.env")  # must not raise


def test_no_hardcoded_token_in_bot_code():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "bot"
    for path in root.rglob("*.py"):
        text = path.read_text()
        # Tokens are long opaque strings; the only allowed reference is
        # the environment variable lookup in main.py.
        assert "DISCORD_TOKEN" not in text or path.name == "main.py", path
        assert "os.environ.get(\"DISCORD_TOKEN\")" in text or path.name != "main.py", path
