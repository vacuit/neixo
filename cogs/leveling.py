import asyncio
import io
import logging
import math
import time
from collections import OrderedDict
import aiohttp
from PIL import Image, ImageDraw, ImageFilter

import discord
from discord.ext import commands

from discord import ui
from v2ui import (
    OwnedLayoutView,
    action_button,
    edit_button,
    panel,
    refresh,
    send_panel,
    sep,
    setting_row,
    title_row,
    toggle_button,
)
from utils import (
    _db,
    add_voice_xp,
    add_xp,
    get_all_level_roles,
    get_embed_color,
    get_leaderboard,
    get_level_role,
    get_user_xp,
    help_meta,
    is_creator,
    is_owner_or_creator,
    safe_fetch_bytes,
    set_level_role,
)

logger = logging.getLogger(__name__)

COG_META = {
    "category": "leveling",
    "label": "Leveling",
    "desc": "XP, levels, and leaderboard system.",
}


def _has_level_manage_perms(member_or_user, guild: discord.Guild | None = None) -> bool:
    """True only for bot creator, guild owner, or members with administrator/manage_guild."""
    if member_or_user is None:
        return False
    uid = getattr(member_or_user, "id", None)
    if is_creator(uid):
        return True
    if guild is not None and uid == getattr(guild, "owner_id", None):
        return True
    perms = getattr(member_or_user, "guild_permissions", None)
    return bool(perms and (getattr(perms, "administrator", False) or getattr(perms, "manage_guild", False)))


class LevelingConfigView(OwnedLayoutView):
    def __init__(
        self,
        author_id: int,
        cog: "Leveling",
        guild: discord.Guild,
        *,
        notif_on: bool = True,
        roles: dict[int, str] | None = None,
    ):
        super().__init__(author_id=author_id, timeout=180)
        self.cog = cog
        self.guild = guild
        self.notif_on = notif_on
        self.roles = roles if roles is not None else {}
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        enabled = not self.cog.is_guild_disabled(self.guild.id)

        master_btn = toggle_button(enabled, self._on_toggle_leveling, text="on" if enabled else "off")
        top_row = title_row("**leveling system**", accessory=master_btn)

        notif_btn = toggle_button(self.notif_on, self._on_toggle_notify, text="on" if self.notif_on else "off")
        notif_row = setting_row(
            "**level-up notifications**",
            "posts a temporary card when a member levels up",
            accessory=notif_btn,
        )

        if self.roles:
            role_summary = "\n".join(f"level {lvl} → <@&{rid}>" for lvl, rid in sorted(self.roles.items()))
        else:
            role_summary = "-# none configured (use .levelrole <lvl> @role)"
        if len(role_summary) > 3800:
            role_summary = role_summary[:3790] + "\n-# ..."

        roles_section = ui.TextDisplay(f"**level roles**\n{role_summary}")

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            notif_row,
            sep(),
            roles_section,
        )
        self.add_item(container)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        if not _has_level_manage_perms(interaction.user, self.guild):
            await interaction.response.send_message(
                "-# administrator or manage server permission required.",
                ephemeral=True,
            )
            return False
        return True

    async def _on_toggle_leveling(self, interaction: discord.Interaction):
        if not _has_level_manage_perms(interaction.user, self.guild):
            return await interaction.response.send_message(
                "-# administrator or manage server permission required.",
                ephemeral=True,
            )
        currently_disabled = self.cog.is_guild_disabled(self.guild.id)
        await self.cog.set_guild_disabled(self.guild.id, not currently_disabled)
        self.notif_on = await self.cog.get_guild_notifications_enabled(self.guild.id)
        self.roles = await asyncio.to_thread(get_all_level_roles, self.guild.id)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_toggle_notify(self, interaction: discord.Interaction):
        if not _has_level_manage_perms(interaction.user, self.guild):
            return await interaction.response.send_message(
                "-# administrator or manage server permission required.",
                ephemeral=True,
            )
        cur = await self.cog.get_guild_notifications_enabled(self.guild.id)
        new_val = not cur
        await self.cog.set_guild_notifications_enabled(self.guild.id, new_val)
        self.notif_on = new_val
        self.roles = await asyncio.to_thread(get_all_level_roles, self.guild.id)
        self.rebuild()
        await refresh(interaction, self)


