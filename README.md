# Zwift Discord Bot

Slash-command bot for Zwift route info, race pacing, and bike choice.
Race mode by default (sustainable %FTP + draft); `tt:true` = all-out FTP,
no draft. Top 5 complete setups (frame + wheelset) are ranked per route.

Commands:

| Command | What it does |
|---|---|
| `/profile set <weight> <height> <ftp>` | Save your rider profile (kg, cm, W) |
| `/profile show` | Show your saved profile |
| `/route <name>` | VacMasters overview card + elevation, map, surfaces |
| `/race <name> [laps] [tt]` | Top 5 + expected duration + surge what-if |
| `/bike <name> [tt]` | Top 5 bike setups only |
| `/compare <name> <frame A> <frame B> <wheelset> [tt]` | Two frames on one wheelset |

The bot never touches the network at runtime. All route/bike data comes
from a local snapshot in `data/`, produced by the Phase 1 export.
Charts use a navy-and-orange team-inspired palette; elevation colors
continue to indicate gradient bands.

## Fresh-clone setup

Prerequisites: Python ≥ 3.12, Node ≥ 22, `uv`.

```bash
uv sync                 # Python deps (discord.py, matplotlib, pytest)
npm install             # export script deps (zwift-data, tsx)
npm run export          # regenerate data/*.json from zwift-data + ZwiftInsider
```

`npm run export` needs network access (it fetches ZwiftInsider pages and
ZwiftMap polygons from GitHub at a pinned commit). The generated
`data/*.json` files are git-ignored; if you want to ship a snapshot
instead, commit them explicitly with `git add -f data/`.

## Running the bot

The token comes from the `DISCORD_TOKEN` environment variable, or from
a local `.env` file in the project root — never hardcoded, never
committed. A `.env` file is persistent across terminal sessions
(unlike `export`, which dies with the shell that set it):

```bash
# .env (git-ignored) — one line, no quotes needed:
DISCORD_TOKEN=your-full-bot-token-here

.venv/bin/python -m bot.main
```

Or, for a single terminal session:

```bash
export DISCORD_TOKEN="..."   # your bot token (see below)
.venv/bin/python -m bot.main
```

On startup the bot loads the catalog, registers the cog, and syncs
slash commands globally (`bot.tree.sync()` in `on_ready`). Global sync
can take up to an hour to propagate; for a test server, syncing to a
guild is faster (see `bot/main.py`).

### Creating the Discord application

1. https://discord.com/developers/applications → New Application.
   (This project uses application ID `1587078064716648561`.)
2. Bot → Reset Token, copy it into `DISCORD_TOKEN` (locally only).
3. Bot → Privileged Gateway Intents: enable **Server Members Intent** so
   the bot receives member-removal events. Message-content intent is not needed.
4. OAuth2 → URL Generator: scope `applications.commands`, no bot
   permissions needed. Invite with that URL to your test server.

## Autostart (recommended: systemd user service)

A cron `@reboot` entry starts the bot once and never restarts it on a
crash. A systemd user service restarts it automatically and survives
reboots. The token stays in `.env` — never put it in the unit file.

```bash
# unit file: ~/.config/systemd/user/zwift-bot.service
# (ExecStart=.venv/bin/python -m bot.main, WorkingDirectory=project root,
#  Restart=always, RestartSec=10)
systemctl --user daemon-reload
systemctl --user enable --now zwift-bot
systemctl --user status zwift-bot
journalctl --user -u zwift-bot -f   # logs
```

For the bot to start before you log in, enable linger once:

```bash
loginctl enable-linger lennart
```

Cron fallback (starts once at boot, no crash restart):

```cron
@reboot cd /home/lennart/Downloads/chatbot && .venv/bin/python -m bot.main >> bot.log 2>&1 &
```

## Tests

```bash
.venv/bin/python -m pytest -q
```

Includes an offline bot smoke test (`tests/test_phase5.py`): builds the
bot, loads the cog, and lists the registered commands — no gateway
connection, no token needed.

## Refreshing the data snapshot

```bash
npm run export
.venv/bin/python -m pytest -q   # contract tests must still pass
```

The export is deterministic apart from `manifest.json` timestamps.
If a refresh breaks a test, stop — do not patch physics or ranking to
make a command look right.

## Layout

```
scripts/export-zwift-data.ts   Phase 1 export (zwift-data + ZwiftInsider)
data/                          generated snapshot (git-ignored)
bot/physics/                   pure steady-state physics core
bot/strategy/                  calibration + ranking
bot/visuals/                   matplotlib charts + VacMasters overview
bot/commands/handlers.py       slash commands
bot/service.py                 presentation-independent layer
bot/store.py                   SQLite rider profiles (profiles.db)
bot/main.py                    entry point (DISCORD_TOKEN env var only)
```

Profiles are stored in `profiles.db` (SQLite, git-ignored), created on
first use. Missing profile → commands reply asking for `/profile set`
first. When a member leaves or is removed from any server using the bot,
their shared profile is deleted, including for any other servers. This
requires the Server Members Intent and only happens for removal events
received while the bot is connected; missed departures are not reconciled.
Routes without a stream render metadata-only visuals.
