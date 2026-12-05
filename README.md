<div align="center">

<img src="dashboard/static/icon.png" alt="neixo" width="84" height="84">

<h1>neixo.</h1>

<p>
  <strong>Modular multi-tenant Discord bot built with <code>discord.py</code>, <code>wavelink</code>, and an embedded <code>FastAPI</code> studio.</strong><br>
  Music streaming &amp; synced karaoke, multimodal tool-calling AI, multiplayer games, server theme snapshots, PIL media processing, moderation, and full web governance — engineered in a monochrome aesthetic.
</p>

<p>
  <a href="https://vacuit.github.io/xo/#/commands"><img src="https://img.shields.io/badge/commands-433_across_15_categories-0b0b0f?style=for-the-badge&labelColor=141419" alt="433 Commands"></a>
  <a href="#architecture"><img src="https://img.shields.io/badge/cogs-46_modular_extensions-0b0b0f?style=for-the-badge&labelColor=141419" alt="46 Cogs"></a>
  <a href="https://github.com/Rapptz/discord.py"><img src="https://img.shields.io/badge/discord.py-2.7%2B-0b0b0f?style=for-the-badge&labelColor=141419" alt="discord.py 2.7+"></a>
  <a href="https://github.com/PythonistaGuild/Wavelink"><img src="https://img.shields.io/badge/wavelink-3.5%2B_%2F_NodeLink_v3-0b0b0f?style=for-the-badge&labelColor=141419" alt="wavelink 3.5+"></a>
  <a href="#web-dashboard"><img src="https://img.shields.io/badge/dashboard-FastAPI_%2B_OAuth2-0b0b0f?style=for-the-badge&labelColor=141419" alt="FastAPI Dashboard"></a>
  <a href="#development--tests"><img src="https://img.shields.io/badge/pytest-584_passing-0b0b0f?style=for-the-badge&labelColor=141419" alt="584 Passing Tests"></a>
</p>

<p>
  <a href="https://vacuit.github.io/xo/#/commands"><strong>Command Explorer</strong></a> &nbsp;·&nbsp;
  <a href="https://vacuit.github.io/xo/"><strong>Companion Site</strong></a> &nbsp;·&nbsp;
  <a href="https://discord.com/users/887382911924441139"><strong>Creator on Discord</strong></a> &nbsp;·&nbsp;
  <a href="#feature-suite"><strong>Features</strong></a> &nbsp;·&nbsp;
  <a href="#web-dashboard"><strong>Dashboard</strong></a> &nbsp;·&nbsp;
  <a href="#quick-start"><strong>Quick Start</strong></a>
</p>

</div>

---