class Leveling(commands.Cog):
    """XP, leveling, and leaderboard system."""

    _XP_FLUSH_INTERVAL = 12.0
    _MAX_XP_CACHE = 5000

    def __init__(self, bot):
        self.bot = bot
        self.xp_cooldowns = {}  # Simple cooldown tracking
        self._disabled_guilds: set[str] = set()
        self._guild_notify_cache: dict[str, bool] = {}
        self._user_notify_cache: dict[tuple[str, str], bool] = {}
        self._xp_buffer: dict[tuple[str, str], dict[str, int]] = {}
        self._xp_state_cache: OrderedDict[tuple[str, str], list[int]] = OrderedDict()
        self._voice_join_times: dict[tuple[int, int], float] = {}
        self._backfill_task: asyncio.Task | None = None
        self._flush_task: asyncio.Task | None = None
        self._db_lock = asyncio.Lock()
        self._buffer_lock = asyncio.Lock()
        self._flush_lock = asyncio.Lock()
        self._http_session: aiohttp.ClientSession | None = None

    @property
    def _leveling_disabled(self) -> bool:
        """Backwards compatibility helper."""
        return "__global__" in self._disabled_guilds

    @_leveling_disabled.setter
    def _leveling_disabled(self, val: bool) -> None:
        if val:
            self._disabled_guilds.add("__global__")
        else:
            self._disabled_guilds.discard("__global__")

    def is_guild_disabled(self, guild_id: int | str | None) -> bool:
        if guild_id is None:
            return True
        return "__global__" in self._disabled_guilds or str(guild_id) in self._disabled_guilds

    def _is_enabled(self, guild_id: int | str | None) -> bool:
        return not self.is_guild_disabled(guild_id)

    @staticmethod
    def _init_db_sync() -> tuple[set[str], dict[str, bool], dict[tuple[str, str], bool]]:
        with _db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS leveling_settings (
                    guild_id TEXT PRIMARY KEY,
                    notifications_enabled INTEGER DEFAULT 1,
                    disabled INTEGER DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS leveling_user_prefs (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    notifications_enabled INTEGER DEFAULT 1,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(leveling_settings)").fetchall()]
            if "disabled" not in cols:
                conn.execute("ALTER TABLE leveling_settings ADD COLUMN disabled INTEGER DEFAULT 0")
                conn.commit()
            rows = conn.execute(
                "SELECT guild_id, notifications_enabled, disabled FROM leveling_settings"
            ).fetchall()
            disabled_guilds = {str(r[0]) for r in rows if r[2]}
            guild_notify = {
                str(r[0]): (bool(r[1]) if r[1] is not None else True)
                for r in rows
            }
            urows = conn.execute(
                "SELECT guild_id, user_id, notifications_enabled FROM leveling_user_prefs"
            ).fetchall()
            user_notify = {
                (str(r[0]), str(r[1])): (bool(r[2]) if r[2] is not None else True)
                for r in urows
            }
            return disabled_guilds, guild_notify, user_notify

    @staticmethod
    def _flush_xp_batch_sync(batch: list[tuple[str, str, int, int, int]]) -> None:
        if not batch:
            return
        with _db() as conn:
            for gid, uid, d_xp, d_msgs, d_voice in batch:
                row = conn.execute(
                    "SELECT xp, level, messages, voice_minutes FROM user_xp WHERE user_id = ? AND guild_id = ?",
                    (uid, gid),
                ).fetchone()
                if row:
                    cur_xp, _, cur_msgs, cur_voice = row
                    new_xp = cur_xp + max(0, d_xp)
                    new_msgs = cur_msgs + d_msgs
                    new_voice = cur_voice + d_voice
                else:
                    new_xp = max(0, d_xp)
                    new_msgs = d_msgs
                    new_voice = d_voice
                new_level = int(math.sqrt(new_xp / 100)) if new_xp > 0 else 0
                conn.execute(
                    "INSERT INTO user_xp (user_id, guild_id, xp, level, messages, voice_minutes) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(user_id, guild_id) DO UPDATE SET "
                    "xp = excluded.xp, level = excluded.level, messages = excluded.messages, voice_minutes = excluded.voice_minutes",
                    (uid, gid, new_xp, new_level, new_msgs, new_voice),
                )

    @staticmethod
    def _set_guild_disabled_sync(guild_id: str, disabled: int) -> None:
        with _db() as conn:
            conn.execute(
                "INSERT INTO leveling_settings (guild_id, disabled) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET disabled = ?",
                (guild_id, disabled, disabled),
            )

    @staticmethod
    def _get_guild_notify_sync(guild_id: str) -> bool:
        with _db() as conn:
            row = conn.execute(
                "SELECT notifications_enabled FROM leveling_settings WHERE guild_id = ?",
                (guild_id,),
            ).fetchone()
            return bool(row[0]) if row and row[0] is not None else True

    @staticmethod
    def _set_guild_notify_sync(guild_id: str, enabled: int) -> None:
        with _db() as conn:
            conn.execute(
                "INSERT INTO leveling_settings (guild_id, notifications_enabled) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET notifications_enabled = ?",
                (guild_id, enabled, enabled),
            )

    @staticmethod
    def _get_user_notify_sync(guild_id: str, user_id: str) -> bool:
        with _db() as conn:
            row = conn.execute(
                "SELECT notifications_enabled FROM leveling_user_prefs WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
            return bool(row[0]) if row and row[0] is not None else True

    @staticmethod
    def _set_user_notify_sync(guild_id: str, user_id: str, enabled: int) -> None:
        with _db() as conn:
            conn.execute(
                "INSERT INTO leveling_user_prefs (guild_id, user_id, notifications_enabled) VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id, user_id) DO UPDATE SET notifications_enabled = ?",
                (guild_id, user_id, enabled, enabled),
            )

    @staticmethod
    def _remove_level_role_sync(guild_id: str, level: int) -> bool:
        with _db() as conn:
            cursor = conn.execute(
                "DELETE FROM level_roles WHERE guild_id = ? AND level = ?",
                (guild_id, level),
            )
            return cursor.rowcount > 0

    async def _ensure_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
        return self._http_session

    async def set_guild_disabled(self, guild_id: int | str, disabled: bool) -> None:
        gid = str(guild_id)
        async with self._db_lock:
            await asyncio.to_thread(self._set_guild_disabled_sync, gid, 1 if disabled else 0)
            if disabled:
                self._disabled_guilds.add(gid)
            else:
                self._disabled_guilds.discard(gid)

    async def get_guild_notifications_enabled(self, guild_id: int | str) -> bool:
        gid = str(guild_id)
        if gid in self._guild_notify_cache:
            return self._guild_notify_cache[gid]
        val = await asyncio.to_thread(self._get_guild_notify_sync, gid)
        self._guild_notify_cache[gid] = val
        return val

    async def set_guild_notifications_enabled(self, guild_id: int | str, enabled: bool) -> None:
        gid = str(guild_id)
        async with self._db_lock:
            await asyncio.to_thread(self._set_guild_notify_sync, gid, 1 if enabled else 0)
            self._guild_notify_cache[gid] = enabled

    async def get_user_notifications_enabled(self, guild_id: int | str, user_id: int | str) -> bool:
        key = (str(guild_id), str(user_id))
        if key in self._user_notify_cache:
            return self._user_notify_cache[key]
        val = await asyncio.to_thread(self._get_user_notify_sync, key[0], key[1])
        if len(self._user_notify_cache) > 10000:
            self._user_notify_cache.clear()
        self._user_notify_cache[key] = val
        return val

    async def set_user_notifications_enabled(self, guild_id: int | str, user_id: int | str, enabled: bool) -> None:
        key = (str(guild_id), str(user_id))
        async with self._db_lock:
            await asyncio.to_thread(self._set_user_notify_sync, key[0], key[1], 1 if enabled else 0)
            if len(self._user_notify_cache) > 10000:
                self._user_notify_cache.clear()
            self._user_notify_cache[key] = enabled

    async def cog_load(self):
        """Initialize level-up notification settings and backfill level roles."""
        disabled, guild_notify, user_notify = await asyncio.to_thread(self._init_db_sync)
        self._disabled_guilds = disabled
        self._guild_notify_cache = guild_notify
        self._user_notify_cache = user_notify
        # Backfill level roles as a background task after ready instead of
        # blocking startup (large guilds would stall + spam role edits).
        self._backfill_task = asyncio.create_task(self._backfill_level_roles())
        self._flush_task = asyncio.create_task(self._xp_flush_loop())

    async def _xp_flush_loop(self) -> None:
        try:
            await self.bot.wait_until_ready()
            while True:
                await asyncio.sleep(self._XP_FLUSH_INTERVAL)
                try:
                    await self.flush_xp_buffer()
                except Exception as e:
                    logger.warning(f"xp buffer flush failed: {e}")
        except asyncio.CancelledError:
            raise

    async def flush_xp_buffer(self) -> int:
        async with self._flush_lock:
            async with self._buffer_lock:
                if not self._xp_buffer:
                    return 0
                snapshot = self._xp_buffer
                self._xp_buffer = {}
            batch = [
                (gid, uid, d["xp"], d["messages"], d["voice_minutes"])
                for (gid, uid), d in snapshot.items()
            ]
            try:
                await asyncio.to_thread(self._flush_xp_batch_sync, batch)
            except Exception:
                async with self._buffer_lock:
                    for key, d in snapshot.items():
                        cur = self._xp_buffer.setdefault(key, {"xp": 0, "messages": 0, "voice_minutes": 0})
                        cur["xp"] += d["xp"]
                        cur["messages"] += d["messages"]
                        cur["voice_minutes"] += d["voice_minutes"]
                raise
            async with self._buffer_lock:
                for key, d in snapshot.items():
                    if key in self._xp_state_cache:
                        base = self._xp_state_cache[key]
                        base[0] += d["xp"]
                        base[1] = int(math.sqrt(base[0] / 100)) if base[0] > 0 else 0
                        base[2] += d["messages"]
                        base[3] += d["voice_minutes"]
            return len(batch)

    async def _record_xp_buffered(
        self,
        user_id: int | str,
        guild_id: int | str,
        xp_amount: int = 10,
        messages: int = 1,
        voice_minutes: int = 0,
    ) -> dict:
        if xp_amount < 0:
            xp_amount = 0
        key = (str(guild_id), str(user_id))
        if key not in self._xp_state_cache:
            async with self._flush_lock:
                if key not in self._xp_state_cache:
                    db_row = await asyncio.to_thread(get_user_xp, user_id, guild_id)
                    if db_row:
                        base = [
                            int(db_row.get("xp", 0)),
                            int(db_row.get("level", 0)),
                            int(db_row.get("messages", 0)),
                            int(db_row.get("voice_minutes", 0)),
                        ]
                    else:
                        base = [0, 0, 0, 0]
                    async with self._buffer_lock:
                        self._xp_state_cache[key] = base
                        while len(self._xp_state_cache) > self._MAX_XP_CACHE:
                            self._xp_state_cache.popitem(last=False)

        async with self._buffer_lock:
            base = self._xp_state_cache[key]
            self._xp_state_cache.move_to_end(key)
            buf = self._xp_buffer.setdefault(key, {"xp": 0, "messages": 0, "voice_minutes": 0})
            old_xp = base[0] + buf["xp"]
            old_level = max(base[1], int(math.sqrt(old_xp / 100)) if old_xp > 0 else 0)
            buf["xp"] += xp_amount
            buf["messages"] += messages
            buf["voice_minutes"] += voice_minutes
            new_xp = base[0] + buf["xp"]
            new_level = int(math.sqrt(new_xp / 100)) if new_xp > 0 else 0
            new_msgs = base[2] + buf["messages"]
            new_voice = base[3] + buf["voice_minutes"]

        info = {
            "leveled_up": new_level > old_level,
            "xp": new_xp,
            "level": new_level,
            "messages": new_msgs,
            "voice_minutes": new_voice,
        }
        if info["leveled_up"]:
            info["old_level"] = old_level
            info["new_level"] = new_level
        return info

    async def _backfill_level_roles(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except Exception as e:
            logger.debug(f"level roles backfill wait_until_ready skipped: {e}")
            return
        for guild in self.bot.guilds:
            if self.is_guild_disabled(guild.id):
                continue
            try:
                level_roles = await asyncio.to_thread(get_all_level_roles, guild.id)
                if not level_roles:
                    continue
                if not guild.chunked:
                    try:
                        await guild.chunk(cache=True)
                    except Exception:
                        pass
                sem = asyncio.Semaphore(5)
                async def _maybe_add(member):
                    if member.bot:
                        return
                    data = await asyncio.to_thread(get_user_xp, member.id, guild.id)
                    if not data:
                        return
                    current_level = data["level"]
                    for level, role_id in sorted(level_roles.items()):
                        if current_level >= int(level):
                            try:
                                role = guild.get_role(int(role_id))
                                if role and role not in member.roles:
                                    async with sem:
                                        await member.add_roles(role, reason=f"Level role backfill (level {level})")
                                        await asyncio.sleep(0.3)
                            except Exception as e:
                                logger.warning(f"Failed to backfill level role: {e}")
                coros = [_maybe_add(m) for m in guild.members[:5000]]
                if coros:
                    await asyncio.gather(*coros, return_exceptions=True)
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"level role backfill failed for guild {guild.id}: {e}")

    async def cog_unload(self) -> None:
        if self._backfill_task and not self._backfill_task.done():
            self._backfill_task.cancel()
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
        try:
            await self.flush_xp_buffer()
        except Exception as e:
            logger.warning(f"failed to flush xp buffer on unload: {e}")
        if self._http_session and not self._http_session.closed:
            try:
                await self._http_session.close()
            except Exception:
                pass
            self._http_session = None

    async def cog_check(self, ctx):
        if ctx.guild is None:
            await ctx.send("-# this command only works in servers.")
            return False
        qname = ctx.command.qualified_name if ctx.command else ""
        if qname in ("disable", "enable", "disable level", "enable level") or qname.startswith("levelnotify"):
            return True
        if self.is_guild_disabled(ctx.guild.id):
            await ctx.send("-# leveling is disabled for this server. use `.enable level` to turn it on.")
            return False
        return True

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot or message.guild is None:
            return
        if self.is_guild_disabled(message.guild.id):
            return

        # Simple cooldown: 1 XP per minute per user
        now = time.time()
        user_key = f"{message.author.id}:{message.guild.id}"

        if user_key in self.xp_cooldowns:
            if now - self.xp_cooldowns[user_key] < 60:
                return

        self.xp_cooldowns[user_key] = now

        # Periodic cleanup - O(1) amortized: prune oldest 500 if over 5000
        if len(self.xp_cooldowns) > 5000:
            for _ in range(500):
                try:
                    k = next(iter(self.xp_cooldowns))
                    del self.xp_cooldowns[k]
                except StopIteration:
                    break
        elif len(self.xp_cooldowns) > 1000 and int(now) % 20 == 0:
            cutoff = now - 60
            for k, t in list(self.xp_cooldowns.items())[:50]:
                if t < cutoff:
                    self.xp_cooldowns.pop(k, None)

        # Accumulate XP in RAM and flush periodically
        result = await self._record_xp_buffered(message.author.id, message.guild.id, 10, messages=1)

        if result["leveled_up"]:
            await self.handle_level_up(message, result)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot or member.guild is None:
            return
        guild_id = member.guild.id
        key = (guild_id, member.id)

        if not self._is_enabled(guild_id):
            self._voice_join_times.pop(key, None)
            return

        # User joins a voice channel
        if before.channel is None and after.channel is not None:
            self._voice_join_times[key] = time.time()
        # User leaves a voice channel
        elif before.channel is not None and after.channel is None:
            join_time = self._voice_join_times.pop(key, None)
            if join_time:
                duration_minutes = int((time.time() - join_time) / 60)
                if duration_minutes >= 1:
                    result = await self._record_xp_buffered(
                        member.id, guild_id, xp_amount=duration_minutes * 5, messages=0, voice_minutes=duration_minutes
                    )
                    if result and result.get("leveled_up"):
                        await self.handle_level_up(member, result)

    async def handle_level_up(self, message, result):
        """Handle level up event - give role if configured."""
        guild = getattr(message, "guild", None)
        if not guild:
            return
        guild_id = guild.id
        new_level = result["new_level"]
        author = getattr(message, "author", message)

        # Check for level role off event loop
        role_id = await asyncio.to_thread(get_level_role, guild_id, new_level)
        if role_id:
            try:
                role = guild.get_role(int(role_id))
                if role and role not in author.roles:
                    await author.add_roles(role, reason=f"Level {new_level} reached")
            except Exception as e:
                logger.warning(f"Failed to give level role: {e}")

        guild_notifications_enabled = await self.get_guild_notifications_enabled(guild_id)
        user_notifications_enabled = await self.get_user_notifications_enabled(guild_id, author.id)

        channel = getattr(message, "channel", None)
        if guild_notifications_enabled and user_notifications_enabled and channel and hasattr(channel, "send"):
            # Send small level up message
            embed = discord.Embed(
                title="level up",
                description=f"{author.mention} → **level {new_level}**",
                color=discord.Color(get_embed_color(guild_id))
            )
            embed.set_thumbnail(url=author.display_avatar.url)
            await channel.send(embed=embed, delete_after=5)
    @commands.command(aliases=["lvl", "level", "xp"])
    @help_meta(
        section="Leveling",
        usage="`.rank [@user]`  ·  `.level [@user]`  ·  `.xp [@user]`",
        desc="checks your or another user's xp rank and level",
        examples=[".rank", ".level", ".xp @user"],
        params=[
            {"name": "user", "type": "discord.Member", "required": False, "desc": "The member to check. Defaults to yourself."},
        ],
        note="shows current level, xp progress, and server rank",
    )
    async def rank(self, ctx, member: discord.Member = None):
        """Check your or another user's rank and XP."""
        member = member or ctx.author
        await self.flush_xp_buffer()
        data = await asyncio.to_thread(get_user_xp, member.id, ctx.guild.id)

        if not data:
            return await ctx.send(f"-# {member.display_name} has no xp data yet.")

        # Calculate progress to next level
        current_level = data["level"]
        current_xp = data["xp"]
        xp_for_current = current_level ** 2 * 100
        xp_for_next = (current_level + 1) ** 2 * 100
        denom = max(1, xp_for_next - xp_for_current)
        progress = max(0.0, min(100.0, ((current_xp - xp_for_current) / denom) * 100))

        leaderboard = await asyncio.to_thread(get_leaderboard, ctx.guild.id, 100)
        rank_pos = next((i + 1 for i, entry in enumerate(leaderboard) if entry["user_id"] == str(member.id)), None)

        try:
            avatar_bytes = None
            try:
                session = await self._ensure_http_session()
                avatar_bytes = await safe_fetch_bytes(
                    str(member.display_avatar.url),
                    session=session,
                    max_bytes=8 * 1024 * 1024,
                    timeout=8,
                )
            except Exception:
                avatar_bytes = None
            buf = await asyncio.to_thread(
                _render_rank_card,
                avatar_bytes,
                member.display_name,
                current_level,
                current_xp,
                xp_for_next,
                progress,
                data.get("messages", 0),
                rank_pos,
                ctx.guild.name if ctx.guild else "",
            )
            await ctx.send(file=discord.File(fp=buf, filename="rank.png"))
        except Exception as e:
            logger.warning("rank card render failed: %s", e)
            await ctx.send(f"-# **{member.display_name}** · level {current_level} · {current_xp:,} xp · {data.get('messages', 0):,} msgs")

    @commands.command(name="levelleaderboard", aliases=["llb", "xpleaderboard"])
    @help_meta(
        section="Leveling",
        usage="`.llb [top]`",
        desc="Shows the server XP leaderboard.",
        examples=[".llb"],
        params=[
            {"name": "top", "type": "int", "required": False, "desc": "How many entries to show. Defaults to 10, capped at 200."},
        ],
        note="Displays the top XP earners in the server.",
    )
    async def levelleaderboard(self, ctx, top: int = 10):
        """Show the server's top users by XP."""
        top = max(1, min(top, 200))
        await self.flush_xp_buffer()
        data = await asyncio.to_thread(get_leaderboard, ctx.guild.id, top)
        if not data:
            await ctx.send("-# no xp data yet. start chatting!")
            return

        rows = [(int(e["user_id"]), e["xp"]) for e in data]
        from cogs.serverstats import LBPageView
        view = LBPageView(
            self.bot, ctx, rows,
            title="XP Leaderboard",
            subtitle=f"highest XP in /{ctx.guild.name}",
            unit=" XP",
        )
        async with ctx.typing():
            await view.fetch_assets()
            file = await view.render_file()
            view.message = await ctx.send(file=file, view=view)

    @commands.group(invoke_without_command=True)
    @help_meta(
        section="Leveling",
        usage="`.levelrole <level> <@role>`",
        desc="Assigns a role to be awarded at a specific level. [beta]",
        examples=[".levelrole 5 @Bronze", ".levelrole 10 @Silver"],
        params=[
            {"name": "level", "type": "int", "required": True, "desc": "The level at which to award the role."},
            {"name": "role", "type": "discord.Role", "required": True, "desc": "The role to assign."},
        ],
        note="[beta] Admin only. The role is automatically assigned when a member reaches the specified level. Run with no args to list configured level roles.",
        admin=True,
    )
    async def levelrole(self, ctx, level: int = None, role: discord.Role = None):
        """Manage level-up roles [beta]. Use `.levelrole 5 @Role` to set a role for level 5."""
        if not is_owner_or_creator(ctx) and not ctx.author.guild_permissions.administrator:
            return await ctx.send("-# admin only")
        if level is None:
            # Show all level roles
            roles = await asyncio.to_thread(get_all_level_roles, ctx.guild.id)
            if not roles:
                await ctx.send("-# no level roles configured. `.levelrole <level> <@role>` to add one. [beta]")
                return

            lines = []
            for lvl, role_id in sorted(roles.items()):
                role_obj = ctx.guild.get_role(int(role_id))
                role_name = role_obj.mention if role_obj else f"<@&{role_id}>"
                lines.append(f"**level {lvl}** → {role_name}")

            view = OwnedLayoutView(author_id=ctx.author.id, timeout=60)
            body_text = "\n".join(lines)
            if len(body_text) > 3800:
                body_text = body_text[:3790] + "\n-# ..."
            view.add_item(
                panel(
                    ctx.guild.id,
                    title_row("**level roles** [beta]"),
                    sep(),
                    ui.TextDisplay(body_text),
                )
            )
            await send_panel(ctx, view)
        elif role is not None:
            if ctx.guild.get_role(role.id) is None:
                return await ctx.send("-# that role no longer exists in this server.")
            await asyncio.to_thread(set_level_role, ctx.guild.id, level, role.id)
            await ctx.send(f"-# role {role.mention} will be awarded at level {level} · [beta]")
        else:
            await ctx.send("-# usage: `.levelrole <level> <@role>` to set, `.levelrole remove <level>` to remove")

    @levelrole.command()
    @help_meta(
        section="Leveling",
        usage="`.levelrole remove <level>`",
        desc="Removes a level role configuration.",
        examples=[".levelrole remove 5"],
        params=[
            {"name": "level", "type": "int", "required": True, "desc": "The level to remove the role reward from."},
        ],
        note="Admin only.",
        admin=True,
    )
    async def remove(self, ctx, level: int):
        """Remove a level role."""
        if not is_owner_or_creator(ctx) and not ctx.author.guild_permissions.administrator:
            return await ctx.send("-# admin only")
        removed = await asyncio.to_thread(self._remove_level_role_sync, str(ctx.guild.id), level)
        if removed:
            try:
                await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
            except Exception:
                await ctx.send(f"-# removed level role for level {level}")
        else:
            await ctx.send(f"-# no role configured for level {level}")

    @commands.group(invoke_without_command=True)
    @help_meta(
        section="Leveling",
        usage="`.levelnotify [enable|disable]`",
        desc="Toggles or checks your personal level-up notifications (admins see server leveling config).",
        examples=[".levelnotify", ".levelnotify enable", ".levelnotify disable", ".levelnotify server"],
        params=[
            {"name": "action", "type": "str", "required": False, "desc": "`enable` or `disable` for your personal notifications."},
        ],
        note="Server-wide leveling/notification controls require Administrator or Manage Server.",
    )
    async def levelnotify(self, ctx, action: str = None):
        """Toggle personal level-up notifications or open server leveling config (admins only)."""
        if action is None:
            if _has_level_manage_perms(ctx.author, ctx.guild):
                notif_on = await self.get_guild_notifications_enabled(ctx.guild.id)
                roles = await asyncio.to_thread(get_all_level_roles, ctx.guild.id)
                view = LevelingConfigView(ctx.author.id, self, ctx.guild, notif_on=notif_on, roles=roles)
                await send_panel(ctx, view)
            else:
                user_on = await self.get_user_notifications_enabled(ctx.guild.id, ctx.author.id)
                state = "enabled" if user_on else "disabled"
                await ctx.send(
                    f"-# your personal level-up notifications are **{state}** (use `.levelnotify enable` or `.levelnotify disable`)"
                )
        elif action.lower() == "enable":
            await self.set_user_notifications_enabled(ctx.guild.id, ctx.author.id, True)
            try:
                await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
            except Exception:
                await ctx.send("-# your level-up notifications enabled")
        elif action.lower() == "disable":
            await self.set_user_notifications_enabled(ctx.guild.id, ctx.author.id, False)
            try:
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
            except Exception:
                await ctx.send("-# your level-up notifications disabled")
        else:
            await ctx.send("-# invalid action. use `.levelnotify enable` or `.levelnotify disable`")

    @levelnotify.command()
    @help_meta(
        section="Leveling",
        usage="`.levelnotify disable`",
        desc="Disables your personal level-up notifications in this server.",
        examples=[".levelnotify disable"],
        params=[],
        note="Only affects your own level-up notifications; you still gain XP and roles.",
    )
    async def disable(self, ctx):
        """Disable personal level-up notifications for the invoking user."""
        await self.set_user_notifications_enabled(ctx.guild.id, ctx.author.id, False)
        try:
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
        except Exception:
            await ctx.send("-# your level-up notifications disabled")

    @levelnotify.command()
    @help_meta(
        section="Leveling",
        usage="`.levelnotify enable`",
        desc="Enables your personal level-up notifications in this server.",
        examples=[".levelnotify enable"],
        params=[],
        note="Only affects your own level-up notifications.",
    )
    async def enable(self, ctx):
        """Enable personal level-up notifications for the invoking user."""
        await self.set_user_notifications_enabled(ctx.guild.id, ctx.author.id, True)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send("-# your level-up notifications enabled")

    @levelnotify.command(name="server")
    @help_meta(
        section="Leveling",
        usage="`.levelnotify server [enable|disable]`",
        desc="Opens server leveling config or toggles server-wide level-up notifications.",
        examples=[".levelnotify server", ".levelnotify server disable", ".levelnotify server enable"],
        params=[
            {"name": "action", "type": "str", "required": False, "desc": "`enable` or `disable` server-wide notifications."},
        ],
        note="Requires Administrator or Manage Server.",
        admin=True,
    )
    async def levelnotify_server(self, ctx, action: str = None):
        """Configure server-wide leveling and notifications (Manage Server / Administrator only)."""
        if not _has_level_manage_perms(ctx.author, ctx.guild):
            return await ctx.send("-# administrator or manage server permission required.")
        if action is None:
            notif_on = await self.get_guild_notifications_enabled(ctx.guild.id)
            roles = await asyncio.to_thread(get_all_level_roles, ctx.guild.id)
            view = LevelingConfigView(ctx.author.id, self, ctx.guild, notif_on=notif_on, roles=roles)
            await send_panel(ctx, view)
        elif action.lower() == "enable":
            await self.set_guild_notifications_enabled(ctx.guild.id, True)
            await ctx.send("-# server level-up notifications enabled")
        elif action.lower() == "disable":
            await self.set_guild_notifications_enabled(ctx.guild.id, False)
            await ctx.send("-# server level-up notifications disabled")
        else:
            await ctx.send("-# invalid action. use `.levelnotify server enable` or `.levelnotify server disable`")

    @commands.command(hidden=True)
    @help_meta(
        section="Leveling",
        usage="`.givexp <amount> [@user]`",
        desc="Manually gives XP to a user (admin only).",
        examples=[".givexp 100", ".givexp 500 @user"],
        params=[
            {"name": "amount", "type": "int", "required": True, "desc": "Amount of XP to give."},
            {"name": "user", "type": "discord.Member", "required": False, "desc": "The target member. Defaults to yourself."},
        ],
        note="Admin only. Hidden from help.",
        admin=True,
    )
    async def givexp(self, ctx, xp: int, user: discord.Member = None):
        """Admin command to give XP (hidden)."""
        owner_id = getattr(ctx.guild, 'owner_id', None)
        if owner_id is None:
            owner = getattr(ctx.guild, 'owner', None)
            owner_id = getattr(owner, 'id', None) if owner else None
        if not (ctx.author.id == owner_id or is_creator(ctx.author.id) or ctx.author.guild_permissions.administrator):
            return

        user = user or ctx.author
        xp = max(xp, 0)
        await self.flush_xp_buffer()
        result = await asyncio.to_thread(add_xp, user.id, ctx.guild.id, xp, 0)
        async with self._buffer_lock:
            self._xp_state_cache.pop((str(ctx.guild.id), str(user.id)), None)

        if result["leveled_up"]:
            await ctx.send(f"-# gave {xp} xp to {user.mention} (leveled up to {result['new_level']})")
        else:
            await ctx.send(f"-# gave {xp} xp to {user.mention} ({result['xp']} xp total)")



def _render_rank_card(
    avatar_bytes: bytes | None,
    username: str,
    level: int,
    current_xp: int,
    next_xp: int,
    progress: float,
    messages: int,
    rank_pos: int | None,
    guild_name: str,
) -> io.BytesIO:
    import io
    from cogs.serverstats import _load_font, _circle_avatar, _make_glass_backdrop

    W, H = 900, 320
    bg = _make_glass_backdrop(avatar_bytes, W, H, dark_tint=0.55, blur_radius=20)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 25
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=26, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=26, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    av_size = 130
    av_x = 55
    av_y = (H - av_size) // 2
    if avatar_bytes:
        try:
            av = _circle_avatar(avatar_bytes, av_size)
            bg.paste(av, (av_x, av_y), av)
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 50), width=1)
        except Exception:
            pass

    content_x = av_x + av_size + 35
    title_font = _load_font(34, bold=True)
    sub_font = _load_font(20, bold=False)
    bold_font = _load_font(22, bold=True)
    small_font = _load_font(18, bold=False)

    title_font.draw(draw, (content_x, 50), username, fill=(255, 255, 255, 255))
    sub_font.draw(draw, (content_x, 92), f"level {level} · {messages:,} messages", fill=(180, 185, 195, 200))

    if rank_pos:
        rank_badge = f"#{rank_pos}"
        bw = bold_font.getlength(rank_badge)
        draw.rounded_rectangle([W - 60 - bw - 20, 50, W - 60, 85], radius=10, fill=(255, 255, 255, 20), outline=(255, 255, 255, 40), width=1)
        bold_font.draw(draw, (W - 60 - bw - 10, 55), rank_badge, fill=(245, 248, 255, 240))

    bar_x = content_x
    bar_y = 145
    bar_w = W - 60 - bar_x
    bar_h = 22
    draw.rounded_rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h], radius=11, fill=(255, 255, 255, 18), outline=(255, 255, 255, 30), width=1)

    fill_w = max(0, min(bar_w, int(bar_w * (progress / 100.0))))
    if fill_w > 0:
        fill_img = Image.new("RGBA", (fill_w, bar_h), (0, 0, 0, 0))
        fd = ImageDraw.Draw(fill_img)
        fd.rounded_rectangle([0, 0, fill_w, bar_h], radius=11, fill=(225, 230, 245, 215))
        bg.paste(fill_img, (bar_x, bar_y), fill_img)

    xp_text = f"{current_xp:,} / {next_xp:,} XP ({progress:.1f}%)"
    small_font.draw(draw, (bar_x, bar_y + bar_h + 12), xp_text, fill=(180, 185, 195, 200))
    gname = guild_name[:25]
    small_font.draw(draw, (W - 60 - small_font.getlength(gname), bar_y + bar_h + 12), gname, fill=(140, 145, 155, 160))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=92)
    buf.seek(0)
    return buf


async def setup(bot):
    await bot.add_cog(Leveling(bot))
    logger.info("Loaded cogs.leveling")

