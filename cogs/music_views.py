from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, cast

import discord
import wavelink
from discord import ui
from discord.ui import Select

from cogs.music_helpers import (
    GENRE_MAP,
    _err_embed,
    _fmt_time,
    _ok_embed,
    _spotify,
)
from neixoconfig import Neixoemojis
from v2ui import (
    OwnedLayoutView,
    panel,
    refresh,
    sep,
    title_row,
)

if TYPE_CHECKING:
    from cogs.music import Music

log = logging.getLogger(__name__)


def _safe_link_label(text: str, max_len: int = 80) -> str:
    """Strip markdown link/mention chars so untrusted track titles render safely."""
    cleaned = re.sub(r"[\[\]@`\r\n]", "", str(text or "")).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned or "track"

# ─────────────────────────────────────────────────────────────
# NOW-PLAYING VIEW (prev / pause-toggle / next / loop / lyrics)
# ─────────────────────────────────────────────────────────────

def _loop_label(mode: object) -> str:
    if mode == wavelink.QueueMode.loop:
        return "↻ 1"
    if mode == wavelink.QueueMode.loop_all:
        return "↻ ∞"
    return "↻"


class CallableButton(ui.Button):
    def __init__(self, callback_func, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._custom_callback = callback_func
        self.callback = self._invoke

    async def _invoke(self, interaction: discord.Interaction):
        await self._custom_callback(interaction)

    def __call__(self, interaction: discord.Interaction, button: ui.Button | None = None):
        return self._custom_callback(interaction)


class NowPlayingView(ui.LayoutView):
    def __init__(self, cog: Music, player: wavelink.Player) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.player = player
        self.message: discord.Message | None = None
        self._paused = False
        self._skip_in_progress = False
        self._lyrics_data: tuple[str, str, str] | None = None
        self._synced_lines: list[tuple[int, str]] | None = None
        self._lyrics_cooldowns: dict[int, float] = {}
        self._last_lyrics_msg_id: int | None = None
        self._lyrics_lock = asyncio.Lock()
        self.has_card: bool = False
        self.track_text: str = ""

        # Explicit button attributes (callable for legacy test callbacks)
        self.prev_btn = CallableButton(self._on_prev_click, label="«", style=discord.ButtonStyle.secondary)
        self.pause_btn = CallableButton(self._on_pause_click, label="‖", style=discord.ButtonStyle.secondary)
        self.next_btn = CallableButton(self._on_next_click, label="»", style=discord.ButtonStyle.secondary)

        current_mode = getattr(getattr(player, "queue", None), "mode", None)
        self.loop_btn = CallableButton(
            self._on_loop_click, label=_loop_label(current_mode), style=discord.ButtonStyle.secondary
        )

        self.lyrics_btn = CallableButton(
            self._on_lyrics_click,
            label="♪",
            style=discord.ButtonStyle.secondary,
            disabled=True,
        )

        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        guild = getattr(self.player, "guild", None)
        guild_id = guild.id if guild else None

        current = getattr(self.player, "current", None)
        if self.track_text:
            desc = self.track_text
        elif current:
            title = _safe_link_label(getattr(current, "title", "track"))
            uri = getattr(current, "uri", "")
            author = _safe_link_label(getattr(current, "author", "artist"), max_len=50)
            if uri:
                desc = f"-# **[{title}]({uri})** by {author}"
            else:
                desc = f"-# **{title}** by {author}"
        else:
            desc = "-# now playing"

        # Update button states
        self.pause_btn.label = "▷" if self._paused else "‖"
        mode = getattr(getattr(self.player, "queue", None), "mode", None)
        self.loop_btn.label = _loop_label(mode)

        items: list[ui.Item] = [
            ui.TextDisplay(desc),
        ]
        if self.has_card:
            items.append(ui.MediaGallery(discord.MediaGalleryItem(media="attachment://neixomusiccard.png")))

        items.append(ui.ActionRow(self.prev_btn, self.pause_btn, self.next_btn, self.loop_btn, self.lyrics_btn))
        self.add_item(panel(guild_id, *items))

    async def _validate_vc_member(self, interaction: discord.Interaction) -> bool:
        voice = getattr(interaction.user, "voice", None)
        user_channel = getattr(voice, "channel", None)
        player_channel = getattr(self.player, "channel", None)
        if not user_channel or not player_channel or user_channel != player_channel:
            await interaction.response.send_message("-# you must be in the voice channel to use this", ephemeral=True)
            return False
        return True

    async def _on_prev_click(self, interaction: discord.Interaction) -> None:
        if not await self._validate_vc_member(interaction):
            return

        channel = getattr(self.player, "channel", None)
        listeners = [m for m in getattr(channel, "members", []) if not m.bot] if channel else []
        is_requester = bool(self.player.current and getattr(self.player.current, "requester_id", None) == interaction.user.id)
        perms = getattr(interaction.user, "guild_permissions", None)
        is_staff = bool(perms and (perms.manage_guild or perms.administrator))
        if len(listeners) > 1 and not (is_requester or is_staff):
            return await interaction.response.send_message(
                "-# only the requester or staff can rewind with others in vc", ephemeral=True
            )

        await interaction.response.defer()
        if self._skip_in_progress:
            return
        self._skip_in_progress = True
        try:
            player = self.player
            if not player or not player.current:
                return
            pos = getattr(player, "position", 0) or 0
            try:
                position_s = int(pos) // 1000
            except Exception:
                position_s = 0
            history = self.cog._history.get(player.guild.id)

            if position_s >= 10 or not history:
                await player.seek(0)
                return

            prev_track = history[-1]
            history.pop()

            if player.current:
                player.queue.put_at(0, player.current)

            self.cog._prev_pressed.add(player.guild.id)
            try:
                await player.play(prev_track)
            except Exception:
                self.cog._prev_pressed.discard(player.guild.id)
                history.append(prev_track)
                raise
        finally:
            self._skip_in_progress = False

    async def _on_pause_click(self, interaction: discord.Interaction) -> None:
        if not await self._validate_vc_member(interaction):
            return

        await interaction.response.defer()
        player = self.player
        channel = getattr(player, "channel", None)

        if player.paused:
            await player.pause(False)
            self._paused = False
            title = player.current.title if player.current else "playing"
            if channel is not None:
                await self.cog._update_vc_status(channel.id, f"{title} | Neixo")
        else:
            await player.pause(True)
            self._paused = True
            if channel is not None:
                await self.cog._update_vc_status(channel.id, "paused | Neixo")

        self.rebuild()
        await refresh(interaction, self)

    async def _on_next_click(self, interaction: discord.Interaction) -> None:
        if not await self._validate_vc_member(interaction):
            return

        if hasattr(self.cog, "_handle_skip_unified"):
            await self.cog._handle_skip_unified(interaction, self.player)
        else:
            await interaction.response.defer()
            await self.player.skip(force=True)

    async def _on_loop_click(self, interaction: discord.Interaction) -> None:
        if not await self._validate_vc_member(interaction):
            return

        queue = getattr(self.player, "queue", None)
        if not queue:
            return await interaction.response.send_message("-# player queue not available", ephemeral=True)

        mode_cycle = {
            wavelink.QueueMode.normal: wavelink.QueueMode.loop,
            wavelink.QueueMode.loop: wavelink.QueueMode.loop_all,
            wavelink.QueueMode.loop_all: wavelink.QueueMode.normal,
        }
        queue.mode = mode_cycle.get(queue.mode, wavelink.QueueMode.loop)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_lyrics_click(self, interaction: discord.Interaction) -> None:
        async with self._lyrics_lock:
            now = time.monotonic()
            stale = [uid for uid, ts in self._lyrics_cooldowns.items() if now - ts > 60]
            for uid in stale:
                del self._lyrics_cooldowns[uid]
            user_id = interaction.user.id
            last = self._lyrics_cooldowns.get(user_id, 0)
            if now - last < 10:
                await interaction.response.send_message("-# wait 10s before requesting lyrics again", ephemeral=True)
                return

            if not self._lyrics_data:
                await interaction.response.send_message("-# lyrics not available", ephemeral=True)
                return

            lyrics_data = self._lyrics_data
            synced_lines = self._synced_lines
            current_track = getattr(self.player, "current", None)

            if synced_lines and current_track:
                voice = getattr(interaction.user, "voice", None)
                user_channel = getattr(voice, "channel", None)
                player_channel = getattr(self.player, "channel", None)
                if not user_channel or not player_channel or user_channel != player_channel:
                    await interaction.response.send_message(
                        "-# you must be in the voice channel for live synced lyrics", ephemeral=True
                    )
                    return

            self._lyrics_cooldowns[user_id] = now
            last_msg_id = self._last_lyrics_msg_id
            self._last_lyrics_msg_id = None

        await interaction.response.defer()

        if last_msg_id:
            try:
                old_msg = await interaction.channel.fetch_message(last_msg_id)
                await old_msg.delete()
            except (discord.NotFound, discord.HTTPException):
                pass

        if synced_lines and current_track:
            guild_id = self.player.guild.id
            if guild_id in self.cog._live_tasks and not self.cog._live_tasks[guild_id].done():
                seek_to = max(0, int(self.player.position or 0) - 5000)
                try:
                    await self.player.seek(seek_to)
                except Exception:
                    pass
            await self.cog._start_live_lyrics(interaction.channel, self.player, synced_lines, current_track)
            return

        artist, title, lyrics = lyrics_data
        msg = await self.cog._send_lyrics_to_channel(interaction.channel, lyrics, artist, title, author_id=user_id)
        if msg is not None:
            async with self._lyrics_lock:
                self._last_lyrics_msg_id = msg.id

    async def deactivate(self) -> None:
        for item in self.walk_children():
            if hasattr(item, "disabled"):
                item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    async def on_timeout(self) -> None:
        for item in self.walk_children():
            if hasattr(item, "disabled"):
                item.disabled = True
        self._paused = False
        self._lyrics_data = None
        self._synced_lines = None
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        guild = getattr(self.player, "guild", None)
        if guild and getattr(self.cog, "_np_views", None) is not None:
            if self.cog._np_views.get(guild.id) is self:
                self.cog._np_views.pop(guild.id, None)
        self.stop()

# ─────────────────────────────────────────────────────────────
# SOUNDCLOUD RETRY VIEW
# ─────────────────────────────────────────────────────────────

class SCRetryView(OwnedLayoutView):
    def __init__(self, cog: Music, ctx, query: str) -> None:
        super().__init__(author_id=ctx.author.id, timeout=30)
        self.cog = cog
        self.ctx = ctx
        self.query = query
        self.prompt_text = "-# track couldn't be played on youtube · retry on soundcloud or bandcamp?"

        self.retry_btn = ui.Button(label="sc", style=discord.ButtonStyle.secondary)
        self.retry_btn.callback = self._on_retry
        self.bandcamp_btn = ui.Button(label="bc", style=discord.ButtonStyle.secondary)
        self.bandcamp_btn.callback = self._on_bandcamp

        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        guild_id = self.ctx.guild.id if self.ctx.guild else None
        self.add_item(
            panel(
                guild_id,
                ui.TextDisplay(self.prompt_text),
                ui.ActionRow(self.retry_btn, self.bandcamp_btn),
            )
        )

    async def _on_retry(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        await interaction.response.defer()
        player: wavelink.Player = cast(wavelink.Player, self.ctx.voice_client)
        if player is None or not getattr(player, "guild", None) or not getattr(player, "connected", True):
            await interaction.followup.send(embed=_err_embed("voice disconnected. try `.playsc <query>` again.", self.ctx), ephemeral=True)
            self.stop()
            return
        try:
            if hasattr(self.cog, "_yt_search_with_retry"):
                tracks = await self.cog._yt_search_with_retry(self.query, source="scsearch")
            else:
                tracks = await wavelink.Playable.search(self.query, source="scsearch")
        except Exception as e:
            log.warning("SC retry search failed: %s", e)
            tracks = []
        if not tracks:
            await interaction.followup.send(embed=_err_embed("soundcloud also came up empty.", self.ctx), ephemeral=True)
            self.stop()
            return
        if isinstance(tracks, wavelink.Playlist):
            from cogs.music_helpers import _is_track_allowed
            t = next((x for x in tracks.tracks if _is_track_allowed(x)[0]), None)
            if t is None:
                await interaction.followup.send(embed=_err_embed("soundcloud result filtered (too long/live).", self.ctx), ephemeral=True)
                self.stop()
                return
            track = t
        else:
            track = tracks[0]
            from cogs.music_helpers import _is_track_allowed
            ok, reason = _is_track_allowed(track)
            if not ok:
                await interaction.followup.send(embed=_err_embed(reason, self.ctx), ephemeral=True)
                self.stop()
                return
        try:
            track.requester_id = interaction.user.id
        except Exception:
            pass
        lock = self.cog._get_lock(player.guild.id) if hasattr(self.cog, "_get_lock") else None
        if lock is not None:
            async with lock:
                await player.queue.put_wait(track)
                if not player.playing:
                    try:
                        await player.play(player.queue.get())
                    except Exception as e:
                        log.warning("SC retry play failed: %s", e)
        else:
            await player.queue.put_wait(track)
            if not player.playing:
                try:
                    await player.play(player.queue.get())
                except Exception as e:
                    log.warning("SC retry play failed: %s", e)
        await interaction.followup.send(embed=_ok_embed(f"added **{_safe_link_label(track.title)}** via soundcloud.", self.ctx), ephemeral=True)
        self.stop()

    async def _on_bandcamp(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        await interaction.response.defer()
        player: wavelink.Player = cast(wavelink.Player, self.ctx.voice_client)
        if player is None or not getattr(player, "guild", None):
            await interaction.followup.send(
                embed=_err_embed("voice connection changed. try `.playbc <query>` again.", self.ctx),
                ephemeral=True,
            )
            self.stop()
            return
        tracks = await self.cog._resolve_bandcamp(self.query)
        if not tracks:
            await interaction.followup.send(
                embed=_err_embed("bandcamp also came up empty.", self.ctx),
                ephemeral=True,
            )
            self.stop()
            return
        try:
            await self.cog._queue_tracks(
                self.ctx,
                player,
                tracks,
                source_label="Bandcamp",
                send=interaction.followup.send,
            )
        except Exception:
            log.warning("Bandcamp retry button failed", exc_info=True)
            await interaction.followup.send(
                embed=_err_embed("bandcamp could not be queued. try again.", self.ctx),
                ephemeral=True,
            )
        self.stop()

# ─────────────────────────────────────────────────────────────
# LOOP SELECT VIEW
# ─────────────────────────────────────────────────────────────

class LoopSelect(Select):
    def __init__(self, player: wavelink.Player, author_id: int) -> None:
        self.player = player
        self.author_id = author_id
        options = [
            discord.SelectOption(label="track", description="loop the current track", value="loop"),
            discord.SelectOption(label="queue", description="loop the whole queue", value="loop_all"),
            discord.SelectOption(label="off", description="disable loop", value="normal"),
        ]
        super().__init__(placeholder="select loop mode", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        new_mode = getattr(wavelink.QueueMode, self.values[0])
        self.player.queue.mode = new_mode
        labels = {
            wavelink.QueueMode.loop: "looping **track**",
            wavelink.QueueMode.loop_all: "looping **queue**",
            wavelink.QueueMode.normal: "loop **disabled**",
        }
        status_msg = f"-# {Neixoemojis.get('check')} | {labels[new_mode]}"
        if hasattr(self.view, "status_text"):
            self.view.status_text = status_msg
            self.view.rebuild()
            await refresh(interaction, self.view)
        elif self.view is not None:
            if hasattr(self.view, "clear_items"):
                guild = getattr(self.player, "guild", None)
                guild_id = guild.id if guild else interaction.guild_id
                self.view.clear_items()
                self.view.add_item(panel(guild_id, ui.TextDisplay(status_msg)))
            await interaction.response.edit_message(view=self.view)

class LoopView(OwnedLayoutView):
    def __init__(self, player: wavelink.Player, author_id: int) -> None:
        super().__init__(author_id=author_id, timeout=60)
        self.player = player
        self.message: discord.Message | None = None
        current_mode = getattr(getattr(player, "queue", None), "mode", wavelink.QueueMode.normal)
        labels = {
            wavelink.QueueMode.loop: "looping **track**",
            wavelink.QueueMode.loop_all: "looping **queue**",
            wavelink.QueueMode.normal: "loop **disabled**",
        }
        self.status_text = f"-# {Neixoemojis.get('check')} | {labels.get(current_mode, 'unknown')}"
        self.select_menu = LoopSelect(player, author_id)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        guild = getattr(self.player, "guild", None)
        guild_id = guild.id if guild else None
        self.add_item(
            panel(
                guild_id,
                ui.TextDisplay(self.status_text),
                ui.ActionRow(self.select_menu),
            )
        )

# ─────────────────────────────────────────────────────────────
# SIMILAR TRACKS VIEW
# ─────────────────────────────────────────────────────────────

class SimilarMenu(Select):
    def __init__(self, tracks: list, player: wavelink.Player, author_id: int) -> None:
        self.player = player
        self.author_id = author_id
        self.tracks_map = {t["identifier"]: t for t in tracks}
        options = [discord.SelectOption(label=_safe_link_label(t["title"], 90), value=t["identifier"]) for t in tracks]
        super().__init__(placeholder="pick tracks to add to queue", max_values=min(7, len(tracks)), min_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        from cogs.music_helpers import _is_track_allowed

        sem = asyncio.Semaphore(3)

        async def _fetch_one(tid):
            info = self.tracks_map.get(tid)
            if not info:
                return None
            async with sem:
                results = None
                fallback_q = f"{info.get('artist', '')} {info.get('title', '')}".strip() or info.get("title", "")
                try:
                    # Prefer SoundCloud / text query fallback when YouTube URLs fail or are blocked
                    url = info.get("url") or ""
                    if url.startswith(("http://", "https://")) and "youtube.com" not in url and "youtu.be" not in url:
                        results = await wavelink.Playable.search(url, source=None)
                except Exception as e:
                    log.debug("SimilarMenu direct search error: %s", e)
                if not results and fallback_q:
                    for src in ("scsearch", "ytmsearch", "ytsearch"):
                        try:
                            results = await wavelink.Playable.search(fallback_q, source=src)
                            if results:
                                break
                        except Exception as e:
                            log.debug("SimilarMenu %s search error: %s", src, e)
                if not results and info.get("url"):
                    try:
                        results = await wavelink.Playable.search(info["url"], source=None)
                    except Exception as e:
                        log.warning("SimilarMenu fallback URL search error: %s", e)
                if not results:
                    return None
                track = results[0] if isinstance(results, list) else results
                if isinstance(track, wavelink.Playlist):
                    track = next((x for x in track.tracks if _is_track_allowed(x)[0]), None)
                    if track is None:
                        return None
                ok, _ = _is_track_allowed(track)
                if not ok:
                    return None
                try:
                    track.requester_id = interaction.user.id
                except Exception:
                    pass
                await self.player.queue.put_wait(track)
                return _safe_link_label(info["title"], 80)

        results = await asyncio.gather(*[_fetch_one(tid) for tid in self.values])
        added = [r for r in results if r]
        await interaction.followup.send(
            embed=_ok_embed(f"added {len(added)} track(s):\n" + "\n".join(f"- {t}" for t in added), interaction),
            ephemeral=True,
        )
        if self.view:
            self.view.stop()


class SimilarView(OwnedLayoutView):
    def __init__(self, tracks: list, player: wavelink.Player, author_id: int) -> None:
        super().__init__(author_id=author_id, timeout=60)
        self.player = player
        self.tracks = tracks
        lines = [f"{Neixoemojis.get('cd')} | pick tracks to add to queue.", ""]
        for i, t in enumerate(tracks, 1):
            label = _safe_link_label(t.get("title", "track"), 70)
            url = str(t.get("url") or "").replace(")", "")
            line = f"-# {i}. [{label}]({url})" if url.startswith(("http://", "https://")) else f"-# {i}. {label}"
            if sum(len(x) + 1 for x in lines) + len(line) > 3800:
                break
            lines.append(line)
        self.desc_text = "\n".join(lines)
        self.menu = SimilarMenu(tracks, player, author_id)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        guild = getattr(self.player, "guild", None)
        guild_id = guild.id if guild else None
        self.add_item(
            panel(
                guild_id,
                ui.TextDisplay(self.desc_text),
                ui.ActionRow(self.menu),
            )
        )

# ─────────────────────────────────────────────────────────────
# QUEUE PAGINATOR VIEW
# ─────────────────────────────────────────────────────────────

class QueueView(OwnedLayoutView):
    def __init__(self, ctx, player: wavelink.Player) -> None:
        super().__init__(author_id=ctx.author.id, timeout=60)
        self.ctx = ctx
        self.player = player
        self.page = 0
        self.per_page = 10
        self.message: discord.Message | None = None

        self.prev_button = ui.Button(label="‹", style=discord.ButtonStyle.secondary)
        self.prev_button.callback = self._on_prev
        self.page_button = ui.Button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
        self.next_button = ui.Button(label="›", style=discord.ButtonStyle.secondary)
        self.next_button.callback = self._on_next

        self._sync_queue()
        self.rebuild()

    def _sync_queue(self) -> None:
        q = getattr(self.player, "queue", None)
        if q is not None:
            try:
                self.queue = list(q)
            except TypeError:
                self.queue = []
        else:
            self.queue = []
        self.total_pages = max(1, (len(self.queue) + self.per_page - 1) // self.per_page)
        if self.page >= self.total_pages:
            self.page = max(0, self.total_pages - 1)

    def _build_queue_text(self) -> str:
        current = getattr(self.player, "current", None)
        if current:
            cur_title = _safe_link_label(getattr(current, "title", "track"), 80)
            cur_uri = getattr(current, "uri", None)
            np_text = f"**now playing**: [{cur_title}]({cur_uri})" if cur_uri else f"**now playing**: {cur_title}"
        else:
            np_text = "**now playing**: nothing playing"
        try:
            total_ms = sum(t.length for t in self.queue)
            mode = getattr(getattr(self.player, "queue", None), "mode", None)
            loop_mode = {
                wavelink.QueueMode.loop: "track",
                wavelink.QueueMode.loop_all: "queue",
                wavelink.QueueMode.normal: "off",
            }.get(mode, "off")
        except Exception:
            total_ms = 0
            loop_mode = "unknown"

        start = self.page * self.per_page
        chunk = self.queue[start : start + self.per_page]
        lines = [np_text, ""]
        if chunk:
            for i, t in enumerate(chunk, start=start + 1):
                t_title = _safe_link_label(getattr(t, "title", "track"), 80)
                t_uri = getattr(t, "uri", None)
                line = f"{i}. [{t_title}]({t_uri})" if t_uri else f"{i}. {t_title}"
                if len("\n".join(lines)) + len(line) > 1800:
                    lines.append("…and more.")
                    break
                lines.append(line)
        else:
            lines.append("queue is empty.")

        lines.append("")
        lines.append(f"-# page {self.page + 1}/{self.total_pages} | total: {_fmt_time(total_ms)} | loop: {loop_mode}")
        return "\n".join(lines)

    def rebuild(self) -> None:
        self.clear_items()
        self._sync_queue()
        self.page_button.label = f"{self.page + 1}/{self.total_pages}"
        self.prev_button.disabled = self.page == 0 or self.total_pages <= 1
        self.next_button.disabled = self.page >= self.total_pages - 1 or self.total_pages <= 1

        guild_id = self.ctx.guild.id if self.ctx.guild else None
        body_text = self._build_queue_text()

        self.add_item(
            panel(
                guild_id,
                title_row("**music queue**"),
                sep(),
                ui.TextDisplay(body_text),
                sep(),
                ui.ActionRow(self.prev_button, self.page_button, self.next_button),
            )
        )

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self._sync_queue()
        self.page = max(0, self.page - 1)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self._sync_queue()
        self.page = min(self.total_pages - 1, self.page + 1)
        self.rebuild()
        await refresh(interaction, self)

# ─────────────────────────────────────────────────────────────
# LYRICS PAGINATION VIEW
# ─────────────────────────────────────────────────────────────

class LyricsPaginationView(OwnedLayoutView):
    def __init__(self, author_id: int, pages: list, *, title: str, artist: str, guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=300)
        self.pages = pages or [["no lyrics found."]]
        self.title = title
        self.artist = artist
        self.guild_id = guild_id
        self.current_page = 0
        self.message: discord.Message | None = None

        self.prev_button = ui.Button(label="‹", style=discord.ButtonStyle.secondary)
        self.prev_button.callback = self._on_prev
        self.page_button = ui.Button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
        self.next_button = ui.Button(label="›", style=discord.ButtonStyle.secondary)
        self.next_button.callback = self._on_next
        self.delete_button = ui.Button(label="x", style=discord.ButtonStyle.secondary)
        self.delete_button.callback = self._on_delete

        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        total_p = max(1, len(self.pages))
        self.page_button.label = f"{self.current_page + 1}/{total_p}"
        self.prev_button.disabled = self.current_page == 0 or total_p <= 1
        self.next_button.disabled = self.current_page >= total_p - 1 or total_p <= 1

        current_lines = self.pages[self.current_page] if self.current_page < len(self.pages) else []
        body_text = ("\n".join(current_lines) if current_lines else "-# no lyrics text")[:3850]
        safe_title = _safe_link_label(self.title.lower(), 80)

        self.add_item(
            panel(
                self.guild_id,
                title_row(f"**lyrics for {safe_title}**"),
                sep(),
                ui.TextDisplay(body_text),
                sep(),
                ui.ActionRow(self.prev_button, self.page_button, self.next_button, self.delete_button),
            )
        )

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.current_page = max(0, self.current_page - 1)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        self.current_page = min(len(self.pages) - 1, self.current_page + 1)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_delete(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        try:
            await interaction.response.defer()
        except discord.HTTPException:
            pass
        if self.message:
            try:
                await self.message.delete()
            except (discord.NotFound, discord.HTTPException):
                pass
        self.stop()

# ─────────────────────────────────────────────────────────────
# GENRE VIEW
# ─────────────────────────────────────────────────────────────

class GenreSelect(Select):
    def __init__(self, cog: Music, ctx) -> None:
        self.cog = cog
        self.ctx = ctx
        options = [
            discord.SelectOption(label="phonk", value="phonk", description="dark trap phonk hits"),
            discord.SelectOption(label="hindi romantic", value="hindi_romantic", description="love & feels"),
            discord.SelectOption(label="hindi sad", value="hindi_sad", description="breakup & sad vibes"),
            discord.SelectOption(label="english", value="english", description="top english picks"),
            discord.SelectOption(label="viral", value="viral", description="internet trending songs"),
        ]
        super().__init__(placeholder="choose a genre", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.ctx.author.id:
            return await interaction.response.send_message("-# not your prompt.", ephemeral=True)
        genre = self.values[0]
        playlist_id = GENRE_MAP.get(genre)
        if not playlist_id:
            return await interaction.response.send_message("-# invalid genre.", ephemeral=True)
        await interaction.response.defer()
        player: wavelink.Player = self.ctx.voice_client
        if player is None or not getattr(player, "guild", None):
            return await interaction.followup.send("-# voice disconnected.", ephemeral=True)
        try:
            names = await _spotify.get_playlist_tracks(playlist_id)
        except Exception as e:
            log.warning("Spotify genre fetch error: %s", e)
            return await interaction.followup.send("-# couldn't reach spotify api.")
        if not names:
            return await interaction.followup.send("-# no tracks found on spotify.")
        names = names[:10]
        from cogs.music_helpers import _is_track_allowed
        sem = asyncio.Semaphore(3)

        async def _resolve(name):
            async with sem:
                try:
                    results = await self.cog._search_with_fallback(name)
                    if results:
                        track = results[0] if isinstance(results, list) else results
                        if isinstance(track, wavelink.Playlist):
                            track = next((x for x in track.tracks if x and _is_track_allowed(x)[0]), None)
                        if track and _is_track_allowed(track)[0]:
                            try:
                                track.requester_id = interaction.user.id
                            except Exception:
                                pass
                            await player.queue.put_wait(track)
                            return 1
                except Exception as e:
                    log.warning("GenreSelect search error for %r: %s", name, e)
                return 0

        results = await asyncio.gather(*[_resolve(n) for n in names])
        added = sum(results)
        lock = self.cog._get_lock(player.guild.id) if hasattr(self.cog, "_get_lock") else None
        if lock is not None:
            async with lock:
                if not player.playing and not player.queue.is_empty:
                    await player.play(player.queue.get())
        elif not player.playing and not player.queue.is_empty:
            await player.play(player.queue.get())
        await interaction.followup.send(
            embed=_ok_embed(f"added **{added}** {genre.replace('_', ' ')} tracks to the queue.", interaction)
        )

class GenreView(OwnedLayoutView):
    def __init__(self, cog: Music, ctx) -> None:
        super().__init__(author_id=ctx.author.id, timeout=60)
        self.cog = cog
        self.ctx = ctx
        self.select_menu = GenreSelect(cog, ctx)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        guild_id = self.ctx.guild.id if self.ctx.guild else None
        self.add_item(
            panel(
                guild_id,
                ui.TextDisplay(f"-# {Neixoemojis.get('rightarrow')} | pick a genre to load tracks."),
                ui.ActionRow(self.select_menu),
            )
        )