> [!NOTE]
> **At a Glance:** `433` prefix &amp; slash commands (`15` categories, `13` native slash commands) across `46` dynamically loadable cogs, backed by SQLite WAL persistence, Discord Components V2 panels (`v2ui.py`), an OAuth2-protected admin control plane, and an interactive web command explorer at [**vacuit.github.io/xo**](https://vacuit.github.io/xo/).

---

## Architecture

```mermaid
flowchart LR
    subgraph Discord["Discord & Web Clients"]
        GW["Gateway & Slash Tree"]
        VC["Voice Channels (DAVE E2EE)"]
        UI["Components V2 Panels"]
        WEB["Admin Browser"]
    end

    subgraph Core["Neixo Runtime (neixo.py)"]
        BOT["discord.py 2.7+ Async Core"]
        COGS["46 Dynamic Cogs & Aliases"]
        ENG["Pure Engines (word_index / gameengines)"]
        PIL["Async Pillow Card & GIF Studio"]
    end

    subgraph External["Audio & AI Backends"]
        NL["NodeLink v3 / Lavalink (wavelink + nodelink_compat)"]
        LYR["Lyrics (syncedlyrics / LRCLIB / OVH)"]
        AI["NVIDIA NIM (Chat + FLUX.2 + Riva) / Intern-AI / OpenRouter / Together / Groq"]
    end

    subgraph Data["Storage & Control Plane"]
        DB["SQLite WAL (bot.db · theme.db · actions.db)"]
        CFG["Atomic JSON & TOML (ai_config.json · neixoset.toml)"]
        DASH["Embedded FastAPI Studio (127.0.0.1:8765)"]
        XO["Static Companion Site (vacuit.github.io/xo)"]
    end

    GW --> BOT
    UI --> BOT
    BOT --> COGS
    COGS --> ENG
    COGS --> PIL
    COGS --> NL
    NL --> VC
    COGS --> LYR
    COGS --> AI
    COGS --> DB
    COGS --> CFG
    WEB --> DASH
    DASH --> BOT
    DASH --> DB
    DASH --> CFG
    BOT -. "exports commands.json" .-> XO
```

---

## Feature Suite

### 1. Music, Synced Karaoke & Live Audio DSP

Built on [`wavelink 3.5+`](cogs/music.py) with a runtime [`nodelink_compat.py`](nodelink_compat.py) layer so **NodeLink v3** (native DAVE E2EE voice, `nodelinkLoad` telemetry, resilient WebSocket keepalive) and **Lavalink** run seamlessly side by side.

| Capability | Highlights |
|---|---|
| **Multi-Source Playback** | `.play` (YouTube / search), `.playytm` (YouTube Music), `.playsc` (SoundCloud), `.playbc` (Bandcamp), **Spotify** track / album / playlist ingestion (Spotify API + `spotifyscraper`), `.radio`, `.dailyhits` genre playlists, and `.similar` recommendations. |
| **Synced Lyrics & Karaoke** | `.sync` live-scrolling LRC karaoke synchronized with track position (`-5s` resync support), `.karaoke` track lookup, and paginated `.lyrics` cascading across `syncedlyrics` (Musixmatch, NetEase, Genius), LRCLIB, and `lyrics.ovh`. |
| **15 Live Audio DSP Filters** | Interactive `.preset` dropdown selector plus instant toggles: `bassboost`, `nightcore`, `lofi`, `slowed` (Slowed + Reverb), `eightd` (8D), `concert`, `dolby`, `heaven`, `instrumental`, `muffled`, `dreamcore`, `tremolocmd`, `vibrato`, `rotation`, `reverseroom`, and `.clearfilter`. |
| **Queue, Cards & Voice Hygiene** | Custom Pillow square artwork **Now Playing** cards, Discord Components V2 playback controls, `.playlist` personal SQLite playlists, `>50%` VC listener majority `.voteskip`, `.247` persistent VC mode, `.autopause` on empty channels, `.exportqueue`, `.dedupe`, and zombie-player timeout cleanup. |

---

### 2. Multimodal AI Assistant, Tools & Translation

Powered by [`cogs/ai.py`](cogs/ai.py) and [`ai_runtime.py`](ai_runtime.py) with isolated **Server** vs. **DM** configuration, hot-reloaded runtime routing (`data/ai_config.json`), and zero code edits required to swap providers, models, or personas.

- **Conversational Memory & Personas:** Trigger via `@Neixo` mention, reply, or whitelisted channels (`.aiadd`, `.dmadd`). Maintains a **150k-token / 120-message** budget-trimmed window (`HISTORY_TOKEN_BUDGET = 150_000`, `HISTORY_MSG_CAP = 120`), time-aware relative timestamps, `[REMEMBER: ...]` persistent user memory notes (`.mreset`, `.creset`), and custom system instructions/persona overrides.
- **Multi-Provider Routing & Vision:** Primary **NVIDIA NIM** multi-key rotation pool (`NVIDIA_API_KEY_1..3`), **Intern-AI**, **OpenRouter**, **Together AI**, and **Groq**, plus custom OpenAI-compatible HTTPS endpoints manageable live from `.model`, `.dmmodel`, `.nvidia`, or the web dashboard. Supports vision models (`VISION_MODELS`) for reading attached images.
- **8 Autonomous Tool Calls (`ALL_TOOL_NAMES`):**
  - `web_search` — live web lookup via DuckDuckGo (`ddgs`)
  - `web_fetch` — SSRF-hardened web page extraction (`fetch_safe_url`)
  - `image_search` — web image lookup
  - `gif_search` — instant TOML-curated emotion GIFs (`neixoset.toml`) & search fallback
  - `generate_image` — **NVIDIA NIM (`black-forest-labs/flux.2-klein-4b`)** with multi-key rotation and Pollinations fallback
  - `weather` — live weather and multi-day forecast
  - `wikipedia` — encyclopedia summaries
  - `search_commands` — live command syntax and feature discovery inside chat
- **Neural Translation (`.translate`):** English bidirectional translation across **36+ languages** powered by NVIDIA Riva (`nvidia/riva-translate-4b-instruct-v2`) and Groq LPU (`qwen/qwen3.8-27b`).

---

### 3. Multiplayer Games, Word Arena & Math-Optimal Engines

Word games share [`word_index.py`](word_index.py), packing **806,436 words** from [`assets/words_en.txt`](assets/words_en.txt) into 2-character prefix UTF-8 byte blobs (`~6 MB` RSS instead of duplicated Python sets), while turn-based board/card games run on stdlib-only [`gameengines.py`](gameengines.py).

| Game | Commands & Mechanics |
|---|---|
| **Tic-Tac-Toe** | `.ttt` — solo vs. optimal alpha-beta **minimax AI** (`ttt_bot_move`) or PvP interactive button board. |
| **Connect Four** | `.c4` — `6×7` interactive Discord Components lobby with PvP & bot opponent modes. |
| **Blackjack** | `.bj` — interactive Hit / Stand deck engine with soft-ace dealer stand-17 rules. |
| **Word Bomb** | `.bomb`, `.bombvotekick` — timed n-gram survival lobby backed by the packed 806k dictionary. |
| **Last Word** | `.lastword`, `.lwcheck`, `.lwstats`, `.lwstop`, `.lwvotekick` — word-chain survival emitting custom gradient winner cards. |
| **Arena & Word Games** | `.hangman`, `.acromania` (group acronym voting), and `.battleroyale` survival elimination. |
| **Channel & Party Games** | `.counting` (turn-validated streaks), `.bannedword` (hidden trap word), `.rps`, `.trivia`, `.wyr`, `.8ball`, `.choose`, plus `.top` and `.mgtop` leaderboards. |

---

### 4. Server Theme Snapshots, Fonts & Embed Studio

[`cogs/theme.py`](cogs/theme.py) and [`theme_manager.py`](theme_manager.py) isolate all theming state in `data/theme.db` (SQLite WAL) so servers can transform and revert aesthetics safely.

- **Full Snapshots & Undo:** Save named presets (`.theme save`, `.theme apply`, `.theme presets`, `.theme delete`), preview diffs before mutating channels/roles, and roll back the latest apply atomically with `.theme reset` / `.theme undo`.
- **Role & Server Styling:** Interactive slot-mapping wizard (`.theme setup`), `.theme role`, custom `.theme roleicon`, server icon & banner setters, and server-wide theme summaries (`.theme`).
- **Channel Prefixes & Unicode Typography:** Auto-scan existing prefixes (`.theme prefix scan`), batch add/remove prefixes (`.theme prefix add/remove`), apply ZWNJ-safe Unicode styles across categories or the whole server (`.theme font set/reset`), plus **18 standalone text transforms** in `.font` (`fullwidth`, `smallcaps`, `monospace`, `bold`, `italic`, `bolditalic`, `sans`, `sansbold`, `script`, `boldscript`, `fraktur`, `boldfraktur`, `double`, `bubble`, `square`, `upsidedown`, `strike`, `underline`).
- **Embed & JSON Builder:** Visual `.embed`, `.edit`, `.json`, and `.raw` generators matching the [companion web builder](https://vacuit.github.io/xo/#/builder).

---

### 5. PIL Graphics Studio & Animated GIF Lab

CPU-bound Pillow work is offloaded asynchronously via `asyncio.to_thread` with pixel-limit & SSRF guards (`safe_fetch_bytes`).

- **11 Image & GIF Commands ([`cogs/gif_editor.py`](cogs/gif_editor.py)):** `.gif`, `.fadegif`, `.spingif` (45-degree rotation), `.zoomgif` (smooth in/out/fade), `.bouncegif` (eased bounce), `.textgif` (shifting-font animated text), `.upscale` (`1x–6x`), `.downscale`, `.lowquality`, `.bar` (colored bar/border), and `.thisu` (POV overlay using `assets/pov.gif`).
- **Custom Rendered PNG Cards:**
  - **Gradient Tier Cards** (`.tiercard`): Center-cropped avatars with **17 color presets** (`pink`, `rose`, `midnight`, `neon`, `ocean`, `sunset`, `gold`, etc.) rendered with `assets/BarberChop.otf`.
  - **Quote Cards** (`.quote`): Reply or pass a Discord message link to render dark aesthetic attribution cards.
  - **Welcome & Milestone Cards** (`cogs/welcome.py`, `cogs/milestones.py`): Glassmorphic join & member-count celebration cards.
  - **Rank, Activity & Server Digests** (`cogs/leveling.py`, `cogs/serverstats.py`, `cogs/digest.py`): XP rank cards, `.serverinfo` cards, personal activity snapshots (`.me`, `.mydigest`), and automated daily/weekly/monthly `.digest` analytics reports.

---

### 6. Moderation, Anti-Spam Traps & Security

All moderation commands validate native Discord permissions alongside staff tiers, enforce role hierarchy (`author.top_role > target.top_role` and `bot.top_role > target.top_role`), and preserve server-owner immunity.

- **Core Mod Suite & Background Expiry Sweeper ([`cogs/warns.py`](cogs/warns.py)):** `.warn`, `.unwarn`, `.warnings`, `.warn log`, `.warn clear`, `.kick`, `.ban`, `.unban`, `.tempban`, `.timeout`, `.untimeout`, plus message cleanup (`.purge`). Automatic progressive penalties (`3 warns = 1h timeout`, `5 warns = ban`) and persistent background unban sweeper.
- **Automated Bait Traps ([`cogs/admin.py`](cogs/admin.py)):** Configure honeypot channels (`.bait`) that catch automated spam/raid accounts with configurable jail roles, exempt roles, ban delays, forgive workflows, and dedicated ban audit logs.
- **Anonymous Confessions ([`cogs/confessions.py`](cogs/confessions.py)):** `/confess` modal & `.confess_setup` anonymous posting pipeline with Components V2 controls and staff-only `.cid` lookup.
- **Supreme Role & Channel Governance ([`cogs/supreme.py`](cogs/supreme.py), `neixo.py`):** Per-guild `.supreme` authorization tier, per-channel command allow/deny rules (`Allow` / `Deny`), per-guild `.enable`/`.disable` command toggles, global `.alias` rewrites, ignore lists, and server approval gating (`is_guild_approved`).
- **Message Recovery & Chaotic Fun ([`cogs/snipe.py`](cogs/snipe.py), `cogs/fun.py`):** `.snipe` (deleted), `.esnipe` (edited), `.rsnipe` (removed reactions), `.clearsnipe`, and moderation `.uwulock` / `.harduwulock` / `.uwulist` text filters.

---

### 7. Leveling, Social Kinship, Temp Voice & Server Utilities

- **SQLite XP & Voice Leveling ([`cogs/leveling.py`](cogs/leveling.py)):** Tracks message & voice-minute XP per guild (`user_xp` table), auto-awards `level_roles`, renders custom rank cards (`.rank`), and surfaces `.levelleaderboard`.
- **Social Family Tree & Anime Actions ([`cogs/social.py`](cogs/social.py), [`cogs/actions.py`](cogs/actions.py)):** Multi-generational kinship graph supporting `.marry` / `.divorce`, `.adopt` / `.makeparent` / `.disown` / `.emancipate`, recursive `.tree`, `.relationship`, `.family`, `.familytop`, `.orphans`, `.optout`, `.socialaudit`, `.ship`, and **52 anime reaction GIF commands** (`.hug`, `.pat`, `.kiss`, `.bonk`, `.slap`, etc. via `nekos.best` + `gifukai.com` fallback, persisted in `data/actions.db`).
- **Join-to-Create Temp Voice ([`cogs/tempvoice.py`](cogs/tempvoice.py)):** Tap-to-enter voice hubs spawning customizable `{owner}'s room` / `{count}` temporary VCs with `.lock`, `.unlock`, `.limit`, `.rename`, owner handoff on leave, and auto-cleanup when empty.
- **Vanity URL Status Tracker ([`cogs/vanity.py`](cogs/vanity.py)):** Monitors member custom statuses for your configured substring and automatically grants supporter roles and announcements.
- **Community & Utility Suite:** **Starboard** & emoji protection (`cogs/serverstats.py`), **Reaction tracking** (`.rc`, `.rctop`, `.rtop`), **Disboard bump reminders** (`.bumpreminder`, `.bumps`), **Giveaways** (`.giveaway`, `.reroll`), **Keyword Auto-Responder** with dynamic template variables (`.auto`), **Sticky messages** (`.sticky`), **AFK auto-mentions** (`.afk`), **Reminders & Birthdays** (`.remind`, `.bday`), **Live Polls** (`.poll`), **AniList** anime/manga lookup (`.anilist`, `.anime`), **Weather** (`.weather`), **Urban Dictionary** (`.urban`), **Reverse Image Search** (`.reverse`), **Calculator & Timezones** (`.calc`, `.timezone`), and **Bot Profile & 5-Slot RPC Cycler** (`cogs/profile.py`).

---

## Web Dashboard

[`dashboard/`](dashboard/app.py) launches an embedded FastAPI + Jinja2 control plane (default `127.0.0.1:8765`, reverse-proxy ready) styled in a glassmorphic dark UI with a live HTML5 canvas starfield.

### Security & Auth Model

- **Discord OAuth2 Session Auth:** Restricted strictly to `CREATOR_ID` / `CREATOR_IDS` and `DASHBOARD_ADMIN_IDS` (`NotAuthenticatedError` redirects cleanly to `/login`).
- **Hardened HTTP & Cookies:** HMAC-signed `neixo_session` cookies, per-IP sliding-window login rate limiter (`login_limiter` = `10 req / 60s`), form/API CSRF token checks, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, strict `Content-Security-Policy`, and disabled Swagger/OpenAPI schemas (`docs_url=None`).

### Control Views

| Route | View | Capabilities |
|---|---|---|
| `/` | **Overview** | Live gateway latency, RSS memory, uptime, guild/member reach, active VC streams (`/api/telemetry`), NodeLink/Lavalink node health, and loaded extension registry. |
| `/guilds` · `/guilds/{id}` | **Connected Servers** | Approve/unapprove or leave guilds, edit guild whitelists and AI channels, inspect XP/voice rankings, warnings, confessions, and active giveaways. |
| `/moderation` | **Moderation Studio** | Cross-guild warning ledger and confession stream inspection & cleanup. |
| `/data` | **Global Data Store** | SQLite XP & voice-time leaderboards with inline XP editing, active giveaways, and scheduled reminders. |
| `/admin` | **Admin Control Studio** | Maintenance mode toggle, hot-reload individual/all cogs, persist cog enable/disable state, toggle commands globally, manage command `.alias` rewrites, edit bot avatar/banner/username, configure the 5-slot RPC presence cycler, inspect live logs (`/admin/logs/recent`), and trigger process restart (`DASHBOARD_RESTART_CMD`). |
| `/models` | **AI Studio & Model Lab** | Add API keys & custom OpenAI-compatible HTTPS endpoints, pull live `/models` catalogs, test prompts & compare latency in an interactive workbench, and tune Server vs. DM models, temperatures, fallbacks, tool toggles, and personas live in `data/ai_config.json`. |
| `/audit` | **Audit Trail** | Searchable log of administrative mutations across bot and dashboard actions. |

---

## Command Reference (`433` Commands · `15` Categories)

Browse interactive usage strings, examples, parameters, aliases, and permissions in the **[xo Command Explorer](https://vacuit.github.io/xo/#/commands)** — or use `.help [command]` / `/help [command]` directly inside Discord.

| Category | Commands | Highlights |
|---|---|---|
| **Fun** | `89` | `52` anime actions, `.marry`, `.adopt`, `.tree`, `.ship`, `.tiercard`, `.quote`, `.snipe`, `.uwulock`, `.rps`, `.trivia`, `.8ball` |
| **Admin** | `62` | `.setup`, `.bait`, `.digest`, `.welcome`, `.milestone`, `.auto`, `.supreme`, `.approve`, `.whitelist`, `.cmd`, `.enable`, `.disable`, `.alias` |
| **Music** | `62` | `.play`, `.playsc`, `.playbc`, `.playytm`, `.sync`, `.karaoke`, `.lyrics`, `.preset`, `15` DSP filters, `.playlist`, `.247`, `.autopause`, `.radio` |
| **Theme** | `59` | `.theme setup/save/apply/reset/undo`, `.theme role/roleicon`, `.theme prefix`, `.theme font`, `.embed`, `.edit`, `.json`, `.raw` |
| **Utility** | `58` | `.afk`, `.remind`, `.bday`, `.tempvoice` (`.lock`/`.limit`/`.rename`), `.translate`, `.starboard`, `.sticky`, `.giveaway`, `.bumpreminder`, `.font`, `.anilist`, `.weather`, `.urban`, `.reverse` |
| **Minigames** | `21` | `.ttt`, `.c4`, `.bj`, `.bomb`, `.lastword`, `.hangman`, `.acromania`, `.battleroyale`, `.counting`, `.bannedword`, `.mgtop` |
| **Profile** | `20` | `.avatar`, `.banner`, `.userinfo`, `.roleinfo`, bot identity (`.botpfp`, `.botbanner`, `.setavatar`, `.setbio`), `.rpc` cycler |
| **AI** | `16` | `.ask`, `.model`, `.dmmodel`, `.nvidia`, `.aiadd`/`.airemove`/`.ailist`, `.dmadd`/`.dmremove`, `.crefresh`/`.creset`, `.mreset`/`.mrestore` |
| **Moderation** | `11` | `.warn`, `.unwarn`, `.warnings`, `.kick`, `.ban`, `.tempban`, `.unban`, `.timeout`, `.untimeout`, `.warn clear`, `.warn log` |
| **Image** | `11` | `.gif`, `.fadegif`, `.spingif`, `.zoomgif`, `.bouncegif`, `.textgif`, `.upscale`, `.downscale`, `.lowquality`, `.bar`, `.thisu` |
| **Leveling** | `9` | `.rank`, `.levelleaderboard`, `.levelrole`, `.levelnotify`, `.givexp`, `.enable`, `.disable`, `.server`, `.remove` |
| **Vanity** | `7` | `.vanity`, `.config`, `.substring`, `.role`, `.channel`, `.message`, `.reset` |
| **Reactions** | `5` | `.rc`, `.rctop`, `.rtop`, `.rsr`, `.rur` |
| **Staff** | `2` | `.confess_setup`, `.cid` |
| **Help** | `1` | `.help` (plus `13` native slash commands: `/play`, `/skip`, `/pause`, `/resume`, `/queue`, `/nowplaying`, `/confess`, `/ping`, `/avatar`, `/banner`, `/serverinfo`, `/echo`, `/help`) |

<details>
<summary><strong>Explore Complete Module & Cog Map (46 Loadable Cogs)</strong></summary>

| Domain | Modules |
|---|---|
| **Core & Runtime** | [`neixo.py`](neixo.py), [`utils.py`](utils.py), [`v2ui.py`](v2ui.py), [`neixoconfig.py`](neixoconfig.py), [`neixoset.toml`](neixoset.toml), [`print_help.py`](print_help.py) |
| **Music & Audio** | [`cogs/music.py`](cogs/music.py), [`cogs/playlists.py`](cogs/playlists.py), [`cogs/music_helpers.py`](cogs/music_helpers.py), [`cogs/music_views.py`](cogs/music_views.py), [`nodelink_compat.py`](nodelink_compat.py) |
| **AI & Language** | [`ai_runtime.py`](ai_runtime.py), [`cogs/ai.py`](cogs/ai.py), [`cogs/translate.py`](cogs/translate.py) |
| **Games & Word Arena** | [`gameengines.py`](gameengines.py), [`word_index.py`](word_index.py), [`cogs/minigames.py`](cogs/minigames.py), [`cogs/lastword.py`](cogs/lastword.py), [`cogs/acromania.py`](cogs/acromania.py), [`cogs/battleroyale.py`](cogs/battleroyale.py), [`cogs/hangman.py`](cogs/hangman.py), [`cogs/counting.py`](cogs/counting.py), [`cogs/bannedword.py`](cogs/bannedword.py) |
| **Theming & Embeds** | [`theme_manager.py`](theme_manager.py), [`cogs/theme.py`](cogs/theme.py), [`cogs/theme_helpers.py`](cogs/theme_helpers.py), [`cogs/theme_views.py`](cogs/theme_views.py), [`cogs/embedmaker.py`](cogs/embedmaker.py), [`cogs/font.py`](cogs/font.py) |
| **Media & Visual Cards** | [`cogs/gif_editor.py`](cogs/gif_editor.py), [`cogs/tiercard.py`](cogs/tiercard.py), [`cogs/quote.py`](cogs/quote.py), [`cogs/welcome.py`](cogs/welcome.py), [`cogs/milestones.py`](cogs/milestones.py) |
| **Moderation & Governance** | [`cogs/warns.py`](cogs/warns.py), [`cogs/admin.py`](cogs/admin.py), [`cogs/supreme.py`](cogs/supreme.py), [`cogs/confessions.py`](cogs/confessions.py), [`cogs/snipe.py`](cogs/snipe.py), [`cogs/check.py`](cogs/check.py), [`cogs/help.py`](cogs/help.py) |
| **Community & Utilities** | [`cogs/leveling.py`](cogs/leveling.py), [`cogs/serverstats.py`](cogs/serverstats.py), [`cogs/digest.py`](cogs/digest.py), [`cogs/social.py`](cogs/social.py), [`cogs/actions.py`](cogs/actions.py), [`cogs/reactions.py`](cogs/reactions.py), [`cogs/tempvoice.py`](cogs/tempvoice.py), [`cogs/vanity.py`](cogs/vanity.py), [`cogs/bumps.py`](cogs/bumps.py), [`cogs/giveaways.py`](cogs/giveaways.py), [`cogs/autoresponse.py`](cogs/autoresponse.py), [`cogs/sticky.py`](cogs/sticky.py), [`cogs/afk.py`](cogs/afk.py), [`cogs/reminders.py`](cogs/reminders.py), [`cogs/utility_tools.py`](cogs/utility_tools.py), [`cogs/reverse.py`](cogs/reverse.py), [`cogs/userinfo.py`](cogs/userinfo.py), [`cogs/profile.py`](cogs/profile.py), [`cogs/fun.py`](cogs/fun.py), [`cogs/misc.py`](cogs/misc.py) |
| **Dictionary Tooling** | [`tools/expand_dictionary.py`](tools/expand_dictionary.py), [`tools/merge_urban_dictionary.py`](tools/merge_urban_dictionary.py), [`tools/search_words.py`](tools/search_words.py) |

</details>

---

## Project Layout

```text
neixo/
├── neixo.py                  # Bot bootstrap, gateway events, prefix/slash dispatcher, cog loader
├── utils.py                  # SQLite WAL engine, atomic JSON I/O, permission checks, SSRF-safe HTTP helpers
├── v2ui.py                   # Discord Components V2 builders (LayoutView, OwnedLayoutView, pagination)
├── ai_runtime.py             # Shared runtime AI config, multi-provider registry, masked credential store
├── nodelink_compat.py        # Runtime shim patching wavelink 3.5.x for NodeLink v3 events & stats
├── gameengines.py            # Pure-stdlib Tic-Tac-Toe minimax, Connect Four, and Blackjack engines
├── word_index.py             # Prefix-packed UTF-8 index (~806k words in ~6 MB RSS)
├── theme_manager.py          # Isolated SQLite WAL theme store (snapshots, presets, undo, unicode fonts)
├── neixoconfig.py            # Validated loader for neixoset.toml branding, emojis, and GIFs
├── neixoset.toml             # Editable bot branding, custom emoji IDs, and SFW reaction GIF pools
├── print_help.py             # Static metadata exporter generating commands.json for the xo site
├── cogs/                     # 46 loadable cog extensions + music/theme helper & view modules
├── dashboard/                # FastAPI + Jinja2 OAuth2 admin studio, live telemetry, and Model Lab
├── assets/                   # Dictionary wordlist (words_en.txt), BarberChop.otf font, pov.gif mask
├── tools/                    # Dictionary expansion, Urban Dictionary merge, and prefix search CLI scripts
└── tests/                    # 66 pytest modules (584 unit & integration tests)
```

---

## Quick Start

### Prerequisites

- **Python 3.11+** (`3.12` recommended)
- A running **NodeLink v3** or **Lavalink** audio node (default `http://localhost:2333`)
- A **Discord Bot Token** from the [Discord Developer Portal](https://discord.com/developers/applications) with **Privileged Gateway Intents** (`Presence`, `Server Members`, `Message Content`) enabled

### Installation

```bash
git clone https://github.com/vacuit/neixo.git
cd neixo

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Populate DISCORD_TOKEN, CREATOR_ID / CREATOR_IDS, LAVALINK_*, and optional API keys
```

### Run

```bash
python neixo.py
```

On first launch, Neixo automatically initializes `data/bot.db`, `data/theme.db`, and `data/actions.db` in SQLite WAL mode. If `DASHBOARD_ENABLED=1` and `DISCORD_CLIENT_ID` / `OAUTH_REDIRECT_URI` are configured, the FastAPI dashboard starts automatically on `DASHBOARD_HOST:DASHBOARD_PORT` (`127.0.0.1:8765`).

> [!TIP]
> Slash commands are **not** synced automatically on every boot to avoid Discord `429` rate limits. Set `SYNC_COMMANDS_ON_STARTUP=true` temporarily in `.env` on your first run (or invoke `.syncslash` in Discord) once the bot is online.

---

## Configuration

### Environment Variables ([`.env.example`](.env.example))

<details>
<summary><strong>View All Environment Variables</strong></summary>

| Variable | Default | Purpose |
|---|---|---|
| `DISCORD_TOKEN` | *(required)* | Discord bot gateway token |
| `CREATOR_ID` / `CREATOR_IDS` | — | Bot creator Discord user ID(s) with global authority |
| `PRIMARY_GUILD_ID` | — | Optional primary guild ID fallback |
| `DEFAULT_APPROVED_GUILDS` | — | Comma-separated guild IDs pre-approved on fresh DB initialization |
| `PORTAL_URL` / `DISCORD_INVITE_URL` | — | Optional external portal or invite URL surfaced by commands |
| `SYNC_COMMANDS_ON_STARTUP` | `false` | Sync application slash tree at boot (`true` only when needed) |
| `LAVALINK_URI` | `http://localhost:2333` | NodeLink v3 / Lavalink REST & WebSocket endpoint |
| `LAVALINK_PASS` | `youshallnotpass` | Audio node authorization password |
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | — | Spotify metadata API credentials for `.play` |
| `GENIUS_ACCESS_TOKEN` | — | Optional Genius API token for lyrics lookup |
| `NVIDIA_API_KEY_1..3` | — | NVIDIA NIM key pool (chat rotation, vision, Riva translate, FLUX.2 image gen) |
| `GROQ_API_KEY` | — | Groq API key (used for fast `.translate` inference) |
| `INTERN_AI_API_KEY` | — | Optional Intern-AI provider key |
| `OPENROUTER_API_KEY` / `TOGETHER_API_KEY` | — | Optional fallback AI provider keys |
| `DASHBOARD_ENABLED` | `1` | Enable (`1`/`true`) or disable (`0`) embedded FastAPI server |
| `DASHBOARD_HOST` / `DASHBOARD_PORT` | `127.0.0.1` · `8765` | Bind host & port for the admin dashboard |
| `DASHBOARD_SECRET` | *(ephemeral random)* | Cookie signing secret (`secrets.token_urlsafe(48)`) |
| `DISCORD_CLIENT_ID` / `DISCORD_CLIENT_SECRET` | — | Discord OAuth2 app credentials for dashboard sign-in |
| `OAUTH_REDIRECT_URI` | — | Public OAuth2 callback URL (e.g. `https://your-domain/callback`) |
| `DASHBOARD_ADMIN_IDS` | — | Comma-separated Discord user IDs permitted into the dashboard |
| `DASHBOARD_TRUSTED_PROXIES` | — | Trusted reverse-proxy IPs for forwarded headers / rate limits |
| `DASHBOARD_RESTART_CMD` | `sudo -n systemctl restart neixo` | Command executed by the dashboard's restart button |

</details>

### Branding & Curated GIFs ([`neixoset.toml`](neixoset.toml))

Edit [`neixoset.toml`](neixoset.toml) without modifying Python code:

- `neixoname` & `embedcolor` — default bot branding & monochrome hex color (`"0x000000"`)
- `[neixoemojis]` — custom server emoji overrides rendered across embeds and status indicators
- `[gifs.<emotion>]` — curated SFW Tenor URLs (`happy`, `sad`, `angry`, `shocked`, `shy`, `love`, `laugh`, `cry`, `dance`, `hmph`, `tch`) checked instantaneously by AI `gif_search` before falling back to web search

---

## Development & Tests

```bash
# Run the test suite (66 test files · 584 tests; test_music_permissions.py excluded via pyproject.toml)
pytest tests/ -q

# Lint codebase with Ruff (configured in pyproject.toml)
ruff check .

# Export updated command metadata for the companion xo static explorer
python print_help.py
```

### Companion Repository

- **[`vacuit/xo`](https://github.com/vacuit/xo)** ([**Live Site**](https://vacuit.github.io/xo/)) — zero-build static landing page, interactive **Command Explorer**, and Discord **Embed Builder** fed directly by `commands.json` generated from [`print_help.py`](print_help.py).
