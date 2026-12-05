import asyncio
import logging
import re

import discord
from discord.ext import commands

from cogs.music_helpers import MAX_TRACK_DURATION_MS, _is_track_allowed
from utils import (
    delete_playlist,
    help_meta,
    is_owner_or_creator,
    list_playlists,
    load_playlist,
    save_playlist,
)
from v2ui import (
    PaginatorLayoutView,
    send_panel,
)

logger = logging.getLogger(__name__)
MAX_PLAYLISTS_PER_USER = 25
MAX_TRACKS_PER_PLAYLIST = 100


async def _safe_react(message: discord.Message, emoji: str) -> bool:
    try:
        await message.add_reaction(emoji)
        return True
    except Exception:
        return False


def _validate_playlist_name(name: str) -> tuple[bool, str]:
    if not name or not name.strip():
        return False, "name cannot be empty."
    name = name.strip()
    if not (1 <= len(name) <= 32):
        return False, "name must be 1-32 characters."
    if not re.match(r'^[\w\- ]+$', name):
        return False, "name may only contain letters, numbers, spaces, underscores and hyphens."
    return True, name


def _sanitize_name(name: str) -> str:
    # escape markdown and mentions
    import discord.utils
    name = discord.utils.escape_markdown(name)
    name = name.replace("@", "@\u200b")
    return name


async def _load_and_queue_playlist(ctx, player, tracks, progress_msg=None):
    """Helper to load tracks concurrently with progress, deduplicated from Playlist.playlist/load."""
    import wavelink
    added = 0
    failed = 0
    sem = asyncio.Semaphore(5)
    total = len(tracks)
    music_cog = ctx.bot.get_cog("Music") if getattr(ctx, "bot", None) else None

    async def _search_one(q):
        async with sem:
            results = None
            try:
                if music_cog and hasattr(music_cog, "_search_with_fallback"):
                    results = await music_cog._search_with_fallback(q)
                else:
                    q_s = (q or "").strip()
                    is_url = q_s.startswith(("http://", "https://"))
                    has_prefix = ":" in q_s and q_s.split(":", 1)[0].lower() in {
                        "ytsearch", "ytmsearch", "scsearch", "spsearch", "amsearch", "dzsearch"
                    }
                    if is_url or has_prefix:
                        results = await wavelink.Playable.search(q_s, source=None)
                    else:
                        for src in ("scsearch", "ytmsearch", "ytsearch"):
                            try:
                                results = await wavelink.Playable.search(q_s, source=src)
                                if results:
                                    break
                            except Exception:
                                continue
            except Exception as e:
                logger.warning("playlist search failed for %s: %s", q, e)
                return None
            if not results:
                return None
            t = results[0] if isinstance(results, list) else results
            if isinstance(t, wavelink.Playlist):
                t = next((x for x in t.tracks if x.length and x.length <= MAX_TRACK_DURATION_MS), None)
                if t is None:
                    return None
            ok, _ = _is_track_allowed(t)
            if ok and getattr(ctx, "author", None):
                try:
                    t.requester_id = ctx.author.id
                except Exception:
                    pass
            return t if ok else None

    for start in range(0, total, 20):
        chunk = tracks[start:start + 20]
        results = await asyncio.gather(*[_search_one(q) for q in chunk])
        for t in results:
            if t is None:
                failed += 1
                continue
            try:
                await player.queue.put_wait(t)
                added += 1
            except Exception:
                failed += 1
        if progress_msg and start + 20 < total:
            try:
                await progress_msg.edit(content=f"-# loading... {added}/{total} tracks queued")
            except Exception:
                pass
    return added, failed


COG_META = {
    "category": "music",
    "commands": ["playlist"],
    "owner": False,
}


