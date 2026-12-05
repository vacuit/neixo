from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import urllib.parse
from collections import deque
from typing import cast

import aiohttp
import discord
import syncedlyrics
import wavelink
from discord.ext import commands
from discord.ui import Select

import cogs.music_helpers
import cogs.music_views

from cogs.music_helpers import (
    SEARCH_RETRIES,
    SEARCH_RETRY_DELAY,
    SOUNDCLOUD_RE,
    SPOTIFY_ALBUM_RE,
    SPOTIFY_BATCH_SIZE,
    SPOTIFY_PLAYLIST_CAP,
    SPOTIFY_PLAYLIST_RE,
    SPOTIFY_TRACK_RE,
    _err_embed,
    _fmt_time,
    _gen_music_card,
    _is_bandcamp_url,
    _is_spotify_url,
    _is_track_allowed,
    _ok_embed,
    _parse_lrc,
    _scrape_spotify_playlist,
    _search_bandcamp,
    _spotify,
)
from cogs.music_views import (
    GenreView,
    LoopView,
    LyricsPaginationView,
    NowPlayingView,
    QueueView,
    SCRetryView,
    SimilarView,
)
from neixoconfig import Neixoemojis
from v2ui import (
    OwnedLayoutView,
    check_limits,
    panel,
    send_panel,
)
from utils import (
    DATA_DIR,
    get_embed_color,
    help_meta,
    is_owner_or_creator,
    is_safe_url,
    load_json,
    save_json,
)

# ── cogs/music.py ───────────────────────────────────────────────
MUSIC_LOCKED = False
AUTOPAUSE_FILE = f"{DATA_DIR}/autopause.json"

COG_META = {
    "category": "music",
    "label": "Music",
    "desc": "Music playback, queue controls, and audio filters.",
    "owner": False,
}


async def _safe_react(msg_or_ctx, emoji: str = "<:pinklotus:1263556545686405170>"):
    try:
        msg = msg_or_ctx.message if hasattr(msg_or_ctx, "message") else msg_or_ctx
        if msg:
            await msg.add_reaction(emoji)
    except Exception:
        pass


class MusicConfirmView(OwnedLayoutView):
    def __init__(self, author_id: int, on_confirm, action_text: str = "confirmed", guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=15)
        self.on_confirm = on_confirm
        self.action_text = action_text
        self.guild_id = guild_id
        self.prompt_text = f"-# other listeners are in vc · {action_text}?"

        self.confirm_button = discord.ui.Button(label="confirm", style=discord.ButtonStyle.secondary)
        self.confirm_button.callback = self.confirm_btn
        self.cancel_button = discord.ui.Button(label="cancel", style=discord.ButtonStyle.secondary)
        self.cancel_button.callback = self.cancel_btn
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.prompt_text),
                discord.ui.ActionRow(self.confirm_button, self.cancel_button),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        perms = getattr(interaction.user, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))
        if interaction.user.id == self.author_id or is_staff:
            return True
        await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        return False

    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button | None = None):
        perms = getattr(interaction.user, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))
        if interaction.user.id != self.author_id and not is_staff:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.clear_items()
        self.add_item(panel(self.guild_id, discord.ui.TextDisplay(f"-# {self.action_text}.")))
        await interaction.response.edit_message(view=self)
        self.stop()
        await self.on_confirm()

    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button | None = None):
        perms = getattr(interaction.user, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))
        if interaction.user.id != self.author_id and not is_staff:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.clear_items()
        self.add_item(panel(self.guild_id, discord.ui.TextDisplay("-# cancelled.")))
        await interaction.response.edit_message(view=self)
        self.stop()

    async def on_timeout(self):
        for item in self.walk_children():
            if hasattr(item, "disabled"):
                item.disabled = True


StopConfirmView = MusicConfirmView


log = logging.getLogger(__name__)

PLAYBACK_RETRY_LIMIT = 2
PLAYBACK_RETRY_BASE_DELAY = 1.5
_RETRYABLE_PLAYBACK_ERROR_MARKERS = (
    "allclientsfailedexception",
    "all clients failed",
    "read timed out",
    "sign in to confirm",
    "confirm you're not a bot",
    "requires login",
    "video requires login",
    "video player configuration error",
    "configuration error",
)


def _playback_error_text(error: object) -> str:
    if error is None:
        return ""
    if isinstance(error, dict):
        try:
            return json.dumps(error, ensure_ascii=False)
        except TypeError:
            return str(error)
    return str(error)


def _is_retryable_playback_error(error: object) -> bool:
    text = _playback_error_text(error).lower()
    return any(marker in text for marker in _RETRYABLE_PLAYBACK_ERROR_MARKERS)


def _is_failed_track_end_reason(reason: object) -> bool:
    return str(reason).lower() in {"loadfailed", "load_failed", "error", "exception"}


