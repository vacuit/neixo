"""
cogs/afk.py  —  afk status with auto-reply when mentioned
"""

import asyncio
import copy
import logging
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands
from discord.utils import escape_markdown

from utils import DATA_DIR, get_embed_color, help_meta, load_json, save_json

log = logging.getLogger(__name__)

AFK_FILE = f"{DATA_DIR}/afk.json"

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "AFK status management with auto-mentions and auto-clear.",
}


def _load_afk() -> dict:
    return load_json(AFK_FILE) or {}


def _save_afk(state: dict) -> None:
    save_json(AFK_FILE, state)


def _ago(iso: str) -> str:
    try:
        then = datetime.fromisoformat(iso)
        delta = datetime.now(timezone.utc) - then
        secs = int(delta.total_seconds())
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m"
        if secs < 86400:
            return f"{secs // 3600}h"
        return f"{secs // 86400}d"
    except Exception as e:
        log.debug(f"_ago parse failed for {iso!r}: {e}")
        return "?"


class AFK(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        # guild_id -> {user_id -> {"reason": str, "since": str}}
        self._afk: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        # (channel_id, user_id) -> timestamp
        self._mention_cooldown: dict[tuple[int, int], float] = {}

    async def cog_load(self):
        loaded = await asyncio.to_thread(_load_afk)
        async with self._lock:
            self._afk = loaded or {}

    def _save(self):
        _save_afk(copy.deepcopy(self._afk))

    def _snapshot(self) -> dict[str, dict]:
        return {gid: dict(users) for gid, users in self._afk.items() if users}

    async def _save_locked(self):
        async with self._lock:
            snap = self._snapshot()
            await asyncio.to_thread(_save_afk, snap)

    def _afk_of(self, guild_id: int, user_id: int) -> dict | None:
        return self._afk.get(str(guild_id), {}).get(str(user_id))

    async def prune_departed_members(self) -> int:
        """Remove AFK entries for users who are no longer in chunked guilds."""
        removed = 0
        async with self._lock:
            for gid in list(self._afk.keys()):
                try:
                    guild = self.bot.get_guild(int(gid))
                except (TypeError, ValueError):
                    self._afk.pop(gid, None)
                    removed += 1
                    continue
                if guild is None or not getattr(guild, "chunked", False):
                    continue
                users = self._afk.get(gid)
                if not isinstance(users, dict):
                    self._afk.pop(gid, None)
                    removed += 1
                    continue
                for uid in list(users.keys()):
                    try:
                        uid_int = int(uid)
                    except (TypeError, ValueError):
                        users.pop(uid, None)
                        removed += 1
                        continue
                    if guild.get_member(uid_int) is None:
                        users.pop(uid, None)
                        removed += 1
                if not users:
                    self._afk.pop(gid, None)
            if removed:
                snap = self._snapshot()
                await asyncio.to_thread(_save_afk, snap)
        return removed

    @commands.Cog.listener()
    async def on_ready(self):
        await self.prune_departed_members()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        gid = str(guild.id)
        async with self._lock:
            if gid in self._afk:
                self._afk.pop(gid, None)
                snap = self._snapshot()
                await asyncio.to_thread(_save_afk, snap)

    @commands.command(name="afk", aliases=["brb"])
    @help_meta(
        usage="`.afk [reason]`  ·  `.brb [reason]`",
        desc="sets your status to afk and notifies members who mention you",
        section="Utility",
        perm_tier="public",
        examples=[".afk", ".brb", ".afk grabbing food"],
        params=[
            {
                "name": "reason",
                "type": "str",
                "required": False,
                "desc": "Optional status message displayed when someone pings you.",
            },
        ],
        note="send any message in the server to automatically clear your afk status",
    )
    async def afk(self, ctx: commands.Context, *, reason: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        gid = str(ctx.guild.id)
        clean_reason = reason.strip()[:200] if reason else ""
        async with self._lock:
            self._afk.setdefault(gid, {})
            self._afk[gid][str(ctx.author.id)] = {
                "reason": clean_reason,
                "since": datetime.now(timezone.utc).isoformat(),
            }
            snap = self._snapshot()
            await asyncio.to_thread(_save_afk, snap)
        embed = discord.Embed(
            description=(
                f"you're afk now {ctx.author.mention}"
                + (f" — **{escape_markdown(clean_reason)}**" if clean_reason else "")
            ),
            color=get_embed_color(ctx.guild.id),
        )
        await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions(users=[ctx.author], roles=False, everyone=False),
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        content = message.content or ""
        # handle both <@id> and <@!id> mention prefixes
        bot_mention = f"<@{self.bot.user.id}>" if self.bot.user else ""
        bot_mention_nick = f"<@!{self.bot.user.id}>" if self.bot.user else ""
        is_cmd = content.startswith(".") or (
            self.bot.user and (content.startswith(f"{bot_mention} ") or content.startswith(f"{bot_mention_nick} "))
        )

        gid = str(message.guild.id)
        uid = str(message.author.id)
        cleared_entry = None

        async with self._lock:
            guild_afk = self._afk.get(gid)
            if guild_afk and uid in guild_afk:
                if not is_cmd:
                    cleared_entry = guild_afk.pop(uid, None)
                    if not guild_afk:
                        self._afk.pop(gid, None)
                    snap = self._snapshot()
                    await asyncio.to_thread(_save_afk, snap)
            guild_afk_snap = dict(self._afk.get(gid) or {})

        if cleared_entry:
            embed = discord.Embed(
                description=(
                    f"welcome back {message.author.mention} — was "
                    f"afk for {_ago(cleared_entry['since'])}"
                    + (f" (\u201c{escape_markdown(cleared_entry['reason'])}\u201d)" if cleared_entry.get("reason") else "")
                ),
                color=get_embed_color(message.guild.id),
            )
            try:
                await message.reply(
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False, replied_user=True),
                )
            except discord.HTTPException:
                pass
            return

        if is_cmd:
            return

        # someone mentioned an afk member
        if not guild_afk_snap:
            return
        afk_mentioned = [
            m for m in message.mentions if str(m.id) in guild_afk_snap and m.id != message.author.id
        ]
        if not afk_mentioned:
            return

        now = time.time()
        if len(self._mention_cooldown) > 1000:
            self._mention_cooldown = {k: v for k, v in self._mention_cooldown.items() if now - v < 60}

        eligible_mentioned = []
        for m in afk_mentioned:
            key = (message.channel.id, m.id)
            if now - self._mention_cooldown.get(key, 0) >= 30:
                eligible_mentioned.append(m)
                self._mention_cooldown[key] = now

        if not eligible_mentioned:
            return

        lines = []
        for m in eligible_mentioned:
            entry = guild_afk_snap[str(m.id)]
            safe_name = escape_markdown(m.display_name)
            lines.append(
                f"**{safe_name}** is afk ({_ago(entry['since'])})"
                + (f" — {escape_markdown(entry['reason'])}" if entry["reason"] else "")
            )
        embed = discord.Embed(
            description="\n".join(lines),
            color=get_embed_color(message.guild.id),
        )
        try:
            await message.reply(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        gid = str(member.guild.id)
        uid = str(member.id)
        async with self._lock:
            guild_afk = self._afk.get(gid)
            if guild_afk and uid in guild_afk:
                guild_afk.pop(uid, None)
                if not guild_afk:
                    self._afk.pop(gid, None)
                snap = self._snapshot()
                await asyncio.to_thread(_save_afk, snap)


async def setup(bot: commands.Bot):
    await bot.add_cog(AFK(bot))