class Playlists(commands.Cog):
    """Music playlist management system."""

    def __init__(self, bot):
        self.bot = bot
        self._save_locks: dict[int, asyncio.Lock] = {}

    def _get_save_lock(self, user_id: int) -> asyncio.Lock:
        if len(self._save_locks) > 500:
            self._save_locks = {uid: lk for uid, lk in self._save_locks.items() if lk.locked()}
        return self._save_locks.setdefault(user_id, asyncio.Lock())

    async def _connect_for_playlist(self, ctx):
        import wavelink
        music_cog = self.bot.get_cog("Music")
        if music_cog and hasattr(music_cog, "_check_vc") and hasattr(music_cog, "_connect_player"):
            if not await music_cog._check_vc(ctx):
                return None
            return await music_cog._connect_player(ctx)
        player = ctx.voice_client
        if player is not None and isinstance(player, wavelink.Player):
            return player
        if not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.send("-# you need to be in a voice channel.")
            return None
        channel = ctx.author.voice.channel
        me = ctx.guild.me or (ctx.guild.get_member(self.bot.user.id) if self.bot.user else None)
        if me is not None:
            perms = channel.permissions_for(me)
            if not perms.view_channel or not perms.connect or not perms.speak:
                await ctx.send("-# missing connect or speak perms in your vc.")
                return None
        try:
            existing_vc = ctx.guild.voice_client if ctx.guild else None
            if existing_vc is not None and not isinstance(existing_vc, wavelink.Player):
                try:
                    await existing_vc.disconnect(force=True)
                except Exception:
                    pass
            player = await channel.connect(cls=wavelink.Player, self_deaf=True)
            player.autoplay = wavelink.AutoPlayMode.disabled
            if not hasattr(player, "home"):
                player.home = ctx.channel
            return player
        except Exception as e:
            logger.warning("playlist vc connect failed: %s", e)
            await ctx.send("-# failed to connect to voice channel.")
            return None

    async def _enqueue_playlist_tracks(self, ctx, safe_name: str, tracks: list[str], *, label_prefix: str = "") -> None:
        player = await self._connect_for_playlist(ctx)
        if not player:
            return
        progress = await ctx.send(
            f"-# loading {safe_name} ({len(tracks)} tracks)...",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        added, failed = await _load_and_queue_playlist(ctx, player, tracks, progress_msg=progress)
        if added == 0:
            try:
                await progress.edit(
                    content=f"-# couldn't add any tracks from {safe_name}.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                pass
            return
        try:
            await progress.edit(
                content=f"-# added {added}/{len(tracks)} tracks{label_prefix} to queue.{f' ({failed} failed)' if failed else ''}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            pass
        music_cog = self.bot.get_cog("Music")
        lock = music_cog._get_lock(player.guild.id) if (music_cog and hasattr(music_cog, "_get_lock") and getattr(player, "guild", None)) else None
        if lock is not None:
            async with lock:
                if not player.playing and not player.queue.is_empty:
                    try:
                        await player.play(player.queue.get())
                    except Exception as e:
                        logger.warning("failed to start playlist: %s", e)
        elif not player.playing and not player.queue.is_empty:
            try:
                await player.play(player.queue.get())
            except Exception as e:
                logger.warning("failed to start playlist: %s", e)

    async def cog_check(self, ctx):
        # read the flag at call time so .reload playlists picks up changes
        import cogs.music
        if cogs.music.MUSIC_LOCKED and not is_owner_or_creator(ctx):
            await ctx.send(
                "-# music is discontinued, sorry."
            )
            return False
        if ctx.guild is None:
            await ctx.send("-# servers only.")
            return False
        return True

    @commands.group(name="playlist", aliases=["pl"], invoke_without_command=True)
    @help_meta(
        section="Music",
        usage="`.playlist <name>`  ·  `.pl <name>`",
        desc="plays a saved playlist by name",
        examples=[".playlist chill", ".pl workout"],
        params=[
            {"name": "name", "type": "str", "required": False, "desc": "the name of the playlist to play"},
        ],
        note="playlists are per-user. see `.playlist list` for your saved playlists",
    )
    async def playlist(self, ctx, *, name: str = None):
        """Play a saved playlist or manage playlists."""
        if not name:
            playlists = await asyncio.to_thread(list_playlists, ctx.author.id)
            if not playlists:
                await ctx.send("-# you don't have any saved playlists.")
                return
            lines = [f"• `{_sanitize_name(p)}`" for p in sorted(playlists)]
            view = PaginatorLayoutView(
                author_id=ctx.author.id,
                items=lines,
                title="**your playlists**",
                per_page=10,
                guild_id=ctx.guild.id if ctx.guild else None,
            )
            await send_panel(ctx, view, allowed_mentions=discord.AllowedMentions.none())
        else:
            ok, canonical = _validate_playlist_name(name)
            if not ok:
                await ctx.send(f"-# {canonical}")
                return
            safe_name = _sanitize_name(canonical)
            tracks = await asyncio.to_thread(load_playlist, ctx.author.id, canonical)
            if tracks is None:
                await ctx.send(f"-# playlist '{safe_name}' not found.", allowed_mentions=discord.AllowedMentions.none())
                return
            if len(tracks) == 0:
                await ctx.send(f"-# playlist '{safe_name}' is empty.", allowed_mentions=discord.AllowedMentions.none())
                return
            await self._enqueue_playlist_tracks(ctx, safe_name, tracks)

    @playlist.command()
    @help_meta(
        section="Music",
        usage="`.playlist save <name>`",
        desc="saves the current music queue as a named playlist",
        examples=[".playlist save chill", ".playlist save workout"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "name for the new playlist"},
        ],
        note="saves the current queue. max 25 playlists per user, max 100 tracks per playlist",
    )
    async def save(self, ctx, *, name: str):
        """Save the current queue as a playlist."""
        ok, canonical = _validate_playlist_name(name)
        if not ok:
            await ctx.send(f"-# {canonical}")
            return
        safe_name = _sanitize_name(canonical)
        music_cog = self.bot.get_cog("Music")
        if not music_cog:
            await ctx.send("-# music is not available.")
            return
        player = ctx.voice_client
        if not player or (player.queue.is_empty and not getattr(player, 'current', None)):
            await ctx.send("-# queue is empty.")
            return
        tracks = []
        current = getattr(player, 'current', None)
        if current is not None:
            if hasattr(current, 'uri') and current.uri:
                tracks.append(current.uri)
            elif hasattr(current, 'title') and hasattr(current, 'author'):
                tracks.append(f"{current.author} - {current.title}")
            else:
                tracks.append(str(current))
        for track in player.queue:
            if hasattr(track, 'uri') and track.uri:
                tracks.append(track.uri)
            elif hasattr(track, 'title') and hasattr(track, 'author'):
                tracks.append(f"{track.author} - {track.title}")
            else:
                tracks.append(str(track))
        if not tracks:
            await ctx.send("-# queue is empty.")
            return
        if len(tracks) > MAX_TRACKS_PER_PLAYLIST:
            await ctx.send(f"-# playlist too large ({len(tracks)} tracks) — truncating to {MAX_TRACKS_PER_PLAYLIST}.")
            tracks = tracks[:MAX_TRACKS_PER_PLAYLIST]
        async with self._get_save_lock(ctx.author.id):
            existing = await asyncio.to_thread(list_playlists, ctx.author.id)
            if canonical.lower() not in [p.lower() for p in existing] and len(existing) >= MAX_PLAYLISTS_PER_USER:
                await ctx.send(f"-# you can only save up to {MAX_PLAYLISTS_PER_USER} playlists.")
                return
            await asyncio.to_thread(save_playlist, ctx.author.id, canonical, tracks)
        if not await _safe_react(ctx.message, "<:pinklotus:1263556545686405170>"):
            await ctx.send(f"-# saved {len(tracks)} tracks to `{safe_name}`.", allowed_mentions=discord.AllowedMentions.none())

    @playlist.command()
    @help_meta(
        section="Music",
        usage="`.playlist load <name>`",
        desc="loads a saved playlist into the queue",
        examples=[".playlist load chill"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "name of the playlist to load"},
        ],
        note="appends playlist tracks to the current queue",
    )
    async def load(self, ctx, *, name: str):
        ok, canonical = _validate_playlist_name(name)
        if not ok:
            await ctx.send(f"-# {canonical}")
            return
        safe_name = _sanitize_name(canonical)
        tracks = await asyncio.to_thread(load_playlist, ctx.author.id, canonical)
        if tracks is None:
            await ctx.send(f"-# playlist '{safe_name}' not found.", allowed_mentions=discord.AllowedMentions.none())
            return
        if len(tracks) == 0:
            await ctx.send(f"-# playlist '{safe_name}' is empty.", allowed_mentions=discord.AllowedMentions.none())
            return
        await self._enqueue_playlist_tracks(ctx, safe_name, tracks, label_prefix=f" from {safe_name}")

    @playlist.command(aliases=["del"])
    @help_meta(
        section="Music",
        usage="`.playlist delete <name>`",
        desc="deletes a saved playlist",
        examples=[".playlist delete chill"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "name of the playlist to delete"},
        ],
        note="cannot be undone",
    )
    async def delete(self, ctx, *, name: str):
        """Delete a saved playlist."""
        ok, canonical = _validate_playlist_name(name)
        if not ok:
            await ctx.send(f"-# {canonical}")
            return
        safe_name = _sanitize_name(canonical)
        deleted = await asyncio.to_thread(delete_playlist, ctx.author.id, canonical)
        if deleted:
            if not await _safe_react(ctx.message, "<:pinklotus:1263556545686405170>"):
                await ctx.send(f"-# deleted playlist `{safe_name}`.", allowed_mentions=discord.AllowedMentions.none())
        else:
            await ctx.send(f"-# playlist '{safe_name}' not found.", allowed_mentions=discord.AllowedMentions.none())

    @playlist.command(aliases=["ls"])
    @help_meta(
        section="Music",
        usage="`.playlist list`",
        desc="lists all your saved playlists",
        examples=[".playlist list"],
        params=[],
        note="shows playlist names",
    )
    async def list(self, ctx):
        """Show all your saved playlists."""
        playlists = await asyncio.to_thread(list_playlists, ctx.author.id)
        if not playlists:
            await ctx.send("-# you don't have any saved playlists.")
            return

        lines = [f"• `{_sanitize_name(p)}`" for p in sorted(playlists)]
        view = PaginatorLayoutView(
            author_id=ctx.author.id,
            items=lines,
            title="**your playlists**",
            per_page=10,
            guild_id=ctx.guild.id if ctx.guild else None,
        )
        await send_panel(ctx, view, allowed_mentions=discord.AllowedMentions.none())

    @playlist.command()
    @help_meta(
        section="Music",
        usage="`.playlist info <name>`",
        desc="shows tracks in a saved playlist",
        examples=[".playlist info chill"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "name of the playlist to inspect"},
        ],
        note="shows track list",
    )
    async def info(self, ctx, *, name: str):
        """Show details about a specific playlist."""
        ok, canonical = _validate_playlist_name(name)
        if not ok:
            await ctx.send(f"-# {canonical}")
            return
        safe_name = _sanitize_name(canonical)
        tracks = await asyncio.to_thread(load_playlist, ctx.author.id, canonical)
        if tracks is None:
            await ctx.send(f"-# playlist '{safe_name}' not found.", allowed_mentions=discord.AllowedMentions.none())
            return
        if len(tracks) == 0:
            await ctx.send(f"-# playlist '{safe_name}' is empty.", allowed_mentions=discord.AllowedMentions.none())
            return

        lines = [f"{i}. {_sanitize_name(str(t)[:60])}" for i, t in enumerate(tracks, 1)]
        view = PaginatorLayoutView(
            author_id=ctx.author.id,
            items=lines,
            title=f"**playlist: {safe_name}**",
            per_page=10,
            guild_id=ctx.guild.id if ctx.guild else None,
        )
        await send_panel(ctx, view, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Playlists(bot))
    logger.info("Loaded cogs.playlists")