def _track_retry_key(track: object) -> str:
    uri = getattr(track, "uri", None)
    if uri:
        return uri
    ident = getattr(track, "identifier", None)
    if ident:
        return ident
    # Fallback must be collision-resistant: title|author alone collides for covers/remixes
    title = getattr(track, "title", "") or ""
    author = getattr(track, "author", "") or ""
    length = getattr(track, "length", 0) or 0
    raw = f"{title}|{author}|{length}"
    return hashlib.md5(raw.encode()).hexdigest()[:12]


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._history: dict[int, deque[wavelink.Playable]] = {}
        self._np_views: dict[int, NowPlayingView] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._track_locks: dict[int, asyncio.Lock] = self._locks
        self._guild_locks: dict[int, asyncio.Lock] = self._locks
        self._autoplay: dict[int, bool] = {}
        self._loop_mode: dict[int, str] = {}
        self._nightcore: dict[int, bool] = {}
        self._247: dict[int, bool] = {}
        self._http_session: aiohttp.ClientSession | None = None
        self._live_tasks: dict[int, asyncio.Task] = {}
        self._live_msgs: dict[int, discord.Message] = {}
        self._lyrics_tasks: dict[int, asyncio.Task] = {}
        # Guilds where the ⏮ (prev) button was just pressed. Set before the
        # replace-style player.play() in prev_btn, cleared in on_track_end so
        # the queue auto-advance for the *replaced* track is suppressed.
        self._prev_pressed: set[int] = set()
        self._session_stats: dict[int, dict] = {}
        self._disconnecting: set[int] = set()
        self._playback_retries: dict[int, dict[str, int]] = {}
        self._pending_playback_retries: dict[int, str] = {}
        self.autopause_guilds: set[int] = set()
        self._original_bitrates: dict[int, tuple[int, int]] = {}
        self._last_bitrate_edit: dict[int, float] = {}
        self._bitrate_restore_tasks: dict[int, asyncio.Task] = {}
        self._stuck_tracks: set[tuple[int, str]] = set()
        self._skipped_guilds: set[int] = set()

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    def _get_guild_lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def _retire_np_view(self, view: NowPlayingView | None) -> None:
        """Stop a NowPlayingView and delete its message (or deactivate on delete failure)."""
        if view is None:
            return
        try:
            view.stop()
        except Exception:
            pass
        msg = getattr(view, "message", None)
        if msg is not None:
            try:
                await msg.delete()
                return
            except discord.HTTPException:
                pass
        try:
            await view.deactivate()
        except Exception:
            pass

    async def _require_player(self, ctx: commands.Context, *, require_queue: bool = False) -> wavelink.Player | None:
        player = ctx.voice_client
        if not player or not hasattr(player, "queue"):
            await ctx.send(embed=_err_embed("nothing is playing or connected.", ctx))
            return None
        if require_queue and player.queue.is_empty:
            await ctx.send(embed=_err_embed("queue is empty.", ctx))
            return None
        return cast(wavelink.Player, player)

    async def _validate_stream_url(self, url: str) -> tuple[bool, str]:
        """Validate a stream/track URL with SSRF protection including redirect hops without downloading body."""
        clean = (url or "").strip()
        if not clean or any(c.isspace() for c in clean):
            return False, ""
        parsed = urllib.parse.urlparse(clean)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return False, ""
        if not await is_safe_url(clean):
            return False, ""

        cur = clean
        try:
            session = await self._get_session()
            timeout = aiohttp.ClientTimeout(total=5)
            for _ in range(5):
                async with session.head(cur, allow_redirects=False, timeout=timeout) as resp:
                    status = resp.status
                    loc = resp.headers.get("Location")
                if status == 405:
                    async with session.get(cur, allow_redirects=False, timeout=timeout) as resp:
                        status = resp.status
                        loc = resp.headers.get("Location")
                if status in (301, 302, 303, 307, 308) and loc:
                    nxt = urllib.parse.urljoin(cur, loc.strip())
                    if not await is_safe_url(nxt):
                        return False, ""
                    cur = nxt
                    continue
                break
        except Exception as e:
            log.debug("stream url redirect preflight skipped (%s): %s", clean, e)
        return True, cur

    async def cog_check(self, ctx: commands.Context) -> bool:
        """Music is discontinued — only owner/creator/server-owner can still test it."""
        if ctx.guild is None:
            await ctx.send("-# servers only.")
            return False
        if MUSIC_LOCKED and not is_owner_or_creator(ctx):
            await ctx.send(
                "-# music is discontinued, sorry."
            )
            return False
        return True

    async def cog_load(self) -> None:
        """Initialize HTTP session and load autopause settings when cog loads"""
        self._http_session = aiohttp.ClientSession()
        try:
            raw = await asyncio.to_thread(load_json, AUTOPAUSE_FILE) or []
            self.autopause_guilds = set(raw)
        except Exception:
            self.autopause_guilds = set()

    async def cog_unload(self) -> None:
        await _spotify.close()
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
        # Cancel pending background bitrate restore tasks before synchronous unload restore
        restore_bg = list(self._bitrate_restore_tasks.values())
        for task in restore_bg:
            if not task.done():
                task.cancel()
        if restore_bg:
            try:
                await asyncio.gather(*restore_bg, return_exceptions=True)
            except Exception:
                pass
        self._bitrate_restore_tasks.clear()
        # Restore any modified voice channel bitrates before unloading
        restore_coros = []
        for guild_id, (channel_id, orig_bitrate) in list(self._original_bitrates.items()):
            restore_coros.append(self._do_restore_vc_bitrate(guild_id, channel_id, orig_bitrate))
        self._original_bitrates.clear()
        if restore_coros:
            try:
                await asyncio.gather(*restore_coros, return_exceptions=True)
            except Exception:
                pass
        # cancel live lyrics loops and lyrics fetches, await them to avoid pending warnings
        for task in list(self._live_tasks.values()):
            task.cancel()
        for task in list(getattr(self, '_lyrics_tasks', {}).values()):
            task.cancel()
        # await with gather to silence Task was destroyed but it is pending!
        all_tasks = list(self._live_tasks.values()) + list(getattr(self, '_lyrics_tasks', {}).values())
        if all_tasks:
            try:
                await asyncio.gather(*all_tasks, return_exceptions=True)
            except Exception:
                pass
        self._live_tasks.clear()
        getattr(self, '_lyrics_tasks', {}).clear()
        self._live_msgs.clear()
        self._np_views.clear()

    def _clean_query(self, text: str) -> str:
        # only strip parens that look like feat/official/remix/live etc, not arbitrary
        text = re.sub(r'\s*\((?:feat\.?|ft\.?|featuring|official|remix|live|cover|version|edit)[^)]*\)', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s*\[[^\]]*\]', '', text)
        text = re.sub(r'\s*(ft\.?|feat\.?|featuring)\s+[^,]+', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    def _get_history(self, guild_id: int) -> deque[wavelink.Playable]:
        if guild_id not in self._history:
            self._history[guild_id] = deque(maxlen=50)
        return self._history[guild_id]

    async def _fetch_lyrics(self, artist: str, title: str) -> tuple[str, list[tuple[int, str]] | None] | None:
        """Returns (plain_text, synced_lines) or None. synced_lines is list of (ms, text) or None."""
        clean_artist = self._clean_query(artist)
        clean_title = self._clean_query(title)
        clean_artist = re.sub(r'\s*-\s*Topic$', '', clean_artist, flags=re.IGNORECASE).strip()

        # YouTube titles often embed the real artist: "Artist - Song" or
        # "Song - Artist" or "Song | Artist" or "Song by Artist".
        # track.author from YT is often just the uploader (channel name),
        # which is useless for lyrics search. If the title contains a
        # separator, split it and use the parts as artist/title directly.
        sep_match = re.match(r'^(.+?)\s*[-:|–—]+\s+(.+)$', clean_title)
        if sep_match:
            # "Artist - Title" pattern — left side is likely the artist
            clean_artist = self._clean_query(sep_match.group(1))
            clean_title = self._clean_query(sep_match.group(2))
        elif clean_artist:
            # Handle trailing "Title by Artist"
            by_match = re.match(r'^(.+?)\s+by\s+' + re.escape(clean_artist) + r'\s*$', clean_title, re.IGNORECASE)
            if by_match:
                clean_title = by_match.group(1).strip()

        # 1. syncedlyrics (Musixmatch + NetEase + Genius) — try synced first
        try:
            raw = await self._syncedlyrics_search(clean_artist, clean_title)
            if raw:
                synced = _parse_lrc(raw)
                if synced:
                    plain = "\n".join(t for _, t in synced if t)
                    return (plain, synced)
                return (raw, None)
        except Exception as e:
            log.warning("syncedlyrics failed: %s", e)

        # 2. LRCLIB with artist
        try:
            result = await self._lrclib_lyrics(clean_artist, clean_title)
            if result:
                return result
        except Exception as e:
            log.warning("LRCLIB lyrics failed: %s", e)

        # 2b. LRCLIB title-only fallback
        try:
            result = await self._lrclib_lyrics("", clean_title)
            if result:
                return result
        except Exception as e:
            log.warning("LRCLIB title-only failed: %s", e)

        # 3. OVH (plain only)
        try:
            lyrics = await self._ovh_lyrics(clean_artist, clean_title)
            if lyrics:
                return (lyrics, None)
        except Exception as e:
            log.warning("lyrics.ovh failed: %s", e)

        return None

    async def _syncedlyrics_search(self, artist: str, title: str) -> str | None:
        query = f"{title} {artist}"
        def sync_search():
            try:
                return syncedlyrics.search(query)
            except Exception:
                return None
        return await asyncio.get_running_loop().run_in_executor(None, sync_search)

    async def _lrclib_lyrics(self, artist: str, title: str) -> tuple[str, list[tuple[int, str]] | None] | None:
        url = f"https://lrclib.net/api/get?artist_name={urllib.parse.quote(artist)}&track_name={urllib.parse.quote(title)}"
        session = await self._get_session()
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                synced_raw = data.get("syncedLyrics")
                plain_raw = data.get("plainLyrics")
                if synced_raw:
                    synced = _parse_lrc(synced_raw)
                    if synced:
                        plain = plain_raw or "\n".join(t for _, t in synced if t)
                        return (plain, synced)
                if plain_raw:
                    return (plain_raw, None)
                return None
        except Exception:
            return None

    async def _ovh_lyrics(self, artist: str, title: str) -> str | None:
        url = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(artist)}/{urllib.parse.quote(title)}"
        session = await self._get_session()
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                raw = data.get("lyrics", "")
                if not raw:
                    return None
                raw = raw.replace("\\n", "\n").replace("\\r", "")
                return raw
        except Exception:
            return None

    async def _schedule_lyrics_fetch(
        self,
        player: wavelink.Player,
        track: wavelink.Playable,
        view: NowPlayingView,
    ) -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            return
        if player.current != track:
            return
        guild_id = player.guild.id
        if self._np_views.get(guild_id) is not view:
            return
        artist = track.author
        title = track.title
        result = await self._fetch_lyrics(artist, title)
        if not result:
            return
        if self._np_views.get(guild_id) is not view or not view.message:
            return
        plain, synced = result
        view._lyrics_data = (artist, title, plain)
        view._synced_lines = synced
        view.lyrics_btn.disabled = False
        if hasattr(view, "rebuild"):
            view.rebuild()
        try:
            await view.message.edit(view=view)
        except discord.HTTPException:
            pass

    def _cancel_live_lyrics(self, guild_id: int) -> None:
        task = self._live_tasks.pop(guild_id, None)
        if task and not task.done():
            task.cancel()

    def _cleanup_guild_state(self, guild_id: int) -> None:
        self._cancel_live_lyrics(guild_id)
        lt = getattr(self, "_lyrics_tasks", {}).pop(guild_id, None)
        if lt and not lt.done():
            lt.cancel()
        live_t = getattr(self, "_live_tasks", {}).pop(guild_id, None)
        if live_t and not live_t.done():
            live_t.cancel()
        np_view = self._np_views.pop(guild_id, None)
        if np_view:
            asyncio.create_task(self._retire_np_view(np_view))
        self._history.pop(guild_id, None)
        self._locks.pop(guild_id, None)
        self._prev_pressed.discard(guild_id)
        self._skipped_guilds.discard(guild_id)
        self._stuck_tracks = {k for k in self._stuck_tracks if k[0] != guild_id}
        self._session_stats.pop(guild_id, None)
        self._playback_retries.pop(guild_id, None)
        self._pending_playback_retries.pop(guild_id, None)
        self._live_msgs.pop(guild_id, None)
        if hasattr(self, "_autoplay"):
            self._autoplay.pop(guild_id, None)
        if hasattr(self, "_loop_mode"):
            self._loop_mode.pop(guild_id, None)
        if hasattr(self, "_nightcore"):
            self._nightcore.pop(guild_id, None)
        self._restore_vc_bitrate(guild_id)

    def _render_live_window(self, lines: list[tuple[int, str]], idx: int, double: bool) -> str:
        """Render 3 before + current (+ next if double) + 3 after. Current lines get # heading."""
        total = len(lines)
        # Determine which indices are "active" (bolded with #)
        active = {idx}
        if double and idx + 1 < total:
            active.add(idx + 1)
        # Window: 3 before first active, 3 after last active
        first_active = min(active)
        last_active = max(active)
        start = max(0, first_active - 3)
        end = min(total, last_active + 4)
        out = []
        for i in range(start, end):
            txt = lines[i][1] if lines[i][1] else "♪ ..."
            if i in active:
                out.append(f"# {txt}")
            else:
                out.append(txt)
        return "\n".join(out)

    async def _start_live_lyrics(self, channel: discord.TextChannel, player: wavelink.Player, synced: list[tuple[int, str]], track: wavelink.Playable) -> None:
        guild_id = player.guild.id
        # ensure live msg delete only if it belongs to current track or no track race
        # cancel previous loop first
        self._cancel_live_lyrics(guild_id)
        # Delete old live msg if exists and player still on same track
        old_msg = self._live_msgs.pop(guild_id, None)
        if old_msg:
            # only delete if player.current is still the track we are about to start, or if no current
            # prevents deleting lyrics msg for track B when seek on track A races
            try:
                if player.current is None or player.current == track:
                    await old_msg.delete()
                else:
                    # put back if not our track
                    self._live_msgs[guild_id] = old_msg
                    # and don't start new lyrics? but we already cancelled, so proceed
                    # Actually need to pop again? Keep new msg logic below, so re-pop
                    old_msg = self._live_msgs.pop(guild_id, None)
                    if old_msg:
                        try:
                            await old_msg.delete()
                        except discord.HTTPException:
                            pass
            except discord.HTTPException:
                pass
        # Send initial message
        msg = await channel.send("♪ ...")
        self._live_msgs[guild_id] = msg
        task = asyncio.create_task(self._live_lyrics_loop(player, track, synced, msg, guild_id))
        self._live_tasks[guild_id] = task

    async def _live_lyrics_loop(self, player: wavelink.Player, track: wavelink.Playable, synced: list[tuple[int, str]], msg: discord.Message, guild_id: int) -> None:
        last_state = None
        try:
            _active_speed = 1.0
            try:
                _ts_init = player.filters.timescale.payload or {}
                _active_speed = (_ts_init.get('speed') or 1.0) * (_ts_init.get('rate') or 1.0)
            except Exception:
                pass
            _anchor_pos = int(player.position) if player.position is not None else 0
            _pause_started = None
            _last_raw = _anchor_pos
            while True:
                await asyncio.sleep(1.25)
                if not player.connected or player.current != track:
                    break
                if player.paused:
                    if _pause_started is None:
                        _pause_started = time.monotonic()
                    continue
                else:
                    if _pause_started is not None:
                        # adjust anchor for paused duration gap
                        paused_dur = time.monotonic() - _pause_started
                        _anchor_pos += int(paused_dur * 1000 * _active_speed)
                        _pause_started = None
                raw_pos = int(player.position) if player.position is not None else _last_raw
                # handle seek forward/backward with monotonic rebasing, cap drift
                if raw_pos < _last_raw - 500 or raw_pos > _last_raw + 5000:
                    # likely seek, rebase
                    _anchor_pos = raw_pos
                    _active_speed = 1.0
                    try:
                        _ts = player.filters.timescale.payload or {}
                        _active_speed = (_ts.get('speed') or 1.0) * (_ts.get('rate') or 1.0)
                    except Exception:
                        pass
                _last_raw = raw_pos

                # Read current speed from filters with bounds
                _speed = 1.0
                try:
                    _ts = player.filters.timescale.payload or {}
                    _speed = (_ts.get('speed') or 1.0) * (_ts.get('rate') or 1.0)
                    _speed = max(0.5, min(2.0, _speed))
                except Exception:
                    pass
                if _speed != _active_speed:
                    _active_speed = _speed
                    _anchor_pos = raw_pos

                # Apply correction
                if _active_speed != 1.0:
                    elapsed = raw_pos - _anchor_pos
                    pos = int(_anchor_pos + elapsed * _active_speed)
                else:
                    pos = raw_pos
                # Find current line index
                idx = -1
                for i, (ms, _) in enumerate(synced):
                    if ms <= pos:
                        idx = i
                    else:
                        break
                if idx < 0:
                    # Before first lyric
                    content = "♪ ..."
                    state = -1
                elif idx >= len(synced) - 1:
                    # Last line or past it
                    content = self._render_live_window(synced, idx, False) + "\n♪ ..."
                    state = idx
                else:
                    # Double-bold next line if current line is short (< 1.5s)
                    # to avoid an extra edit when it ends quickly.
                    duration = synced[idx + 1][0] - synced[idx][0]
                    double = duration < 1500
                    content = self._render_live_window(synced, idx, double)
                    state = idx
                if state == last_state:
                    continue
                last_state = state
                try:
                    await msg.edit(content=content)
                except discord.NotFound:
                    break
                except discord.HTTPException:
                    break
            # Song ended naturally — show final state
            if player.current != track and last_state and last_state >= 0:
                try:
                    final = self._render_live_window(synced, len(synced) - 1, False) + "\n♪ ..."
                    await msg.edit(content=final)
                except discord.HTTPException:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            # only pop if this is still the registered task — a restarted
            # lyrics loop may have replaced us under the same key
            if self._live_tasks.get(guild_id) is asyncio.current_task():
                self._live_tasks.pop(guild_id, None)

    async def _check_vc(self, ctx: commands.Context) -> bool:
        if not ctx.guild:
            return False
        bot_vc = ctx.guild.voice_client
        user_vc = ctx.author.voice.channel if ctx.author.voice else None
        if bot_vc:
            if not user_vc or bot_vc.channel != user_vc:
                await ctx.send(embed=_err_embed(f"you need to be in {bot_vc.channel.mention} to use this.", ctx))
                return False
        else:
            if not user_vc:
                await ctx.send(embed=_err_embed("join a voice channel first.", ctx))
                return False
            # use guild.me via get_member for newer discord.py
            me = ctx.guild.me or ctx.guild.get_member(self.bot.user.id) or ctx.me
            perms = user_vc.permissions_for(me)
            if not perms.view_channel:
                await ctx.send(embed=_err_embed("i can't see that voice channel.", ctx))
                return False
            if not perms.connect:
                await ctx.send(embed=_err_embed("i need `connect` permission in that voice channel.", ctx))
                return False
            if not perms.speak:
                await ctx.send(embed=_err_embed("i need `speak` permission in that voice channel.", ctx))
                return False
            if user_vc.user_limit and len(user_vc.members) >= user_vc.user_limit:
                if not (me.guild_permissions.administrator or me.guild_permissions.move_members):
                    await ctx.send(embed=_err_embed("voice channel is full.", ctx))
                    return False
        return True

    async def _check_playing(self, ctx: commands.Context) -> bool:
        if not ctx.guild:
            return False
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player or not player.playing:
            await ctx.send(embed=_err_embed("nothing is playing rn.", ctx))
            return False
        return True

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession()
        return self._http_session

    async def _update_vc_status(self, channel_id: int, status: str) -> None:
        # use v10 and handle 429 with backoff; avoid logging token
        url = f"https://discord.com/api/v10/channels/{channel_id}/voice-status"
        token = getattr(self.bot.http, 'token', None)
        if not token:
            return
        headers = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}
        try:
            session = await self._get_session()
            async with session.put(url, json={"status": status}, headers=headers, timeout=aiohttp.ClientTimeout(total=5)) as r:
                if r.status == 429:
                    try:
                        retry_after = float(r.headers.get('Retry-After', '1'))
                    except Exception:
                        retry_after = 1.0
                    await asyncio.sleep(min(retry_after, 5))
                    return
                if r.status not in (200, 204):
                    log.warning("vc status update failed: %s", r.status)
        except asyncio.TimeoutError:
            log.warning("vc status timeout")
        except Exception as e:
            log.warning("vc status error: %s", e)

    async def _maximize_vc_bitrate(self, channel: discord.VoiceChannel | None) -> None:
        """Maximize voice channel bitrate up to the guild's limit for highest audio fidelity."""
        if channel is None or not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return
        guild = channel.guild
        if guild is None:
            return

        # Cancel any pending restore task for this channel if present
        if channel.id in self._bitrate_restore_tasks:
            t = self._bitrate_restore_tasks.pop(channel.id)
            if not t.done():
                t.cancel()

        me = guild.me or guild.get_member(self.bot.user.id)
        if not me or not channel.permissions_for(me).manage_channels:
            return

        raw_limit = getattr(guild, "bitrate_limit", None)
        max_bitrate = int(raw_limit) if isinstance(raw_limit, (int, float)) and not isinstance(raw_limit, bool) else 96000
        if isinstance(channel, discord.StageChannel):
            max_bitrate = min(max_bitrate, 64000)
        current_bitrate = getattr(channel, "bitrate", 64000) or 64000

        if current_bitrate >= max_bitrate:
            return

        # Debounce: don't edit the same channel more than once every 15s
        now = time.monotonic()
        last_edit = self._last_bitrate_edit.get(channel.id, 0.0)
        if now - last_edit < 15.0:
            return

        had_original = guild.id in self._original_bitrates
        try:
            await channel.edit(bitrate=max_bitrate, reason="Neixo: maximizing audio quality for music playback")
            # Record original bitrate only after edit actually succeeds
            if not had_original:
                self._original_bitrates[guild.id] = (channel.id, current_bitrate)
            self._last_bitrate_edit[channel.id] = time.monotonic()
            log.info("Maximized VC bitrate for channel %s (%s) from %d to %d bps", channel.id, guild.id, current_bitrate, max_bitrate)
        except (discord.HTTPException, discord.Forbidden) as e:
            log.warning("Failed to maximize VC bitrate for channel %s (%s): %s", channel.id, guild.id, e)

    def _restore_vc_bitrate(self, guild_id: int) -> None:
        """Trigger asynchronous background task to restore VC bitrate to original value with retries."""
        info = self._original_bitrates.pop(guild_id, None)
        if not info:
            return
        channel_id, orig_bitrate = info

        # Cancel existing task for this channel if any
        if channel_id in self._bitrate_restore_tasks:
            t = self._bitrate_restore_tasks.pop(channel_id)
            if not t.done():
                t.cancel()

        task = asyncio.create_task(self._do_restore_vc_bitrate(guild_id, channel_id, orig_bitrate))
        self._bitrate_restore_tasks[channel_id] = task

        def _cleanup(t):
            if self._bitrate_restore_tasks.get(channel_id) is t:
                self._bitrate_restore_tasks.pop(channel_id, None)

        task.add_done_callback(_cleanup)

    async def _do_restore_vc_bitrate(self, guild_id: int, channel_id: int, orig_bitrate: int) -> None:
        """Background retry loop (up to 3 attempts with exponential backoff) to restore VC bitrate."""
        delays = [0.0, 5.0, 15.0]
        for attempt, delay in enumerate(delays, 1):
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                guild = self.bot.get_guild(guild_id)
                if not guild:
                    return
                channel = guild.get_channel(channel_id)
                if not channel:
                    try:
                        channel = await self.bot.fetch_channel(channel_id)
                    except Exception:
                        channel = None
                if not channel or not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                    return
                me = guild.me or guild.get_member(self.bot.user.id)
                if not me or not channel.permissions_for(me).manage_channels:
                    return
                raw_limit = getattr(guild, "bitrate_limit", None)
                if isinstance(raw_limit, (int, float)) and not isinstance(raw_limit, bool):
                    max_allowed = int(raw_limit)
                else:
                    max_allowed = max(96000, orig_bitrate)
                if isinstance(channel, discord.StageChannel):
                    max_allowed = min(max_allowed, 64000)
                target_bitrate = max(8000, min(orig_bitrate, max_allowed))
                if channel.bitrate == target_bitrate:
                    return

                # Check debounce
                now = time.monotonic()
                last_edit = self._last_bitrate_edit.get(channel_id, 0.0)
                if now - last_edit < 15.0 and attempt < len(delays):
                    await asyncio.sleep(15.0 - (now - last_edit))

                await channel.edit(bitrate=target_bitrate, reason="Neixo: restoring original VC bitrate after playback")
                self._last_bitrate_edit[channel_id] = time.monotonic()
                log.info("Restored VC bitrate for channel %s (%s) to %d bps", channel_id, guild_id, target_bitrate)
                return
            except asyncio.CancelledError:
                return
            except (discord.HTTPException, discord.Forbidden) as e:
                log.warning("VC bitrate restore attempt %d/%d for channel %s (%s) failed: %s", attempt, len(delays), channel_id, guild_id, e)
                if attempt == len(delays):
                    log.error("CRITICAL: Failed to restore VC bitrate for channel %s (%s) to %d bps after %d attempts. Last error: %s", channel_id, guild_id, orig_bitrate, len(delays), e)

    async def _fetch_similar(self, vid_id: str, cap: int = 7) -> list:
        if not vid_id:
            return []
        url = f"https://www.youtube.com/watch?v={vid_id}&list=RD{vid_id}"
        headers = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}
        session = await self._get_session()
        try:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    return []
                text = await resp.text()
        except Exception:
            return []
        match = re.search(r"ytInitialData\s*=\s*(\{.*?\});", text, re.DOTALL)
        if not match:
            return []
        try:
            data = json.loads(match.group(1))
            items = (
                data.get("contents", {})
                .get("twoColumnWatchNextResults", {})
                .get("playlist", {})
                .get("playlist", {})
                .get("contents", [])
            )
        except Exception:
            return []
        tracks = []
        for item in items:
            if len(tracks) >= cap:
                break
            v = item.get("playlistPanelVideoRenderer")
            if not v:
                continue
            vid = v.get("videoId")
            if not vid or vid == vid_id:
                continue
            try:
                title = v.get("title", {}).get("runs", [{}])[0].get("text")
            except Exception:
                title = None
            if not title:
                title = v.get("title", {}).get("simpleText", "Unknown")
            tracks.append({"title": title, "identifier": vid, "url": f"https://www.youtube.com/watch?v={vid}"})
        return tracks

    async def _resolve_spotify(self, query: str) -> list[str]:
        if m := SPOTIFY_TRACK_RE.search(query):
            return await _spotify.get_track(m.group(1))
        if m := SPOTIFY_ALBUM_RE.search(query):
            return await _spotify.get_album_tracks(m.group(1))
        if m := SPOTIFY_PLAYLIST_RE.search(query):
            tracks = await _scrape_spotify_playlist(query)
            return tracks[:SPOTIFY_PLAYLIST_CAP]
        return []

    async def _yt_search_with_retry(self, query: str, source: str | None = "ytsearch"):
        """wavelink search with retries on transient errors. Returns list/Playlist or [] on failure."""
        clean_q = (query or "").strip()
        is_url = clean_q.startswith(("http://", "https://"))
        has_prefix = ":" in clean_q and clean_q.split(":", 1)[0].lower() in {
            "ytsearch", "ytmsearch", "scsearch", "spsearch", "amsearch", "dzsearch", "ftsearch"
        }
        effective_source = None if (is_url or has_prefix) else source
        last_err: Exception | None = None
        for attempt in range(SEARCH_RETRIES + 1):
            try:
                results = await wavelink.Playable.search(clean_q, source=effective_source)
                if results:
                    return results
                # empty result — no point retrying with same query
                return results
            except Exception as e:
                last_err = e
                log.warning("search attempt %d for %r failed: %s", attempt + 1, clean_q, e)
                if attempt < SEARCH_RETRIES:
                    await asyncio.sleep(SEARCH_RETRY_DELAY * (attempt + 1))
        if last_err:
            log.warning("all search attempts failed for %r: %s", clean_q, last_err)
        return []

    async def _search_with_fallback(self, query: str):
        # NodeLink handles YouTube OAuth + SABR cleanly; prefer YouTube Music
        # studio audio first, then YouTube, then SoundCloud fallback.
        clean_q = (query or "").strip()
        is_url = clean_q.startswith(("http://", "https://"))
        has_prefix = ":" in clean_q and clean_q.split(":", 1)[0].lower() in {
            "ytsearch", "ytmsearch", "scsearch", "spsearch", "amsearch", "dzsearch", "ftsearch"
        }
        if is_url or has_prefix:
            return await self._yt_search_with_retry(clean_q, source=None)

        for src in ("ytmsearch", "ytsearch", "scsearch"):
            results = await self._yt_search_with_retry(clean_q, source=src)
            if results:
                return results
        return []

    _VIDEO_KEYWORDS_RE = re.compile(
        r"\b(official\s*(music\s*)?video|music\s*video|official\s*mv|"
        r"official\s*visualizer|"
        r"\bmv\b|\bm/v\b|\(video\)|\[video\])",
        re.IGNORECASE,
    )
    _SLOWED_RE = re.compile(r"\b(slowed|sped\s*up|reverb)\b", re.IGNORECASE)

    def _prefer_audio_track(self, tracks: list, query: str = "") -> wavelink.Playable:
        """From a list of search results, prefer tracks without 'Official Music Video' etc.
        If a query is given, also prefer tracks whose title contains the query words."""
        # First pass: filter out music videos
        non_video = [t for t in tracks if not self._VIDEO_KEYWORDS_RE.search(t.title)]
        candidates = non_video or tracks

        # Second pass: if query given, prefer results that don't have
        # "slowed", "sped up", "reverb" etc. unless the user asked for it
        if query:
            q_lower = query.lower()
            if "slowed" not in q_lower and "sped" not in q_lower and "reverb" not in q_lower:
                clean = [t for t in candidates if not self._SLOWED_RE.search(t.title)]
                if clean:
                    candidates = clean

        return candidates[0]

    async def _send_now_playing(
        self,
        channel: discord.TextChannel,
        player: wavelink.Player,
        track: wavelink.Playable,
    ) -> None:
        guild_id = player.guild.id
        lock = self._get_lock(guild_id)

        async with lock:
            if player.current is not None and player.current != track:
                return
            old_view = self._np_views.pop(guild_id, None)
            if old_view:
                await self._retire_np_view(old_view)

            view = NowPlayingView(self, player)
            safe_title = cogs.music_views._safe_link_label(getattr(track, "title", "track"))
            safe_author = cogs.music_views._safe_link_label(getattr(track, "author", "artist"), max_len=50)
            view.track_text = f"**{safe_title}** by {safe_author}\n-# loading card..."
            view.has_card = False
            view.rebuild()
            self._np_views[guild_id] = view

            try:
                msg = await channel.send(view=view)
                view.message = msg
            except discord.HTTPException as e:
                log.warning("failed to send now playing placeholder: %s", e)
                return

        try:
            duration = _fmt_time(track.length)
            card_file = await _gen_music_card(
                track.title,
                track.author,
                track.artwork,
                duration,
                session=self._http_session
            )
            safe_title = cogs.music_views._safe_link_label(getattr(track, "title", "track"))
            safe_author = cogs.music_views._safe_link_label(getattr(track, "author", "artist"), max_len=50)
            if getattr(track, "uri", None):
                view.track_text = f"-# **[{safe_title}]({track.uri})** by {safe_author}"
            else:
                view.track_text = f"-# **{safe_title}** by {safe_author}"
            view.has_card = True
            view.rebuild()
            if self._np_views.get(guild_id) is view and view.message:
                await view.message.edit(attachments=[card_file], view=view)
        except Exception as e:
            log.warning("_send_now_playing card gen failed: %s", e)


    async def _connect_player(self, ctx: commands.Context) -> wavelink.Player | None:
        """Get or create the wavelink player for this guild. Returns None (with error sent) on failure."""
        existing_vc = ctx.guild.voice_client if ctx.guild else None
        if existing_vc is not None and not isinstance(existing_vc, wavelink.Player):
            try:
                await existing_vc.disconnect(force=True)
            except Exception:
                pass

        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        created = False
        if not player:
            try:
                channel = ctx.author.voice.channel
                player = await channel.connect(cls=wavelink.Player, self_deaf=True)
                created = True
            except Exception as e:
                log.warning("failed to connect player in guild %s: %s", getattr(ctx.guild, "id", None), e)
                if ctx.guild:
                    self._restore_vc_bitrate(ctx.guild.id)
                await ctx.send(embed=_err_embed("couldn't connect to your voice channel.", ctx))
                return None

        try:
            player.autoplay = wavelink.AutoPlayMode.disabled
            if not hasattr(player, "home"):
                player.home = ctx.channel

            # Set default volume to 80 on player creation
            if created or not hasattr(player, "_volume_init"):
                try:
                    await player.set_volume(80)
                    player._volume_init = True
                except Exception as e:
                    log.debug("initial set_volume failed: %s", e)

            # Maximize VC bitrate after connection succeeds
            if getattr(player, "channel", None):
                asyncio.create_task(self._maximize_vc_bitrate(player.channel))
        except Exception:
            if ctx.guild:
                self._restore_vc_bitrate(ctx.guild.id)
            raise

        return player

    _ensure_voice = _connect_player

    async def _play_sc_core(self, ctx: commands.Context, query: str) -> None:
        """SoundCloud-first playback. Used by `.playsc` and as a YouTube fallback."""
        if not await self._check_vc(ctx):
            return

        player = await self._connect_player(ctx)
        if player is None:
            return

        tracks = await self._yt_search_with_retry(query, source="scsearch")
        if not tracks:
            return await ctx.send(
                embed=_err_embed(
                    "couldn't find anything on SoundCloud. try `.play <query>` for YouTube or a Spotify link.",
                    ctx,
                )
            )
        await self._queue_tracks(ctx, player, tracks, source_label="SoundCloud")

    async def _play_bandcamp_core(
        self,
        ctx: commands.Context,
        query: str,
        player: wavelink.Player | None = None,
    ) -> None:
        """Bandcamp playback for direct URLs and best-effort text search."""
        if player is None:
            if not await self._check_vc(ctx):
                return
            player = await self._connect_player(ctx)
            if player is None:
                return

        tracks = await self._resolve_bandcamp(query)
        if not tracks:
            return await ctx.send(
                embed=_err_embed(
                    "couldn't find anything on Bandcamp. try a Bandcamp link or `.playbc <query>`.",
                    ctx,
                )
            )

        await self._queue_tracks(ctx, player, tracks, source_label="Bandcamp")

    async def _resolve_bandcamp(self, query: str):
        target = query.strip() if _is_bandcamp_url(query) else await _search_bandcamp(query)
        if not target:
            return None
        return await self._yt_search_with_retry(target, source="bandcamp")

    async def _play_spotify_core(
        self,
        ctx: commands.Context,
        query: str,
        player: wavelink.Player | None = None,
    ) -> None:
        """Spotify playback for direct URLs via Lavalink's spotify source (LavaSrc mirror)."""
        if player is None:
            if not await self._check_vc(ctx):
                return
            player = await self._connect_player(ctx)
            if player is None:
                return

        tracks = await self._resolve_spotify_direct(query)
        if tracks:
            await self._queue_tracks(ctx, player, tracks, source_label="Spotify")
            return

        # Fall through to python scrape resolution if direct LavaSrc failed
        return await self._play_spotify_scrape_fallback(ctx, query, player=player)

    async def _resolve_spotify_direct(self, query: str):
        return await self._yt_search_with_retry(query.strip(), source="spotify")

    async def _play_spotify_scrape_fallback(
        self,
        ctx: commands.Context,
        query: str,
        player: wavelink.Player | None = None,
    ) -> None:
        if player is None:
            player = await self._connect_player(ctx)
            if player is None:
                return

        try:
            names = await self._resolve_spotify(query)
        except Exception as e:
            log.warning("Spotify resolve error: %s", e)
            return await ctx.send(embed=_err_embed("couldn't reach Spotify API.", ctx))

        if not names:
            return await ctx.send(embed=_err_embed("no tracks found on Spotify.", ctx))

        capped = len(names) < SPOTIFY_PLAYLIST_CAP
        status_msg = await ctx.send(
            embed=_ok_embed(f"loading {len(names)} Spotify track(s)...", ctx)
        )

        sem = asyncio.Semaphore(SPOTIFY_BATCH_SIZE)

        async def _resolve_one(name: str):
            async with sem:
                results = await self._search_with_fallback(name)
            if not results:
                return None
            if isinstance(results, list) and len(results) > 1:
                track = self._prefer_audio_track(results, name)
            else:
                track = results[0] if isinstance(results, list) else results
            if isinstance(track, wavelink.Playlist):
                track = next((x for x in track.tracks if _is_track_allowed(x)[0]), None)
            if not track:
                return None
            ok, _reason = _is_track_allowed(track)
            return track if ok else None

        added = 0
        rejected = 0
        chunk_size = 20  # batch progress updates and start playback early
        for chunk_start in range(0, len(names), chunk_size):
            # Ensure we have a live player before queueing this chunk
            player = await self._ensure_player_connected(player, ctx)
            if player is None:
                break
            chunk = names[chunk_start : chunk_start + chunk_size]
            resolved = await asyncio.gather(
                *[_resolve_one(n) for n in chunk], return_exceptions=False
            )
            for t in resolved:
                if t is None:
                    rejected += 1
                    continue
                await player.queue.put_wait(t)
                added += 1

            # Start playback as soon as we have something
            if added and not player.playing and not player.queue.is_empty:
                try:
                    await player.play(player.queue.get())
                except Exception as e:
                    log.warning("Spotify initial play failed: %s", e)

            if chunk_start + chunk_size < len(names):
                try:
                    await status_msg.edit(
                        embed=_ok_embed(f"loading... {added}/{len(names)} tracks queued", ctx)
                    )
                except discord.HTTPException:
                    pass

        suffix = "" if capped else f" (capped at {SPOTIFY_PLAYLIST_CAP})"
        extra = f" {rejected} skipped (too long / live / unavailable)." if rejected else ""
        await status_msg.edit(
            embed=_ok_embed(f"queued **{added}** Spotify track(s){suffix}.{extra}", ctx)
        )
        return

    async def _play_core(self, ctx: commands.Context, query: str) -> None:
        if not await self._check_vc(ctx):
            return

        player = await self._connect_player(ctx)
        if player is None:
            return

        clean_query = query.strip()
        if clean_query.startswith(("http://", "https://")):
            if (
                not _is_bandcamp_url(clean_query)
                and not _is_spotify_url(clean_query)
                and not SOUNDCLOUD_RE.search(clean_query)
                and "youtube.com" not in clean_query.lower()
                and "youtu.be" not in clean_query.lower()
            ):
                safe, resolved_url = await self._validate_stream_url(clean_query)
                if not safe:
                    return await ctx.send(embed=_err_embed("that url is blocked for security.", ctx))
                query = resolved_url

        if _is_bandcamp_url(clean_query):
            return await self._play_bandcamp_core(ctx, query, player=player)

        if _is_spotify_url(clean_query):
            tracks = await self._resolve_spotify_direct(query)
            if tracks:
                return await self._queue_tracks(ctx, player, tracks, source_label="Spotify")

        is_spotify = (
            "spotify.com" in query
            and (
                SPOTIFY_TRACK_RE.search(query)
                or SPOTIFY_PLAYLIST_RE.search(query)
                or SPOTIFY_ALBUM_RE.search(query)
            )
        )
        if is_spotify:
            return await self._play_spotify_scrape_fallback(ctx, query, player=player)

        if SOUNDCLOUD_RE.search(query):
            tracks = await self._yt_search_with_retry(query, source="scsearch")
            if not tracks:
                return await ctx.send(
                    embed=_err_embed("couldn't find anything on SoundCloud. try `.playsc <query>`.", ctx)
                )
            await self._queue_tracks(ctx, player, tracks, source_label="SoundCloud")
            return

        # YouTube Music first via NodeLink, falling back to YouTube / SoundCloud
        tracks = await self._search_with_fallback(query)
        if not tracks:
            view = SCRetryView(self, ctx, query)
            view.prompt_text = (
                "-# couldn't find anything on soundcloud or youtube · "
                "try `.playsc <query>`, `.playbc <query>`, or retry below."
            )
            view.rebuild()
            await send_panel(ctx, view)
            return

        if isinstance(tracks, list) and len(tracks) > 1:
            tracks = [self._prefer_audio_track(tracks, query)]

        await self._queue_tracks(ctx, player, tracks)

    async def _queue_tracks(
        self,
        ctx: commands.Context,
        player: wavelink.Player,
        tracks,
        *,
        source_label: str = "",
        send=None,
    ) -> None:
        sender = send or ctx.send
        src = f" [{source_label}]" if source_label else ""
        if isinstance(tracks, wavelink.Playlist):
            added = 0
            rejected = 0
            for t in tracks.tracks:
                ok, _reason = _is_track_allowed(t)
                if not ok:
                    rejected += 1
                    continue
                await player.queue.put_wait(t)
                added += 1
            if added == 0:
                return await sender(
                    embed=_err_embed(f"every track in **{tracks.name}** was filtered out (too long / live).", ctx)
                )
            extra = f" {rejected} skipped (too long or live)." if rejected else ""
            await sender(
                embed=_ok_embed(f"added playlist **{tracks.name}** ({added} songs){src}.{extra}", ctx)
            )
        else:
            track = tracks[0]
            ok, reason = _is_track_allowed(track)
            if not ok:
                return await sender(embed=_err_embed(reason, ctx))
            # ensure requester_id set for stats even on normal .play path
            if not hasattr(track, 'requester_id') or getattr(track, 'requester_id', None) is None:
                try:
                    track.requester_id = ctx.author.id if hasattr(ctx, 'author') else None
                except Exception:
                    pass
            is_dup = False
            try:
                is_dup = any(getattr(t, "uri", None) == getattr(track, "uri", None) for t in player.queue)
            except Exception:
                pass
            dup_note = " · -# note: track already in queue" if is_dup else ""
            pos = player.queue.count + 1
            await player.queue.put_wait(track)
            ordinal = {1: "1st", 2: "2nd", 3: "3rd"}.get(pos, f"{pos}th")
            await sender(
                embed=_ok_embed(f"added **{track.title}** to {ordinal} in the queue{src}.{dup_note}", ctx)
            )

        # Serialize playback start through the per-guild lock so we don't race
        # with a concurrent _queue_tracks call or with on_wavelink_track_end.
        guild_id = player.guild.id
        async with self._get_lock(guild_id):
            if not player.playing and not player.queue.is_empty:
                # Cancel pending retry since we are starting a fresh song from the queue
                self._pending_playback_retries.pop(guild_id, None)
                player = await self._ensure_player_connected(player, ctx)
                if player is None:
                    return
                try:
                    await player.play(player.queue.get())
                except Exception as e:
                    log.warning("failed to start playback: %s", e)

    async def _retry_playback(self, player: wavelink.Player, track: wavelink.Playable, guild_id: int, delay: float) -> None:
        """Background retry for transient playback failures without holding _track_locks."""
        if delay > 0:
            await asyncio.sleep(delay)
        # re-acquire lock briefly to ensure no concurrent play started
        lock = self._get_lock(guild_id)
        async with lock:
            if self._pending_playback_retries.get(guild_id) != _track_retry_key(track):
                return
            if not player.connected or player.guild is None:
                self._pending_playback_retries.pop(guild_id, None)
                return
            # If another song started playing or queue advanced while sleeping, abort retry
            if player.playing or (player.current is not None and player.current != track):
                self._pending_playback_retries.pop(guild_id, None)
                return
            try:
                await player.play(track)
                return
            except Exception as e:
                log.warning("retry playback command failed: %s", e)
            finally:
                self._pending_playback_retries.pop(guild_id, None)

    async def _ensure_player_connected(self, player: wavelink.Player, ctx: commands.Context) -> wavelink.Player | None:
        """Check if the node is connected; reconnect the voice client if not. Returns the (possibly new) player or None on failure."""
        if getattr(player, "connected", False):
            return player
        try:
            saved_queue = list(player.queue)
            existing_vc = ctx.guild.voice_client if ctx.guild else None
            if existing_vc is not None and not isinstance(existing_vc, wavelink.Player):
                try:
                    await existing_vc.disconnect(force=True)
                except Exception:
                    pass
            elif ctx.voice_client:
                try:
                    await ctx.voice_client.disconnect(force=True)
                except Exception:
                    pass
            channel = ctx.author.voice.channel
            player = await channel.connect(cls=wavelink.Player, self_deaf=True)
            player.home = ctx.channel
            player.autoplay = wavelink.AutoPlayMode.disabled
            for t in saved_queue:
                await player.queue.put_wait(t)
            return player
        except Exception as e:
            log.warning("failed to reconnect stale player: %s", e)
            return None

    async def _apply_filter(
        self,
        ctx: commands.Context,
        filters: wavelink.Filters,
        label: str,
        vol_cap: int | None = None,
    ) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if vol_cap is not None:
            await player.set_volume(min(player.volume, vol_cap))
        await player.set_filters(filters)
        await _safe_react(ctx)
        # Seek back 5s and restart live lyrics below the command
        if player.current:
            seek_to = max(0, int(player.position) - 5000)
            await player.seek(seek_to)
            guild_id = player.guild.id
            if guild_id in self._live_tasks:
                view = self._np_views.get(guild_id)
                synced = view._synced_lines if view else None
                if synced:
                    await self._start_live_lyrics(ctx.channel, player, synced, player.current)

    # ── wavelink events ───────────────────────────────────────

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload) -> None:
        ident = getattr(payload.node, "identifier", "default")
        resumed = getattr(payload, "resumed", False)
        log.info("Wavelink Node '%s' ready (session resumed=%s)", ident, resumed)

    async def _empty_vc_disconnect(self, guild: discord.Guild, channel: discord.VoiceChannel) -> None:
        """Background task to disconnect when VC empty after 30s, with stale channel handling."""
        guild_id = guild.id
        if guild_id in self._disconnecting:
            return
        self._disconnecting.add(guild_id)
        try:
            await asyncio.sleep(30)
            # re-check guild still exists and channel not deleted
            g = self.bot.get_guild(guild_id)
            if g is None:
                return
            player = g.voice_client
            if player is None or getattr(player, "channel", None) is None:
                return
            if not getattr(player, "connected", False):
                return
            if len([m for m in player.channel.members if not m.bot]) != 0:
                return
            if getattr(self, "_247", {}).get(guild_id):
                return

            self._cleanup_guild_state(guild_id)
            home = getattr(player, "home", None)
            try:
                await player.disconnect()
            except Exception:
                pass
            if home:
                try:
                    await home.send(embed=_ok_embed("everyone left — disconnected.", guild_id))
                except discord.HTTPException:
                    pass
        finally:
            self._disconnecting.discard(guild_id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        # Autopause / auto-disconnect when VC becomes empty
        if member.id != self.bot.user.id and before.channel is not None:
            guild = member.guild
            vc = guild.voice_client
            if vc and vc.channel == before.channel:
                try:
                    humans = [m for m in before.channel.members if not m.bot]
                except AttributeError:
                    humans = []
                if not humans:
                    if guild.id in self.autopause_guilds:
                        if getattr(vc, "playing", False) and not getattr(vc, "paused", False):
                            try:
                                await vc.pause(True)
                                vc._autopaused = True
                            except Exception:
                                pass
                    else:
                        asyncio.create_task(self._empty_vc_disconnect(guild, before.channel))

        # Auto-resume when member rejoins if autopaused
        if member.id != self.bot.user.id and after.channel is not None:
            guild = member.guild
            vc = guild.voice_client
            if vc and vc.channel == after.channel and not member.bot:
                if guild.id in self.autopause_guilds and getattr(vc, "paused", False) and getattr(vc, "_autopaused", False):
                    try:
                        await vc.pause(False)
                        vc._autopaused = False
                    except Exception:
                        pass

        if member.id != self.bot.user.id:
            return
        guild_id = member.guild.id
        if before.channel is not None and after.channel is None:
            self._cleanup_guild_state(guild_id)
            self._restore_vc_bitrate(guild_id)
        elif before.channel is not None and after.channel is not None and before.channel.id != after.channel.id:
            # Bot was moved between voice channels — restore old VC bitrate and maximize new VC
            self._restore_vc_bitrate(guild_id)
            if isinstance(after.channel, (discord.VoiceChannel, discord.StageChannel)):
                asyncio.create_task(self._maximize_vc_bitrate(after.channel))

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload) -> None:
        player = payload.player
        track = payload.track
        if not player or not track:
            return

        if hasattr(player, "_skip_votes"):
            player._skip_votes.clear()
            player._skip_initiator = None

        guild_id = player.guild.id
        current_key = _track_retry_key(track)
        retries = self._playback_retries.get(guild_id)
        if retries:
            for k in list(retries.keys()):
                if k != current_key:
                    retries.pop(k, None)
            if not retries:
                self._playback_retries.pop(guild_id, None)
        self._pending_playback_retries.pop(guild_id, None)

        stats = self._session_stats.setdefault(guild_id, {"tracks": 0, "total_ms": 0, "requesters": {}})
        stats["tracks"] += 1
        stats["total_ms"] += track.length or 0
        rid = getattr(track, "requester_id", None)
        if rid:
            stats["requesters"][rid] = stats["requesters"].get(rid, 0) + 1

        if player.channel:
            await self._update_vc_status(player.channel.id, f"{track.title} | Neixo")

        home = getattr(player, "home", None)
        if home:
            await self._send_now_playing(home, player, track)
            active_view = self._np_views.get(guild_id)
            if active_view:
                # track lyrics fetch task to allow cancellation on cog_unload / track end
                old_task = self._lyrics_tasks.pop(guild_id, None)
                if old_task and not old_task.done():
                    old_task.cancel()
                task = asyncio.create_task(self._schedule_lyrics_fetch(player, track, active_view))
                self._lyrics_tasks[guild_id] = task
                # clean up done callback
                def _done_cb(t, gid=guild_id):
                    if self._lyrics_tasks.get(gid) is t:
                        self._lyrics_tasks.pop(gid, None)
                task.add_done_callback(_done_cb)

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self, payload: wavelink.TrackExceptionEventPayload
    ) -> None:
        """A track failed mid-playback (Lavalink exception). Notify and let the queue advance."""
        player = payload.player
        if not player or not player.guild:
            return
        track = payload.track
        title = getattr(track, "title", "unknown")
        error = getattr(payload, "exception", None) or getattr(payload, "error", None)
        log.warning(
            "track exception: %s — %s",
            title,
            error,
        )
        guild_id = player.guild.id
        retry_key = _track_retry_key(track)

        # De-duplicate concurrent exception events for the same track
        if self._pending_playback_retries.get(guild_id) == retry_key:
            return

        retry_count = self._playback_retries.setdefault(guild_id, {}).get(retry_key, 0)
        if track is not None and retry_count < PLAYBACK_RETRY_LIMIT and _is_retryable_playback_error(error):
            self._playback_retries[guild_id][retry_key] = retry_count + 1
            self._pending_playback_retries[guild_id] = retry_key
            log.warning(
                "retrying transient playback failure for %s (%d/%d)",
                title,
                retry_count + 1,
                PLAYBACK_RETRY_LIMIT,
            )
            home = getattr(player, "home", None)
            if home:
                try:
                    await home.send(content=f"-# retrying **{title}** ({retry_count+1}/{PLAYBACK_RETRY_LIMIT})...")
                except discord.HTTPException:
                    pass
            return

        self._pending_playback_retries.pop(guild_id, None)
        home = getattr(player, "home", None)
        if home:
            try:
                err_text = _playback_error_text(error)
                short = (err_text[:280] + "…") if len(err_text) > 280 else err_text
                # Surface the real Lavalink reason instead of generic queue-ended silence
                desc = f"**{title}** failed — `{short}` — skipping."
                if "requires login" in err_text.lower() or "sign in" in err_text.lower():
                    desc += f"\n-# try `.playsc {title}` or a SoundCloud link."
                await home.send(embed=_err_embed(desc, player.guild.id))
            except discord.HTTPException:
                pass
        # wavelink will fire track_end on its own after an exception; queue
        # advance is handled there so we don't double-skip.

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(
        self, payload: wavelink.TrackStuckEventPayload
    ) -> None:
        """A track stalled (Lavalink reports stuck). Force-skip it."""
        player = payload.player
        if not player or not player.guild:
            return
        track = payload.track
        title = getattr(track, "title", "unknown")
        ident = getattr(track, "identifier", None)
        if ident:
            self._stuck_tracks.add((player.guild.id, str(ident)))
        log.warning("track stuck: %s", title)
        home = getattr(player, "home", None)
        if home:
            try:
                await home.send(
                    embed=_err_embed(f"track **{title}** got stuck — skipping.", player.guild.id)
                )
            except discord.HTTPException:
                pass
        try:
            await player.skip(force=True)
        except Exception as e:
            log.warning("failed to skip stuck track: %s", e)

    async def _pick_autoplay_track(self, guild_id: int, seed_track: wavelink.Playable) -> wavelink.Playable | None:
        """Select a non-duplicate next track when cog-managed autoplay is enabled."""
        seen_ids = {
            getattr(t, "identifier", None) or getattr(t, "uri", None) or getattr(t, "title", "")
            for t in self._get_history(guild_id)
        }
        if getattr(seed_track, "identifier", None):
            seen_ids.add(seed_track.identifier)

        vid_id = getattr(seed_track, "identifier", None)
        if vid_id and re.match(r"^[A-Za-z0-9_-]{11}$", str(vid_id)):
            try:
                sims = await self._fetch_similar(str(vid_id), cap=6)
                for s in sims:
                    if s.get("identifier") in seen_ids:
                        continue
                    q = f"{s.get('artist', '')} {s.get('title', '')}".strip() or s.get("url", "")
                    res = await self._search_with_fallback(q)
                    cand = res[0] if isinstance(res, list) and res else (res if not isinstance(res, list) else None)
                    if cand and _is_track_allowed(cand)[0]:
                        return cand
            except Exception as e:
                log.debug("autoplay similar lookup failed: %s", e)

        author = getattr(seed_track, "author", "") or ""
        title = self._clean_query(getattr(seed_track, "title", "") or "")
        q = f"{author} mix".strip() if author else title
        if not q:
            return None
        try:
            res = await self._search_with_fallback(q)
            items = list(res.tracks) if isinstance(res, wavelink.Playlist) else (list(res) if isinstance(res, list) else ([res] if res else []))
            for cand in items:
                cid = getattr(cand, "identifier", None) or getattr(cand, "uri", None) or getattr(cand, "title", "")
                if cid in seen_ids:
                    continue
                if _is_track_allowed(cand)[0]:
                    return cand
        except Exception as e:
            log.debug("autoplay fallback search failed: %s", e)
        return None

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        player = payload.player
        if not player or not player.guild:
            return

        track = payload.track
        guild_id = player.guild.id
        track_ident = getattr(track, "identifier", None) if track else None
        stuck_key = (guild_id, str(track_ident)) if track_ident else None
        was_stuck = bool(stuck_key and stuck_key in self._stuck_tracks)
        if was_stuck and stuck_key:
            self._stuck_tracks.discard(stuck_key)
        reason_str = str(getattr(payload, "reason", "")).lower()

        # If this end was caused by the ⏮ (prev) button replacing the track,
        # don't run the normal auto-advance / history logic. prev_btn already
        # started the previous track playing and intentionally popped history.
        if guild_id in self._prev_pressed:
            self._prev_pressed.discard(guild_id)
            self._skipped_guilds.discard(guild_id)
            return

        # Replacement or cleanup events mean another track already took over or player tore down.
        if reason_str in ("replaced", "cleanup"):
            self._skipped_guilds.discard(guild_id)
            return

        was_skipped = reason_str == "stopped" or (guild_id in self._skipped_guilds)
        self._skipped_guilds.discard(guild_id)

        is_broken = reason_str in ("loadfailed", "load_failed", "error", "exception")
        failed_end = was_stuck or is_broken or _is_failed_track_end_reason(getattr(payload, "reason", ""))

        next_track: wavelink.Playable | None = None
        np_view: NowPlayingView | None = None
        autoplay_on = False
        home = None
        home_channel = None

        # handle pending retry without holding lock during sleep (unless skipped)
        if not was_skipped and track is not None and self._pending_playback_retries.get(guild_id) == _track_retry_key(track):
            retry_count = self._playback_retries.get(guild_id, {}).get(_track_retry_key(track), 0)
            delay = PLAYBACK_RETRY_BASE_DELAY * retry_count
            asyncio.create_task(self._retry_playback(player, track, guild_id, delay))
            return

        async with self._get_lock(guild_id):
            queue = player.queue

            if track is not None:
                retries = self._playback_retries.get(guild_id)
                if retries:
                    retries.pop(_track_retry_key(track), None)
                    if not retries:
                        self._playback_retries.pop(guild_id, None)

            # Clear queue.loaded on skip or failure so QueueMode.loop never replays the skipped/broken track
            if (was_skipped or failed_end or is_broken) and hasattr(queue, "loaded"):
                try:
                    queue.loaded = None
                except Exception:
                    pass

            if (
                not failed_end
                and not is_broken
                and not was_skipped
                and queue.mode == wavelink.QueueMode.loop
                and track is not None
            ):
                # repeat the same track only on natural completion
                next_track = track
            else:
                if track is not None and not failed_end and not is_broken:
                    self._get_history(guild_id).append(track)
                    if queue.mode == wavelink.QueueMode.loop_all and (not was_skipped or not queue.is_empty):
                        queue.put(track)

                if not queue.is_empty:
                    next_track = queue.get()
                else:
                    np_view = self._np_views.pop(guild_id, None)
                    autoplay_on = bool(
                        self._autoplay.get(guild_id, False)
                        or getattr(player, "autoplay", None) == wavelink.AutoPlayMode.enabled
                    )
                    home = getattr(player, "home", None)
                    home_channel = player.channel

            if next_track is not None:
                # await inside the lock so a concurrent _queue_tracks can't
                # double-start playback on this guild
                try:
                    await player.play(next_track)
                except Exception as e:
                    log.warning("failed to advance queue: %s", e)
                return

        # cancel lyrics fetch task for this guild on queue drained
        lt = self._lyrics_tasks.pop(guild_id, None)
        if lt and not lt.done():
            lt.cancel()
        # Queue is fully drained — clean up UI outside the lock.
        if np_view:
            await self._retire_np_view(np_view)

        if autoplay_on and track is not None and not failed_end and getattr(player, "connected", True):
            auto_track = await self._pick_autoplay_track(guild_id, track)
            if auto_track is not None:
                async with self._get_lock(guild_id):
                    if getattr(player, "connected", True) and not getattr(player, "playing", False) and player.queue.is_empty:
                        try:
                            await player.play(auto_track)
                            return
                        except Exception as e:
                            log.warning("autoplay play failed: %s", e)

        if home:
            try:
                if failed_end and track is not None:
                    # Last track failed and queue is empty — tell the *reason* instead of silent generic end
                    title = getattr(track, "title", "track")
                    await home.send(embed=_err_embed(
                        f"**{title}** failed to play and the queue is now empty — {getattr(payload, 'reason', 'loadFailed')}. "
                        f"try `.playsc {title}` or `.playbc` as fallback.",
                        guild_id,
                    ))
                else:
                    await home.send(embed=discord.Embed(
                        description=f"-# {Neixoemojis.get('cd')} | queue ended. add more with `.play`.",
                        color=get_embed_color(guild_id),
                    ))
            except discord.HTTPException:
                pass
        if home_channel:
            try:
                await self._update_vc_status(home_channel.id, ".play <song> | Neixo")
            except Exception:
                pass



    # ── commands ──────────────────────────────────────────────

    @commands.command(aliases=["p"])
    @help_meta(
        usage="`.play <query>`",
        desc="Plays a song or playlist. Auto-detects YouTube, Spotify, SoundCloud, and Bandcamp links.",
        section="Playback",
        examples=[
            ".play never gonna give you up",
            ".play https://youtu.be/dQw4w9WgXcQ",
            ".play https://open.spotify.com/track/...",
        ],
        params=[
            {
                "name": "query",
                "type": "str",
                "required": True,
                "desc": "Song name or URL. Supports YouTube, Spotify, SoundCloud, and Bandcamp links.",
            },
        ],
        note="Join a voice channel first. You can queue multiple songs. Spotify playlists are auto-scraped.",
    )
    async def play(self, ctx: commands.Context, *, query: str = None) -> None:
        if not query:
            return await ctx.send(embed=_err_embed("gimme something to play. `.play <query>`", ctx))
        await self._play_core(ctx, query)

    @commands.command(aliases=["sc"])
    @help_meta(
        usage="`.playsc <query>`",
        desc="Plays a song directly from SoundCloud (good fallback when YouTube is blocked).",
        section="Playback",
        examples=[".playsc lofi beats", ".playsc https://soundcloud.com/..."],
        params=[
            {"name": "query", "type": "str", "required": True, "desc": "Song name or SoundCloud URL."},
        ],
        note="Join a voice channel first. Searches SoundCloud directly, bypassing YouTube.",
    )
    async def playsc(self, ctx: commands.Context, *, query: str = None) -> None:
        if not query:
            return await ctx.send(embed=_err_embed("gimme something to play. `.playsc <query>`", ctx))
        await self._play_sc_core(ctx, query)

    @commands.command(aliases=["bc"])
    @help_meta(
        usage="`.playbc <query>`",
        desc="Plays a song directly from Bandcamp without touching YouTube.",
        section="Playback",
        examples=[".playbc undertale soundtrack", ".playbc https://artist.bandcamp.com/track/..."],
        params=[
            {
                "name": "query",
                "type": "str",
                "required": True,
                "desc": "Bandcamp search text or a Bandcamp track/album URL.",
            },
        ],
        note="Join a voice channel first. Direct links are preferred when Bandcamp search is unavailable.",
    )
    async def playbc(self, ctx: commands.Context, *, query: str = None) -> None:
        if not query:
            return await ctx.send(embed=_err_embed("gimme something to play. `.playbc <query>`", ctx))
        await self._play_bandcamp_core(ctx, query)

    @commands.command(aliases=["ytm"])
    @help_meta(
        usage="`.playytm <query>`",
        desc="Plays official studio-quality music tracks from YouTube Music.",
        section="Playback",
        examples=[".playytm starboy", ".ytm blinding lights"],
        params=[
            {"name": "query", "type": "str", "required": True, "desc": "Song name or artist on YouTube Music."},
        ],
        note="Join a voice channel first. Queries YouTube Music directly for high-bitrate studio audio.",
    )
    async def playytm(self, ctx: commands.Context, *, query: str = None) -> None:
        if not query:
            return await ctx.send(embed=_err_embed("gimme something to play. `.playytm <query>`", ctx))
        if not await self._check_vc(ctx):
            return
        player = await self._connect_player(ctx)
        if player is None:
            return
        tracks = await self._yt_search_with_retry(query, source="ytmsearch")
        if not tracks:
            return await ctx.send(embed=_err_embed(f"couldn't find anything on YouTube Music for `{query}`.", ctx))
        if isinstance(tracks, list) and len(tracks) > 1:
            tracks = [self._prefer_audio_track(tracks, query)]
        await self._queue_tracks(ctx, player, tracks, source_label="YouTube Music")

    @commands.command(name="karaoke")
    @help_meta(
        usage="`.karaoke [query]`",
        desc="plays the karaoke version of a song or current track",
        section="Playback",
        examples=[".karaoke creep", ".karaoke"],
        params=[
            {
                "name": "query",
                "type": "str",
                "required": False,
                "desc": "song name to search karaoke for. if omitted, uses current track",
            },
        ],
        note="join a voice channel first. appends karaoke to your search automatically",
    )
    async def karaoke(self, ctx: commands.Context, *, query: str | None = None) -> None:
        target = (query or "").strip()
        if not target:
            player = cast(wavelink.Player, ctx.voice_client) if ctx.voice_client else None
            title = getattr(getattr(player, "current", None), "title", None)
            if not title:
                return await ctx.send(embed=_err_embed("gimme something to play. `.karaoke <query>`", ctx))
            target = title

        if not target.lower().startswith(("http://", "https://")) and "karaoke" not in target.lower():
            target = f"{target} karaoke"

        await self._play_core(ctx, target)

    async def _handle_skip_unified(
        self,
        ctx_or_interaction: commands.Context | discord.Interaction,
        player: wavelink.Player,
    ) -> None:
        is_interaction = isinstance(ctx_or_interaction, discord.Interaction)
        author = ctx_or_interaction.user if is_interaction else ctx_or_interaction.author
        channel = getattr(player, "channel", None)
        if not channel:
            return
        listeners = [m for m in getattr(channel, "members", []) if not m.bot]

        # Prune stale votes from members who disconnected from VC
        if not hasattr(player, "_skip_votes"):
            player._skip_votes = set()
        current_member_ids = {m.id for m in listeners}
        player._skip_votes.intersection_update(current_member_ids)

        # Strictly majority formula: (> 50%)
        required = (len(listeners) // 2) + 1

        perms = getattr(author, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))
        is_requester = bool(player.current and getattr(player.current, "requester_id", None) == author.id)

        async def _reply(text: str, ephemeral: bool = False):
            if is_interaction:
                if ctx_or_interaction.response.is_done():
                    await ctx_or_interaction.followup.send(text, ephemeral=ephemeral)
                else:
                    await ctx_or_interaction.response.send_message(text, ephemeral=ephemeral)
            else:
                await ctx_or_interaction.send(text)

        async def _confirm_skip():
            player._skip_votes.clear()
            player._skip_initiator = None
            gid = getattr(getattr(player, "guild", None), "id", None)
            if gid is not None:
                self._skipped_guilds.add(gid)
            q = getattr(player, "queue", None)
            if q is not None and hasattr(q, "loaded"):
                try:
                    q.loaded = None
                except Exception:
                    pass
            try:
                await player.skip(force=True)
            except Exception:
                if gid is not None:
                    self._skipped_guilds.discard(gid)
                raise
            if is_interaction:
                await _reply("-# skipped track.")
            else:
                await _safe_react(ctx_or_interaction)

        if len(listeners) <= 1 or is_staff or is_requester:
            return await _confirm_skip()

        if author.id in player._skip_votes:
            return await _reply("-# you already voted to skip this track.", ephemeral=True)

        if not hasattr(player, "_skip_initiator") or player._skip_initiator is None:
            player._skip_initiator = author

        player._skip_votes.add(author.id)
        votes = len(player._skip_votes)

        if votes >= required:
            player._skip_votes.clear()
            player._skip_initiator = None
            gid = getattr(getattr(player, "guild", None), "id", None)
            if gid is not None:
                self._skipped_guilds.add(gid)
            q = getattr(player, "queue", None)
            if q is not None and hasattr(q, "loaded"):
                try:
                    q.loaded = None
                except Exception:
                    pass
            try:
                await player.skip(force=True)
            except Exception:
                if gid is not None:
                    self._skipped_guilds.discard(gid)
                raise
            await _reply(f"-# vote passed ({votes}/{required}) — skipped.")
        else:
            initiator_name = player._skip_initiator.display_name if player._skip_initiator else "someone"
            await _reply(f"-# skip vote: **{votes}/{required}** — need {required - votes} more vote(s). started by {initiator_name}.")

    async def _handle_skip(self, ctx: commands.Context, *, vote_initiator: discord.Member = None) -> None:
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player:
            return
        if not hasattr(player, "_skip_initiator") or player._skip_initiator is None:
            if vote_initiator is not None:
                player._skip_initiator = vote_initiator
        await self._handle_skip_unified(ctx, player)

    @commands.command(aliases=["next"])
    @help_meta(
        usage="`.skip`",
        desc="Skips the current track. Requires a vote if multiple people are in voice.",
        section="Playback",
        examples=[".skip"],
        params=[],
        note="If you're alone, the track skips immediately. In a group, a vote is started.",
    )
    async def skip(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        await self._handle_skip(ctx, vote_initiator=ctx.author)

    @commands.command(aliases=["vs"])
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.voteskip`",
        desc="Starts a vote to skip the current track.",
        section="Playback",
        examples=[".voteskip"],
        params=[],
        note="Works in tandem with `.skip`. Majority vote is required in group sessions. 10s cooldown between votes.",
    )
    async def voteskip(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        await self._handle_skip(ctx, vote_initiator=ctx.author)

    @commands.command(aliases=["dc", "stop"])
    @help_meta(
        usage="`.disconnect`",
        desc="Stops playback, clears the queue, and leaves the voice channel.",
        section="Playback",
        examples=[".disconnect"],
        params=[],
        note="Prompts confirmation if multiple listeners or 5+ queued tracks exist.",
    )
    async def disconnect(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player:
            return await ctx.send(embed=_err_embed("not connected.", ctx))

        guild_id = ctx.guild.id

        async def _do_disconnect():
            self._cleanup_guild_state(guild_id)
            try:
                await player.disconnect()
            except Exception:
                pass

        channel = getattr(player, "channel", None)
        listeners = [m for m in getattr(channel, "members", []) if not m.bot] if channel else []
        perms = getattr(ctx.author, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator or perms.manage_channels))
        q_count = getattr(player.queue, "count", len(player.queue)) if hasattr(player, "queue") else 0

        if len(listeners) > 1 and not is_staff:
            view = MusicConfirmView(ctx.author.id, _do_disconnect, action_text="stopped playback and disconnected", guild_id=guild_id)
            view.prompt_text = "-# other listeners are in vc · stop playback and disconnect?"
            view.rebuild()
            await send_panel(ctx, view)
            return
        elif q_count >= 5:
            view = MusicConfirmView(ctx.author.id, _do_disconnect, action_text="stopped playback and cleared queue", guild_id=guild_id)
            view.prompt_text = f"-# **{q_count}** tracks in queue · stop playback and wipe queue?"
            view.rebuild()
            await send_panel(ctx, view)
            return

        await _do_disconnect()
        await _safe_react(ctx)

    @commands.command(name="autopause")
    @help_meta(
        usage="`.autopause`",
        desc="Toggles automatic pausing when the voice channel is empty.",
        section="Playback",
        examples=[".autopause"],
        params=[],
        note="When enabled, music automatically pauses when all listeners leave and resumes when someone rejoins.",
    )
    async def autopause_cmd(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        gid = ctx.guild.id
        if gid in self.autopause_guilds:
            self.autopause_guilds.remove(gid)
            await asyncio.to_thread(save_json, AUTOPAUSE_FILE, list(self.autopause_guilds))
            await ctx.send("-# autopause disabled.")
        else:
            self.autopause_guilds.add(gid)
            await asyncio.to_thread(save_json, AUTOPAUSE_FILE, list(self.autopause_guilds))
            await ctx.send("-# autopause enabled · music will pause when vc is empty and resume on rejoin.")

    @commands.command(aliases=["vol"])
    @help_meta(
        usage="`.volume [1-200]`",
        desc="Checks or sets the playback volume (1-200%).",
        section="Playback",
        examples=[".volume", ".volume 50", ".volume 150"],
        params=[
            {"name": "level", "type": "int", "required": False, "desc": "Volume level (1-200). Omit to check current volume."},
        ],
        note="Default is 100%. Values above 100 may cause distortion.",
    )
    async def volume(self, ctx: commands.Context, value: int = None) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if value is None:
            return await ctx.send(f"-# volume: **{player.volume}**")

        channel = getattr(player, "channel", None)
        listeners = [m for m in getattr(channel, "members", []) if not m.bot] if channel else []
        perms = getattr(ctx.author, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))

        if len(listeners) > 1 and value > 100 and not is_staff:
            return await ctx.send("-# volume above 100 requires manage server when others are in vc.")

        value = max(1, min(200, value))
        await player.set_volume(value)
        await _safe_react(ctx)

    @commands.command()
    @help_meta(
        usage="`.pause`",
        desc="Pauses the current playback.",
        section="Playback",
        examples=[".pause"],
        params=[],
        note="Use `.resume` to continue playing.",
    )
    async def pause(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if player.paused:
            return await ctx.send("-# already paused.")
        await player.pause(True)
        await _safe_react(ctx)
        if player.channel:
            await self._update_vc_status(player.channel.id, "paused | Neixo")

    @commands.command()
    @help_meta(
        usage="`.resume`",
        desc="Resumes paused playback.",
        section="Playback",
        examples=[".resume"],
        params=[],
        note="Only works if playback is currently paused.",
    )
    async def resume(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player.paused:
            return await ctx.send("-# not paused.")
        await player.pause(False)
        await _safe_react(ctx)
        if player.channel and player.current:
            await self._update_vc_status(player.channel.id, f"{player.current.title} | Neixo")

    @commands.command(aliases=["np", "now"])
    @help_meta(
        usage="`.nowplaying`",
        desc="Shows the currently playing track with a generated music card.",
        section="Playback",
        examples=[".nowplaying"],
        params=[],
        note="Displays an interactive embed with album art, progress bar, and controls.",
    )
    async def nowplaying(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        track = player.current
        msg = await ctx.send(embed=discord.Embed(
            description=f"**{track.title}** by {track.author}\n-# generating card...",
            color=get_embed_color(ctx.guild.id),
        ))

        pos = player.position
        try:
            progress = pos / track.length if track.length else 0.0
            card_file = await _gen_music_card(
                track.title,
                track.author,
                track.artwork,
                _fmt_time(track.length),
                progress=progress,
                position_str=_fmt_time(pos),
                session=self._http_session
            )
        except Exception as e:
            log.warning("nowplaying card gen failed: %s", e)
            return await msg.edit(embed=_err_embed("couldn't generate card.", ctx))

        if not player.current or player.current != track:
            return await msg.edit(embed=_err_embed("track changed before card could generate.", ctx))

        embed = discord.Embed(
            description=f"-# **[{track.title}]({track.uri})** by {track.author}",
            color=get_embed_color(ctx.guild.id),
        )
        embed.set_image(url="attachment://neixomusiccard.png")
        await msg.edit(embed=embed, attachments=[card_file])

    @commands.command()
    @help_meta(
        usage="`.loop`",
        desc="Opens a dropdown to set the loop mode (track / queue / off).",
        section="Playback",
        examples=[".loop"],
        params=[],
        note="Select from the dropdown: Track (repeat one), Queue (repeat all), or Off.",
    )
    async def loop(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        view = LoopView(player, ctx.author.id)
        await send_panel(ctx, view)
        await view.wait()

    @commands.command()
    @help_meta(
        usage="`.shuffle`",
        desc="Shuffles the current queue into a random order.",
        section="Playback",
        examples=[".shuffle"],
        params=[],
        note="The current track continues playing; only upcoming tracks are shuffled.",
    )
    async def shuffle(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        player.queue.shuffle()
        await _safe_react(ctx)

    @commands.command()
    @help_meta(
        usage="`.autoplay`",
        desc="Toggles autoplay — plays similar tracks after the queue ends.",
        section="Playback",
        examples=[".autoplay"],
        params=[],
        note="When enabled, the bot will automatically add similar tracks when the queue is empty.",
    )
    async def autoplay(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        # Always keep wavelink's native AutoPlay disabled to avoid racing on_wavelink_track_end
        player.autoplay = wavelink.AutoPlayMode.disabled
        guild_id = ctx.guild.id
        new_state = not self._autoplay.get(guild_id, False)
        self._autoplay[guild_id] = new_state
        label = "enabled" if new_state else "disabled"
        await ctx.send(embed=_ok_embed(f"autoplay **{label}**.", ctx))

    @commands.command()
    @help_meta(
        usage="`.seek <time>`",
        desc="Jumps to a specific position in the current track.",
        section="Controls",
        examples=[".seek 1:30", ".seek 90"],
        params=[
            {"name": "time", "type": "str", "required": True, "desc": "Target position: `1:30` (mm:ss) or `90` (seconds)."},
        ],
        note="Not supported on all tracks (e.g. live streams).",
    )
    async def seek(self, ctx: commands.Context, *, position: str) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        try:
            parts = position.strip().split(":")
            if len(parts) == 3:
                ms = (int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])) * 1000
            elif len(parts) == 2:
                ms = (int(parts[0]) * 60 + int(parts[1])) * 1000
            else:
                ms = int(parts[0]) * 1000
        except ValueError:
            return await ctx.send(embed=_err_embed("use format `1:30`, `90`, or `1:30:00`.", ctx))
        max_ms = player.current.length if player.current.length is not None else ms
        ms = max(0, min(ms, max_ms))
        await player.seek(ms)
        await _safe_react(ctx)
        # Restart live lyrics if active
        guild_id = ctx.guild.id
        if guild_id in self._live_tasks:
            view = self._np_views.get(guild_id)
            synced = view._synced_lines if view else None
            if synced and player.current:
                await self._start_live_lyrics(ctx.channel, player, synced, player.current)
    @commands.command(aliases=["ff"])
    @help_meta(
        usage="`.fastforward [seconds]`",
        desc="Fast-forwards by a number of seconds (default 10s).",
        section="Controls",
        examples=[".fastforward", ".fastforward 30"],
        params=[
            {"name": "seconds", "type": "int", "required": False, "desc": "Seconds to skip forward (default 10)."},
        ],
        note="Not supported on live streams.",
    )
    async def fastforward(self, ctx: commands.Context, seconds: int = 10) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        max_ms = player.current.length if player.current.length is not None else player.position + seconds * 1000
        new_pos = min(player.position + seconds * 1000, max_ms)
        await player.seek(new_pos)
        await _safe_react(ctx)
        guild_id = ctx.guild.id
        if guild_id in self._live_tasks:
            view = self._np_views.get(guild_id)
            synced = view._synced_lines if view else None
            if synced and player.current:
                await self._start_live_lyrics(ctx.channel, player, synced, player.current)

    @commands.command(aliases=["rw"])
    @help_meta(
        usage="`.rewind [seconds]`",
        desc="Rewinds by a number of seconds (default 10s).",
        section="Controls",
        examples=[".rewind", ".rewind 30"],
        params=[
            {"name": "seconds", "type": "int", "required": False, "desc": "Seconds to go back (default 10)."},
        ],
        note="Not supported on live streams.",
    )
    async def rewind(self, ctx: commands.Context, seconds: int = 10) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        new_pos = max(0, player.position - seconds * 1000)
        await player.seek(new_pos)
        await _safe_react(ctx)
        guild_id = ctx.guild.id
        if guild_id in self._live_tasks:
            view = self._np_views.get(guild_id)
            synced = view._synced_lines if view else None
            if synced and player.current:
                await self._start_live_lyrics(ctx.channel, player, synced, player.current)

    @commands.command()
    @help_meta(
        usage="`.replay`",
        desc="Restarts the current track from the beginning.",
        section="Controls",
        examples=[".replay"],
        params=[],
        note="Works like a seek to position 0.",
    )
    async def replay(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        await player.seek(0)
        await _safe_react(ctx)
        guild_id = ctx.guild.id
        if guild_id in self._live_tasks:
            view = self._np_views.get(guild_id)
            synced = view._synced_lines if view else None
            if synced and player.current:
                await self._start_live_lyrics(ctx.channel, player, synced, player.current)

    @commands.command(aliases=["sim"])
    @help_meta(
        usage="`.similar`",
        desc="Shows similar tracks to the current one. Pick up to 7 to add to the queue.",
        section="Playback",
        examples=[".similar"],
        params=[],
        note="Uses the current track to recommend similar songs via a selection menu.",
    )
    async def similar(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        vid_id = None
        if hasattr(player.current, "identifier"):
            vid_id = player.current.identifier
        elif hasattr(player.current, "uri"):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(player.current.uri).query)
            vid_id = params.get("v", [None])[0]
        if not vid_id:
            return await ctx.send(embed=_err_embed("similar only works on YouTube tracks. current track has no YouTube ID.", ctx))
        tracks = await self._fetch_similar(vid_id, cap=10)
        if not tracks:
            return await ctx.send(embed=_err_embed("no similar tracks found.", ctx))
        view = SimilarView(tracks, player, ctx.author.id)
        await send_panel(ctx, view)

    @commands.command(aliases=["dh", "genre", "hits"])
    @help_meta(
        usage="`.dailyhits`",
        desc="Opens a genre dropdown to load daily hit tracks.",
        section="Playback",
        examples=[".dailyhits"],
        params=[],
        note="Pick a genre from the dropdown to see today's top tracks in that genre.",
    )
    async def dailyhits(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        if not ctx.voice_client:
            player = await self._connect_player(ctx)
            if player:
                player.autoplay = wavelink.AutoPlayMode.disabled
        view = GenreView(self, ctx)
        await send_panel(ctx, view)

    # ── lyrics ────────────────────────────────────────────────

    @commands.command(aliases=["l", "lyric"])
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.lyrics [query]`",
        desc="Fetches lyrics for the current track or a search query. Results are paginated.",
        section="Playback",
        examples=[".lyrics", ".lyrics never gonna give you up"],
        params=[
            {"name": "query", "type": "str", "required": False, "desc": "Song name to search lyrics for. Omit to use current track."},
        ],
        note="Uses syncedlyrics and LRCLIB. Supports synced/karaoke-style lyrics. 10s cooldown between uses.",
    )
    async def lyrics(self, ctx: commands.Context, *, query: str = None) -> None:
        if query:
            clean = self._clean_query(query)
            if " - " in clean:
                artist, title = clean.split(" - ", 1)
            else:
                artist, title = "", clean
            result = await self._fetch_lyrics(artist, title)
            if not result:
                genius_link = f"https://genius.com/search?q={urllib.parse.quote(clean)}"
                embed = discord.Embed(
                    description=f"couldn't find lyrics for **{query}**.\n[search on genius]({genius_link})",
                    color=get_embed_color(ctx.guild.id),
                )
                return await ctx.send(embed=embed)
            lyrics = result[0]
        else:
            if not await self._check_vc(ctx) or not await self._check_playing(ctx):
                return
            player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
            track = player.current
            artist = track.author
            title = track.title
            result = await self._fetch_lyrics(artist, title)
            if not result:
                genius_link = f"https://genius.com/search?q={urllib.parse.quote(f'{artist} {title}')}"
                embed = discord.Embed(
                    description=f"couldn't find lyrics for **{title}** by **{artist}**.\n[search on genius]({genius_link})",
                    color=get_embed_color(ctx.guild.id),
                )
                return await ctx.send(embed=embed)
            lyrics = result[0]

        await self._send_lyrics(ctx, lyrics, artist, title)

    @lyrics.error
    async def lyrics_error(self, ctx: commands.Context, error):
        if isinstance(error, commands.CommandOnCooldown):
            await ctx.send("-# wait 10s before using this again.", delete_after=5)

    @commands.command()
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.sync`",
        desc="Forces synced karaoke-style lyrics for the current track.",
        section="Playback",
        examples=[".sync"],
        params=[],
        note="Only works if synced lyrics are available for the current track. 10s cooldown between uses.",
    )
    async def sync(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        track = player.current
        guild_id = player.guild.id

        # Check if view already has synced lines
        view = self._np_views.get(guild_id)
        synced = view._synced_lines if view else None

        if not synced:
            # Force fetch immediately (no 5s delay)
            result = await self._fetch_lyrics(track.author, track.title)
            if result:
                _, synced = result
                # Also populate the view if it exists
                if view and synced:
                    view._synced_lines = synced
                    view._lyrics_data = (track.author, track.title, result[0])
                    view.lyrics_btn.disabled = False
                    if hasattr(view, "rebuild"):
                        view.rebuild()
                    if getattr(view, "message", None):
                        try:
                            await view.message.edit(view=view)
                        except discord.HTTPException:
                            pass

        if not synced:
            return await ctx.send(embed=_err_embed("no synced lyrics available for this track.", ctx))

        # If already running, seek back 5s to resync
        if guild_id in self._live_tasks and not self._live_tasks[guild_id].done():
            seek_to = max(0, int(player.position) - 5000)
            await player.seek(seek_to)
        await self._start_live_lyrics(ctx.channel, player, synced, track)

    @staticmethod
    def _paginate_lyrics_lines(lyrics: str, max_lines: int = 25, max_chars: int = 3400) -> list[list[str]]:
        pages: list[list[str]] = []
        cur: list[str] = []
        cur_chars = 0
        for line in (lyrics or "").split("\n"):
            line_clipped = line[:max_chars]
            if cur and (len(cur) >= max_lines or cur_chars + len(line_clipped) + 1 > max_chars):
                pages.append(cur)
                cur = []
                cur_chars = 0
            cur.append(line_clipped)
            cur_chars += len(line_clipped) + 1
        if cur:
            pages.append(cur)
        return pages or [["no lyrics found."]]

    async def _send_lyrics(self, ctx: commands.Context, lyrics: str, artist: str, title: str):
        pages = self._paginate_lyrics_lines(lyrics)
        view = LyricsPaginationView(ctx.author.id, pages, title=title, artist=artist, guild_id=ctx.guild.id if ctx.guild else None)
        await send_panel(ctx, view)

    async def _send_lyrics_to_channel(
        self,
        channel: discord.TextChannel,
        lyrics: str,
        artist: str,
        title: str,
        author_id: int,
    ) -> discord.Message:
        pages = self._paginate_lyrics_lines(lyrics)
        view = LyricsPaginationView(author_id, pages, title=title, artist=artist, guild_id=channel.guild.id if getattr(channel, "guild", None) else None)
        check_limits(view)
        msg = await channel.send(view=view)
        view.message = msg
        return msg

    # ── queue group ───────────────────────────────────────────

    @commands.group(name="queue", aliases=["q"], invoke_without_command=True)
    @help_meta(
        usage="`.queue`",
        desc="Shows the current queue with total duration and loop mode. Paginated.",
        section="Controls",
        examples=[".queue"],
        params=[],
        note="Use `.queue remove`, `.queue shuffle`, `.queue empty`, `.queue move`, `.queue skipto`, or `.queue dedupe` for more queue management.",
    )
    async def queue_group(self, ctx: commands.Context) -> None:
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player or not getattr(player, "current", None):
            return await ctx.send(embed=_err_embed("nothing playing.", ctx))
        is_autoplay = bool(
            (ctx.guild and self._autoplay.get(ctx.guild.id, False))
            or getattr(player, "autoplay", None) == wavelink.AutoPlayMode.enabled
        )
        if is_autoplay and player.queue.is_empty:
            embed = discord.Embed(
                description=f"-# {Neixoemojis.get('cd')} | autoplay is on — neixo will pick the next track automatically.",
                color=get_embed_color(ctx.guild.id),
            )
            return await ctx.send(embed=embed)
        view = QueueView(ctx, player)
        await send_panel(ctx, view)

    @queue_group.command(name="remove", aliases=["rm"])
    @help_meta(
        usage="`.queue remove <position>`",
        desc="Removes a track from the queue by its position number.",
        section="Controls",
        examples=[".queue remove 3"],
        params=[
            {"name": "position", "type": "int", "required": True, "desc": "Position of the track in the queue to remove."},
        ],
        note="Use `.queue` to see positions.",
    )
    async def queue_remove(self, ctx: commands.Context, index: int) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        q = list(player.queue)
        if not q:
            return await ctx.send(embed=_err_embed("queue is empty.", ctx))
        if index < 1 or index > len(q):
            return await ctx.send(embed=_err_embed(f"invalid number. pick 1–{len(q)}.", ctx))
        removed = q[index - 1]
        player.queue.remove(removed)
        await ctx.send(embed=_ok_embed(f"removed **{removed.title}**.", ctx))

    @queue_group.command(name="shuffle")
    @help_meta(
        usage="`.queue shuffle`",
        desc="Shuffles the queue in place.",
        section="Controls",
        examples=[".queue shuffle"],
        params=[],
        note="Same as `.shuffle` but as a queue subcommand.",
    )
    async def queue_shuffle(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        player.queue.shuffle()
        await _safe_react(ctx)

    @queue_group.command(name="empty", aliases=["clear"])
    @commands.cooldown(1, 5, commands.BucketType.guild)
    @help_meta(
        usage="`.queue empty`",
        desc="Clears the entire queue.",
        section="Controls",
        examples=[".queue empty"],
        params=[],
        note="The current track will continue playing.",
    )
    async def queue_empty(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx, require_queue=True)
        if not player:
            return

        async def _do_clear():
            player.queue.clear()

        channel = getattr(player, "channel", None)
        listeners = [m for m in getattr(channel, "members", []) if not m.bot] if channel else []
        perms = getattr(ctx.author, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))

        if len(listeners) > 1 and len(player.queue) > 0 and not is_staff:
            view = MusicConfirmView(ctx.author.id, _do_clear, action_text="queue cleared", guild_id=ctx.guild.id)
            view.prompt_text = "-# clear entire queue for all listeners?"
            view.rebuild()
            await send_panel(ctx, view)
            return

        await _do_clear()
        await _safe_react(ctx)

    @commands.command(name="clear", aliases=["cq"])
    @commands.cooldown(1, 5, commands.BucketType.guild)
    @help_meta(
        usage="`.clear`",
        desc="Clears the playback queue.",
        section="Controls",
        examples=[".clear"],
        params=[],
        note="The current track will continue playing.",
    )
    async def clear_queue_cmd(self, ctx: commands.Context) -> None:
        await self.queue_empty(ctx)

    @commands.command(name="247", aliases=["twentyfourseven"])
    @commands.cooldown(1, 5, commands.BucketType.guild)
    @help_meta(
        usage="`.247`",
        desc="Toggles 24/7 mode so the bot stays in the voice channel even when empty.",
        section="Controls",
        examples=[".247"],
        params=[],
        note="When enabled, auto-disconnect on empty VC is bypassed.",
    )
    async def toggle_247(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        current = self._247.get(ctx.guild.id, False)
        new_state = not current
        self._247[ctx.guild.id] = new_state
        status_str = "enabled" if new_state else "disabled"
        await ctx.send(embed=_ok_embed(f"24/7 mode **{status_str}**.", ctx.guild.id))

    @queue_group.command(name="move", aliases=["mv"])
    @help_meta(
        usage="`.queue move <from> <to>`",
        desc="Moves a track from one position to another in the queue.",
        section="Controls",
        examples=[".queue move 5 2"],
        params=[
            {"name": "from", "type": "int", "required": True, "desc": "Current position of the track."},
            {"name": "to", "type": "int", "required": True, "desc": "New position for the track."},
        ],
        note="Use `.queue` to see positions.",
    )
    async def queue_move(self, ctx: commands.Context, position: int, new_position: int) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        q = list(player.queue)
        if not q:
            return await ctx.send(embed=_err_embed("queue is empty.", ctx))
        length = len(q)
        if not (1 <= position <= length) or not (1 <= new_position <= length):
            return await ctx.send(embed=_err_embed(f"positions must be between 1 and {length}.", ctx))
        if position == new_position:
            return await ctx.send(embed=_err_embed("that's already in that position.", ctx))
        track = q.pop(position - 1)
        q.insert(new_position - 1, track)
        player.queue.clear()
        for t in q:
            player.queue.put(t)
        await ctx.send(embed=_ok_embed(f"moved **{track.title}** to position **{new_position}**.", ctx))

    @queue_group.command(name="skipto", aliases=["st"])
    @help_meta(
        usage="`.queue skipto <pos>`",
        desc="Skips directly to a specific position in the queue.",
        section="Controls",
        examples=[".queue skipto 5"],
        params=[
            {"name": "pos", "type": "int", "required": True, "desc": "Queue position to skip to."},
        ],
        note="All tracks before the target position are removed.",
    )
    async def queue_skipto(self, ctx: commands.Context, position: int) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        q = list(player.queue)
        if not q:
            return await ctx.send(embed=_err_embed("queue is empty.", ctx))
        if position < 1 or position > len(q):
            return await ctx.send(embed=_err_embed(f"invalid position. pick 1–{len(q)}.", ctx))
        target = q[position - 1]
        player.queue.clear()
        if hasattr(player.queue, "loaded"):
            try:
                player.queue.loaded = None
            except Exception:
                pass
        await player.queue.put_wait(target)
        for t in q[position:]:
            await player.queue.put_wait(t)
        gid = getattr(getattr(player, "guild", None), "id", None)
        if gid is not None:
            self._skipped_guilds.add(gid)
        try:
            await player.skip(force=True)
        except Exception:
            if gid is not None:
                self._skipped_guilds.discard(gid)
            raise
        await ctx.send(embed=_ok_embed(f"skipped to **{target.title}** (position {position}).", ctx))

    @queue_group.command(name="dedupe")
    @help_meta(
        usage="`.queue dedupe`",
        desc="Removes duplicate tracks from the queue.",
        section="Controls",
        examples=[".queue dedupe"],
        params=[],
        note="Keeps only the first occurrence of each track.",
    )
    async def queue_dedupe(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx):
            return
        player = await self._require_player(ctx)
        if not player:
            return
        q = list(player.queue)
        if not q:
            return await ctx.send(embed=_err_embed("queue is empty.", ctx))
        seen = set()
        unique = []
        removed = 0
        for t in q:
            uri = getattr(t, "uri", None) or getattr(t, "identifier", str(id(t)))
            if uri in seen:
                removed += 1
            else:
                seen.add(uri)
                unique.append(t)
        if removed == 0:
            return await ctx.send(embed=_ok_embed("no duplicates found.", ctx))
        player.queue.clear()
        for t in unique:
            await player.queue.put_wait(t)
        await ctx.send(embed=_ok_embed(f"removed **{removed}** duplicate(s).", ctx))

    # ── preset filter dropdown ────────────────────────────────

    @commands.command()
    @help_meta(
        usage="`.preset`",
        desc="Opens a dropdown to browse and apply audio filters.",
        section="Filters",
        examples=[".preset"],
        params=[],
        note="Select from available filter presets. Use `.clearfilter` to reset.",
    )
    async def preset(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)

        options = [
            discord.SelectOption(label="Bass Boost", value="bassboost"),
            discord.SelectOption(label="Nightcore", value="nightcore"),
            discord.SelectOption(label="Lofi", value="lofi"),
            discord.SelectOption(label="Slowed+Reverb", value="slowed"),
            discord.SelectOption(label="8D Audio", value="eightd"),
            discord.SelectOption(label="Concert", value="concert"),
            discord.SelectOption(label="Dolby", value="dolby"),
            discord.SelectOption(label="Heaven", value="heaven"),
            discord.SelectOption(label="Instrumental", value="instrumental"),
            discord.SelectOption(label="Muffled", value="muffled"),
            discord.SelectOption(label="Dreamcore", value="dreamcore"),
            discord.SelectOption(label="Tremolo", value="tremolocmd"),
            discord.SelectOption(label="Vibrato", value="vibrato"),
            discord.SelectOption(label="Rotation", value="rotation"),
            discord.SelectOption(label="Reverse Room", value="reverseroom"),
            discord.SelectOption(label="Clear Filters", value="clearfilter"),
        ]

        select = Select(placeholder="Pick a filter", options=options, min_values=1, max_values=1)

        async def select_callback(interaction: discord.Interaction) -> None:
            if interaction.user.id != ctx.author.id:
                return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
            chosen = select.values[0]
            cmd = self.bot.get_command(chosen)
            if cmd:
                await interaction.response.defer()
                await ctx.invoke(cmd)
            else:
                await interaction.response.send_message("-# unknown filter.", ephemeral=True)

        select.callback = select_callback
        view = OwnedLayoutView(author_id=ctx.author.id, timeout=60)
        view.add_item(
            panel(
                ctx.guild.id,
                discord.ui.TextDisplay("-# pick a filter below."),
                discord.ui.ActionRow(select),
            )
        )
        await send_panel(ctx, view)

    # ── individual filter commands ────────────────────────────

    @commands.command(aliases=["bass", "bb"])
    @help_meta(
        usage="`.bassboost`",
        desc="Applies a heavy bass boost filter — punchy low-end.",
        section="Filters",
        examples=[".bassboost"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def bassboost(self, ctx: commands.Context) -> None:
        # Standard 15-band Lavalink EQ: bands 0–4 cover 25 Hz to 160 Hz.
        # Boost the low end smoothly without the hidden detune the old preset had.
        f = wavelink.Filters()
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.55},   # 25 Hz
            {"band": 1, "gain": 0.45},   # 40 Hz
            {"band": 2, "gain": 0.35},   # 63 Hz
            {"band": 3, "gain": 0.20},   # 100 Hz
            {"band": 4, "gain": 0.05},   # 160 Hz
        ])
        await self._apply_filter(ctx, f, "bass boost")

    @commands.command()
    @help_meta(
        usage="`.nightcore`",
        desc="Applies a higher pitch and speed filter — anime/nightcore style.",
        section="Filters",
        examples=[".nightcore"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def nightcore(self, ctx: commands.Context) -> None:
        # Classic anime nightcore: pitch + speed up by 20%.
        # Cut a hair off the lowest sub-bass (gets boomy at high speed) and
        # tame the very top so it isn't ear-piercing.
        f = wavelink.Filters()
        f.timescale.set(speed=1.2, pitch=1.2, rate=1.0)
        f.equalizer.set(bands=[
            {"band": 0, "gain": -0.05},
            {"band": 1, "gain": -0.05},
            {"band": 13, "gain": -0.05},
            {"band": 14, "gain": -0.10},
        ])
        await self._apply_filter(ctx, f, "nightcore")

    @commands.command()
    @help_meta(
        usage="`.lofi`",
        desc="Applies a low-fidelity filter — mellow and warm sound.",
        section="Filters",
        examples=[".lofi"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def lofi(self, ctx: commands.Context) -> None:
        # Mellow, warm, slightly slowed — classic study-beats vibe.
        # Roll off everything above 1.6 kHz progressively for that vinyl-warm
        # feel, slight bass lift, and a low-pass on top for the muffled tape sound.
        f = wavelink.Filters()
        f.timescale.set(speed=0.85, pitch=0.85, rate=1.0)
        f.low_pass.set(smoothing=20.0)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.15},
            {"band": 1, "gain": 0.15},
            {"band": 2, "gain": 0.10},
            {"band": 9,  "gain": -0.10},
            {"band": 10, "gain": -0.15},
            {"band": 11, "gain": -0.20},
            {"band": 12, "gain": -0.25},
            {"band": 13, "gain": -0.30},
            {"band": 14, "gain": -0.30},
        ])
        await self._apply_filter(ctx, f, "lofi")

    @commands.command()
    @help_meta(
        usage="`.slowed`",
        desc="Applies a slowed + reverb effect — chill and dreamy.",
        section="Filters",
        examples=[".slowed"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def slowed(self, ctx: commands.Context) -> None:
        # Slowed-and-reverb style. Lavalink has no real reverb, so we fake the
        # "spacey" feel with a soft low-pass + a gentle low-frequency tremolo,
        # plus a slowed pitched-down timescale.
        # Crucially: no karaoke filter — the old preset was deleting the vocals.
        f = wavelink.Filters()
        f.timescale.set(speed=0.83, pitch=0.92, rate=1.0)
        f.low_pass.set(smoothing=15.0)
        f.tremolo.set(frequency=0.6, depth=0.10)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.10},
            {"band": 1, "gain": 0.10},
            {"band": 13, "gain": -0.10},
            {"band": 14, "gain": -0.15},
        ])
        await self._apply_filter(ctx, f, "slowed + reverb")

    @commands.command()
    @help_meta(
        usage="`.concert`",
        desc="Applies a live concert hall reverb effect.",
        section="Filters",
        examples=[".concert"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def concert(self, ctx: commands.Context) -> None:
        # Live-hall feel: classic "smile" EQ (boosted bass + treble, slight mid scoop)
        # plus a small amount of cross-channel bleed for stereo widening.
        # The old preset's channel_mix used identity values (1/0/0/1) which was
        # a no-op — fixed below.
        f = wavelink.Filters()
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.20},
            {"band": 1, "gain": 0.20},
            {"band": 2, "gain": 0.15},
            {"band": 3, "gain": 0.10},
            {"band": 6, "gain": -0.05},
            {"band": 7, "gain": -0.05},
            {"band": 12, "gain": 0.10},
            {"band": 13, "gain": 0.15},
            {"band": 14, "gain": 0.20},
        ])
        f.channel_mix.set(
            left_to_left=0.95,  left_to_right=0.10,
            right_to_left=0.10, right_to_right=0.95,
        )
        await self._apply_filter(ctx, f, "concert")

    @commands.command()
    @help_meta(
        usage="`.eightd`",
        desc="Applies 8D audio — sound rotates around your head.",
        section="Filters",
        examples=[".eightd"],
        params=[],
        note="Toggle effect. Best experienced with headphones. Use `.clearfilter` to remove.",
    )
    async def eightd(self, ctx: commands.Context) -> None:
        # 8D — rotation_hz=0.2 is the standard "around your head" speed.
        # The old 0.28 was too fast and made it feel dizzy.
        # This is the ONLY preset that should use rotation.
        f = wavelink.Filters()
        f.rotation.set(rotation_hz=0.2)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.15},
            {"band": 1, "gain": 0.10},
            {"band": 13, "gain": 0.05},
        ])
        await self._apply_filter(ctx, f, "8D")

    @commands.command()
    @help_meta(
        usage="`.dolby`",
        desc="Applies a Dolby surround sound effect.",
        section="Filters",
        examples=[".dolby"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def dolby(self, ctx: commands.Context) -> None:
        # Surround / cinematic feel: smile EQ for big bass + sparkly highs,
        # plus a meaningful amount of channel cross-bleed for spatial spread.
        # Removed the rotation filter (that was making it spin like 8D) and
        # the karaoke filter (was eating the vocals).
        f = wavelink.Filters()
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.30},
            {"band": 1, "gain": 0.25},
            {"band": 2, "gain": 0.15},
            {"band": 5, "gain": -0.05},
            {"band": 6, "gain": -0.05},
            {"band": 12, "gain": 0.15},
            {"band": 13, "gain": 0.20},
            {"band": 14, "gain": 0.25},
        ])
        f.channel_mix.set(
            left_to_left=0.85,  left_to_right=0.20,
            right_to_left=0.20, right_to_right=0.85,
        )
        await self._apply_filter(ctx, f, "dolby surround", vol_cap=90)

    @commands.command()
    @help_meta(
        usage="`.heaven`",
        desc="Applies an ethereal, airy filter — floaty and soft.",
        section="Filters",
        examples=[".heaven"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def heaven(self, ctx: commands.Context) -> None:
        # Floaty, airy, slightly slowed and lifted in pitch like a music box.
        # Highs sparkle, lows are gentle, slight stereo widening for "open" feel.
        # Removed the rotation (was spinning) and karaoke (was killing vocals).
        f = wavelink.Filters()
        f.timescale.set(speed=0.92, pitch=1.05, rate=1.0)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.05},
            {"band": 1, "gain": 0.05},
            {"band": 6, "gain": -0.05},
            {"band": 7, "gain": -0.05},
            {"band": 12, "gain": 0.20},
            {"band": 13, "gain": 0.30},
            {"band": 14, "gain": 0.35},
        ])
        f.channel_mix.set(
            left_to_left=0.90,  left_to_right=0.15,
            right_to_left=0.15, right_to_right=0.90,
        )
        await self._apply_filter(ctx, f, "heaven", vol_cap=85)

    @commands.command(aliases=["vocalscut"])
    @help_meta(
        usage="`.instrumental`",
        desc="Attempts to remove vocals — karaoke mode.",
        section="Filters",
        examples=[".instrumental"],
        params=[],
        note="Toggle effect. Works best on tracks with centered vocals. Use `.clearfilter` to remove.",
    )
    async def instrumental(self, ctx: commands.Context) -> None:
        f = wavelink.Filters()
        f.karaoke.set(level=1.0, mono_level=1.0, filter_band=220.0, filter_width=200.0)
        await self._apply_filter(ctx, f, "instrumental/karaoke", vol_cap=90)

    @commands.command(aliases=["underwater", "muffle"])
    @help_meta(
        usage="`.muffled`",
        desc="Applies a muffled underwater effect.",
        section="Filters",
        examples=[".muffled"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def muffled(self, ctx: commands.Context) -> None:
        # Heavy low-pass + progressive treble roll-off for that
        # behind-a-wall / underwater sound. No karaoke (that was unrelated).
        f = wavelink.Filters()
        f.low_pass.set(smoothing=40.0)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.10},
            {"band": 1, "gain": 0.10},
            {"band": 8,  "gain": -0.15},
            {"band": 9,  "gain": -0.25},
            {"band": 10, "gain": -0.35},
            {"band": 11, "gain": -0.45},
            {"band": 12, "gain": -0.50},
            {"band": 13, "gain": -0.50},
            {"band": 14, "gain": -0.50},
        ])
        await self._apply_filter(ctx, f, "muffled", vol_cap=90)

    @commands.command(aliases=["tremolo", "trem"])
    @help_meta(
        usage="`.tremolocmd`",
        desc="Applies a tremolo effect — rapid volume oscillation.",
        section="Filters",
        examples=[".tremolocmd"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def tremolocmd(self, ctx: commands.Context) -> None:
        # Just amplitude oscillation. The old preset stacked an aggressive
        # bass boost + low-pass on top which fought the effect.
        f = wavelink.Filters()
        f.tremolo.set(frequency=4.0, depth=0.6)
        await self._apply_filter(ctx, f, "tremolo", vol_cap=95)

    @commands.command()
    @help_meta(
        usage="`.vibrato`",
        desc="Applies a vibrato effect — rapid pitch oscillation.",
        section="Filters",
        examples=[".vibrato"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def vibrato(self, ctx: commands.Context) -> None:
        # Pitch oscillation. Removed the karaoke filter the old preset had —
        # vibrato has nothing to do with vocal removal.
        f = wavelink.Filters()
        f.vibrato.set(frequency=8.0, depth=0.7)
        await self._apply_filter(ctx, f, "vibrato", vol_cap=95)

    @commands.command(aliases=["dreamy", "dream", "trance"])
    @help_meta(
        usage="`.dreamcore`",
        desc="Applies a trance-like dreamy filter.",
        section="Filters",
        examples=[".dreamcore"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def dreamcore(self, ctx: commands.Context) -> None:
        # Dreamy, slightly sped-up trance feel. Subtle tremolo gives the
        # pulsing energy without it feeling jittery.
        # Dropped the rotation filter (was making it spin like 8D) and
        # the over-the-top pitch=1.2 (sounded chipmunk).
        f = wavelink.Filters()
        f.timescale.set(speed=1.05, pitch=1.08, rate=1.0)
        f.tremolo.set(frequency=3.0, depth=0.25)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.10},
            {"band": 1, "gain": 0.10},
            {"band": 12, "gain": 0.15},
            {"band": 13, "gain": 0.20},
            {"band": 14, "gain": 0.20},
        ])
        await self._apply_filter(ctx, f, "dreamcore", vol_cap=92)

    @commands.command(aliases=["hall", "cave"])
    @help_meta(
        usage="`.rotation`",
        desc="Applies a hall/spacious cave-like ambience effect.",
        section="Filters",
        examples=[".rotation"],
        params=[],
        note="Toggle effect. For 8D rotation specifically, use `.eightd`. Use `.clearfilter` to remove.",
    )
    async def rotation(self, ctx: commands.Context) -> None:
        # Hall / cave ambience. Lavalink has no real reverb, so we approximate:
        # slight low-pass for "distance", a mid scoop (rooms naturally absorb
        # mids), gentle tremolo for spaciousness, and a small amount of
        # cross-channel bleed so it feels wide instead of dry.
        # Removed the actual rotation filter — that was a left↔right pan effect,
        # not hall ambience. (For 8D rotation, use .eightd.)
        f = wavelink.Filters()
        f.timescale.set(speed=0.97, pitch=0.98, rate=1.0)
        f.low_pass.set(smoothing=8.0)
        f.tremolo.set(frequency=0.7, depth=0.12)
        f.equalizer.set(bands=[
            {"band": 0, "gain": 0.15},
            {"band": 1, "gain": 0.10},
            {"band": 5, "gain": -0.10},
            {"band": 6, "gain": -0.15},
            {"band": 7, "gain": -0.10},
            {"band": 13, "gain": 0.05},
            {"band": 14, "gain": 0.05},
        ])
        f.channel_mix.set(
            left_to_left=0.85,  left_to_right=0.20,
            right_to_left=0.20, right_to_right=0.85,
        )
        await self._apply_filter(ctx, f, "hall", vol_cap=90)

    @commands.command(aliases=["reversefx", "fliproom"])
    @help_meta(
        usage="`.reverseroom`",
        desc="Applies a reverse room — flipped spatial effect.",
        section="Filters",
        examples=[".reverseroom"],
        params=[],
        note="Toggle effect. Use `.clearfilter` to remove.",
    )
    async def reverseroom(self, ctx: commands.Context) -> None:
        # Disorienting flipped-room feel: slow wobble in pitch, slightly
        # slowed playback, and a mid scoop for that "wrong way round" vibe.
        # Dropped the rotation filter (left↔right pan was the wrong tool).
        f = wavelink.Filters()
        f.timescale.set(speed=0.92, pitch=0.95, rate=1.0)
        f.vibrato.set(frequency=2.0, depth=0.4)
        f.low_pass.set(smoothing=6.0)
        f.equalizer.set(bands=[
            {"band": 0, "gain": -0.05},
            {"band": 4, "gain": 0.10},
            {"band": 5, "gain": 0.10},
            {"band": 7, "gain": -0.10},
            {"band": 8, "gain": -0.15},
            {"band": 13, "gain": -0.10},
        ])
        await self._apply_filter(ctx, f, "reverse room", vol_cap=88)

    @commands.command(aliases=["cf", "clearfilters"])
    @help_meta(
        usage="`.clearfilter`",
        desc="Clears all active audio filters and restores clean audio.",
        section="Filters",
        examples=[".clearfilter"],
        params=[],
        note="Turns off all filter effects at once.",
    )
    async def clearfilter(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        await player.set_filters(wavelink.Filters())
        await _safe_react(ctx)

    @commands.command()
    @help_meta(
        usage="`.save`",
        desc="DMs you the current track info so you don't lose it.",
        section="Playback",
        examples=[".save"],
        params=[],
        note="Sends a DM with the track name, artist, and URL.",
    )
    async def save(self, ctx: commands.Context) -> None:
        if not await self._check_vc(ctx) or not await self._check_playing(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        track = player.current
        embed = discord.Embed(
            description=f"**[{track.title}]({track.uri})**\nby {track.author} — {_fmt_time(track.length)}",
            color=get_embed_color(ctx.guild.id),
        )
        if track.artwork:
            embed.set_thumbnail(url=track.artwork)
        try:
            await ctx.author.send(embed=embed)
            await _safe_react(ctx)
        except discord.Forbidden:
            await ctx.send(embed=_err_embed("couldn't DM you. check your privacy settings.", ctx))

    @commands.command(aliases=["recent"])
    @help_meta(
        usage="`.history`",
        desc="Shows the last 10 tracks that were played in this session.",
        section="Playback",
        examples=[".history"],
        params=[],
        note="Session history resets when the bot leaves the voice channel.",
    )
    async def history(self, ctx: commands.Context) -> None:
        hist = self._history.get(ctx.guild.id)
        if not hist:
            return await ctx.send(embed=_err_embed("no history yet.", ctx))
        tracks = list(reversed(hist))[:10]
        desc = "\n".join(f"-# {i}. [{t.title}]({t.uri})" for i, t in enumerate(tracks, 1))
        await ctx.send(embed=discord.Embed(
            description=f"{Neixoemojis.get('cd')} | **recently played**\n\n{desc}",
            color=get_embed_color(ctx.guild.id),
        ))

    @commands.command(aliases=["pn"])
    @help_meta(
        usage="`.playnext <query>`",
        desc="Adds a track to the front of the queue so it plays next.",
        section="Playback",
        examples=[".playnext never gonna give you up", ".playnext https://youtu.be/dQw4w9WgXcQ"],
        params=[
            {"name": "query", "type": "str", "required": True, "desc": "Song name or URL. Same sources as `.play`."},
        ],
        note="The track is inserted at position 1 in the queue (after the current track).",
    )
    async def playnext(self, ctx: commands.Context, *, query: str = None) -> None:
        if not query:
            return await ctx.send(embed=_err_embed("gimme a track. `.playnext <query>`", ctx))
        if not await self._check_vc(ctx):
            return
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player:
            return await ctx.send(embed=_err_embed("not connected.", ctx))
        tracks = await self._search_with_fallback(query)
        if not tracks:
            return await ctx.send(embed=_err_embed("nothing found.", ctx))
        if isinstance(tracks, list) and len(tracks) > 1:
            tracks = [self._prefer_audio_track(tracks, query)]
        track = tracks[0] if isinstance(tracks, list) else tracks
        if isinstance(track, wavelink.Playlist):
            track = next(
                (t for t in track.tracks if _is_track_allowed(t)[0]),
                None,
            )
            if track is None:
                return await ctx.send(
                    embed=_err_embed("no playable track in that result (too long / live).", ctx)
                )
        ok, reason = _is_track_allowed(track)
        if not ok:
            return await ctx.send(embed=_err_embed(reason, ctx))
        # set requester_id for stats (use setattr to avoid wavelink immutability issues)
        try:
            track.requester_id = ctx.author.id
        except Exception:
            try:
                setattr(track, 'requester_id', ctx.author.id)
            except Exception:
                pass
        player.queue.put_at(0, track)
        await ctx.send(embed=_ok_embed(f"**{track.title}** will play next.", ctx))

    @commands.command()
    @help_meta(
        usage="`.radio <name>`",
        desc="Plays an internet radio station by name.",
        section="Playback",
        examples=[".radio lofi", ".radio chillhop"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "Radio station name or search term."},
        ],
        note="Joins voice and starts streaming the radio station.",
    )
    async def radio(self, ctx: commands.Context, *, name: str = None) -> None:
        if not name:
            return await ctx.send(embed=_err_embed("gimme a station name. `.radio <name>`", ctx))
        if not await self._check_vc(ctx):
            return
        player = await self._connect_player(ctx)
        if player is None:
            return
        # try multiple radio-browser mirrors with timeout and lastcheckok validation
        mirrors = ["https://de1.api.radio-browser.info", "https://nl1.api.radio-browser.info", "https://at1.api.radio-browser.info"]
        data = None
        session = await self._get_session()
        for base in mirrors:
            url = f"{base}/json/stations/byname/{urllib.parse.quote(name)}?limit=5&hidebroken=True&order=clickcount"
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=6)) as r:
                    if r.status != 200:
                        continue
                    j = await r.json()
                    if j:
                        # validate lastcheckok and url
                        valid = []
                        for s in j:
                            if not s.get("lastcheckok") and s.get("lastcheckok") != 1:
                                # allow if missing but check url exists
                                if not s.get("url_resolved") and not s.get("url"):
                                    continue
                            if s.get("url_resolved") or s.get("url"):
                                valid.append(s)
                        if valid:
                            data = valid
                            break
            except Exception as e:
                log.warning("radio mirror %s failed: %s", base, e)
                continue
        if data is None:
            return await ctx.send(embed=_err_embed("radio lookup failed (all mirrors).", ctx))
        if not data:
            return await ctx.send(embed=_err_embed("no station found for that name.", ctx))
        station = data[0]
        stream_url = (station.get("url_resolved") or station.get("url") or "").strip()
        if not stream_url or not stream_url.startswith(("http://", "https://")):
            return await ctx.send(embed=_err_embed("station has no valid stream url.", ctx))
        safe, resolved_url = await self._validate_stream_url(stream_url)
        if not safe:
            return await ctx.send(embed=_err_embed("station stream url blocked for security.", ctx))
        try:
            result = await wavelink.Playable.search(resolved_url, source=None)
        except Exception as e:
            log.warning("radio resolve error: %s", e)
            return await ctx.send(embed=_err_embed("couldn't play station.", ctx))
        if isinstance(result, list) and result:
            track = result[0]
        elif result and not isinstance(result, list):
            track = result
        else:
            return await ctx.send(embed=_err_embed("station returned nothing.", ctx))
        if ctx.guild:
            async with self._get_lock(ctx.guild.id):
                await player.queue.put_wait(track)
                if not player.playing:
                    await player.play(player.queue.get())
        else:
            await player.queue.put_wait(track)
            if not player.playing:
                await player.play(player.queue.get())
        station_name = cogs.music_views._safe_link_label(station.get("name", name), 80)
        await ctx.send(embed=_ok_embed(f"playing **{station_name}** {Neixoemojis.get('cd')}", ctx))

    @commands.command(aliases=["eq"])
    @help_meta(
        usage="`.exportqueue`",
        desc="DMs you the current queue as clickable links.",
        section="Controls",
        examples=[".exportqueue"],
        params=[],
        note="Each track is sent as a clickable link to the song on its source platform.",
    )
    async def exportqueue(self, ctx: commands.Context) -> None:
        player: wavelink.Player = cast(wavelink.Player, ctx.voice_client)
        if not player or not player.current:
            return await ctx.send(embed=_err_embed("nothing playing.", ctx))
        lines = [f"**now playing:** [{player.current.title}]({player.current.uri})"]
        for i, t in enumerate(player.queue, 1):
            lines.append(f"**{i}.** [{t.title}]({t.uri})")
        content = "\n".join(lines)
        # split on line boundaries to avoid breaking markdown links, limit to 10 chunks
        chunks = []
        cur = ""
        for line in lines:
            if len(cur) + len(line) + 1 > 1900:
                chunks.append(cur)
                cur = line
                if len(chunks) >= 10:
                    break
            else:
                cur = cur + "\n" + line if cur else line
        if cur:
            chunks.append(cur)
        if len(chunks) > 10:
            chunks = chunks[:10]
            chunks[-1] += "\n…truncated (queue too large)"
        try:
            for chunk in chunks:
                await ctx.author.send(chunk)
            await ctx.send(embed=_ok_embed("queue sent to your DMs.", ctx))
        except discord.Forbidden:
            await ctx.send(embed=_err_embed("couldn't DM you. check your privacy settings.", ctx))

    @commands.command()
    @help_meta(
        usage="`.stats`",
        desc="Shows session stats: tracks played, total time, and top requester.",
        section="Playback",
        examples=[".stats"],
        params=[],
        note="Stats reset when the bot leaves the voice channel.",
    )
    async def stats(self, ctx: commands.Context) -> None:
        if not ctx.guild:
            return
        guild_stats = self._session_stats.get(ctx.guild.id)
        if not guild_stats:
            return await ctx.send(embed=_err_embed("no stats for this session yet.", ctx))
        total_time = _fmt_time(guild_stats["total_ms"])
        top_rid = max(guild_stats["requesters"], key=guild_stats["requesters"].get, default=None) if guild_stats["requesters"] else None
        top_name = "nobody"
        if top_rid:
            member = ctx.guild.get_member(top_rid)
            top_name = member.display_name if member else str(top_rid)
        desc = (
            f"-# tracks played: **{guild_stats['tracks']}**\n"
            f"-# total time: **{total_time}**\n"
            f"-# top requester: **{top_name}** ({guild_stats['requesters'].get(top_rid, 0)} tracks)"
        )
        await ctx.send(embed=discord.Embed(description=desc, color=get_embed_color(ctx.guild.id)))

    @voteskip.error
    async def voteskip_error(self, ctx: commands.Context, error):
        if isinstance(error, commands.CommandOnCooldown):
            await ctx.send("-# wait 10s before starting another vote.", delete_after=5)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
