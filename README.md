# Neixo

Modular Discord bot (`discord.py` + `wavelink`) with music playback, real-time synced lyrics, AI chat, leveling, server theming, moderation, minigames, and an embedded FastAPI admin dashboard.

> **Command Explorer & Site:** [vacuit.github.io/xo](https://vacuit.github.io/xo/) · **Creator:** [Discord](https://discord.com/users/887382911924441139)

---

## Features

- **Music & Synced Lyrics:** Audio streaming via NodeLink v3 / Lavalink (`wavelink`), queue controls, saved playlists, audio presets/filters, and millisecond-synced karaoke lyrics (Musixmatch, NetEase, Genius, LRCLIB, OVH).
- **AI Chat & Studio:** Multi-provider chat and image generation with tool calling (web search, fetch, GIF search, weather, Wikipedia), per-server/DM settings, and live model testing in the dashboard.
- **Moderation & Security:** Bait traps, progressive warnings, tempbans, snipe logs, confessions, vanity status tracking, and per-guild command allowlists.
- **Themes & Profiles:** Server theme snapshots (channel prefixes, role styles, fonts, icons), custom rank/profile cards, and per-guild avatars.
- **Games & Utilities:** Word Bomb, Connect 4, Tic-Tac-Toe, Hangman, Acromania, Battle Royale, Last Word, reminders, birthdays, reaction roles, and GIF tools.
- **Web Dashboard:** FastAPI control panel (`dashboard/`, `127.0.0.1:8765`) gated by Discord OAuth2 (`CREATOR_ID` / `DASHBOARD_ADMIN_IDS`) for live metrics, cog reloads, guild approval, AI model routing, and audit logs.

---

## Quick Start

### Requirements

- Python 3.11+ (`3.12` recommended)
- A running **NodeLink v3** or **Lavalink** audio server (`LAVALINK_URI`, default `http://127.0.0.1:2333`)
- Discord bot token ([Discord Developer Portal](https://discord.com/developers/applications))

### Setup

```bash
git clone https://github.com/vacuit/neixo.git
cd neixo

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your DISCORD_TOKEN, CREATOR_ID, and optional API keys
```

Run the bot:

```bash
python neixo.py
```

On first run, SQLite state is initialized in `data/bot.db`. Branding, custom emojis, and SFW reaction GIFs can be customized in `neixoset.toml`.

---

## Environment Variables

See [`.env.example`](.env.example) for all options:

| Variable | Purpose |
|---|---|
| `DISCORD_TOKEN` | Discord bot token (required) |
| `CREATOR_ID` / `CREATOR_IDS` | Bot creator Discord user ID(s) |
| `DEFAULT_APPROVED_GUILDS` | Comma-separated guild IDs pre-approved on fresh DB init |
| `PRIMARY_GUILD_ID` | Optional primary guild ID fallback |
| `LAVALINK_URI` / `LAVALINK_PASS` | NodeLink / Lavalink endpoint and password |
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | Spotify metadata lookup for music |
| `GENIUS_ACCESS_TOKEN` | Genius lyrics lookup |
| `NVIDIA_API_KEY_1..3` / `GROQ_API_KEY` | AI chat & translation providers |
| `DASHBOARD_SECRET` / `DISCORD_CLIENT_ID` / `DISCORD_CLIENT_SECRET` / `OAUTH_REDIRECT_URI` | FastAPI OAuth2 admin dashboard |

---

## Development & Tests

```bash
pytest tests/
ruff check .
python print_help.py   # regenerates commands.json
```
