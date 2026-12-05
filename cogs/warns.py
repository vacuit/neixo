"""
cogs/warns.py  —  moderation suite: warns, tempban/tempmute with persistent 60s sweeper, kick, ban, unban
"""

import asyncio
import copy
import logging
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

from utils import (
    DATA_DIR,
    get_embed_color,
    help_meta,
    is_owner_or_creator,
    load_json_strict,
    save_json_strict,
)

log = logging.getLogger(__name__)

WARNS_FILE = f"{DATA_DIR}/warns.json"
WARNLOG_FILE = f"{DATA_DIR}/warnlog.json"
MOD_ACTIONS_FILE = f"{DATA_DIR}/mod_actions.json"

TIMEOUT_AT = 3      # warns before timeout
TIMEOUT_SECONDS = 3600
BAN_AT = 5          # warns before ban

COG_META = {
    "category": "moderation",
    "label": "Moderation",
    "desc": "Moderation suite: warnings, tempban/tempmute with background sweeper, ban, kick, and mod logs.",
}


def parse_duration(text: str) -> int | None:
    """
    Parses duration strings like '10s', '5m', '2h', '1d', '7d', '1h30m' into total seconds.
    Returns None if invalid or non-positive.
    """
    if not text:
        return None
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    total = 0
    current = ""
    for char in text.strip().lower():
        if char.isdigit():
            current += char
        elif char in units and current:
            total += int(current) * units[char]
            current = ""
        else:
            return None
    if current and total == 0:
        try:
            return int(current) * 60
        except ValueError:
            return None
    return total if total > 0 else None


def format_duration(seconds: int) -> str:
    """Formats seconds into concise readable format: '10m', '2h', '7d'."""
    if seconds >= 86400:
        days = seconds // 86400
        rem = (seconds % 86400) // 3600
        return f"{days}d {rem}h" if rem else f"{days}d"
    if seconds >= 3600:
        hours = seconds // 3600
        rem = (seconds % 3600) // 60
        return f"{hours}h {rem}m" if rem else f"{hours}h"
    if seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _load_warns() -> dict:
    try:
        data = load_json_strict(WARNS_FILE)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("failed to load warns")
        return {}


def _save_warns(state: dict) -> None:
    save_json_strict(WARNS_FILE, state)


def _load_mod_actions() -> list[dict]:
    try:
        data = load_json_strict(MOD_ACTIONS_FILE)
        return list((data or {}).get("actions", [])) if isinstance(data, dict) else []
    except FileNotFoundError:
        return []
    except Exception:
        log.exception("failed to load mod actions")
        return []


def _save_mod_actions(actions: list[dict]) -> None:
    save_json_strict(MOD_ACTIONS_FILE, {"actions": actions})


def _load_warnlog() -> dict:
    try:
        data = load_json_strict(WARNLOG_FILE)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("failed to load warnlog")
        return {}


def _save_warnlog(state: dict) -> None:
    save_json_strict(WARNLOG_FILE, state)


def _clear_sqlite_tempban(guild_id: int, user_id: int) -> None:
    conn = sqlite3.connect(f"{DATA_DIR}/bot.db")
    try:
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS tempbans "
                "(guild_id TEXT, user_id TEXT, expires_at REAL, reason TEXT, PRIMARY KEY (guild_id, user_id))"
            )
            conn.execute(
                "DELETE FROM tempbans WHERE guild_id = ? AND user_id = ?",
                (str(guild_id), str(user_id)),
            )
    finally:
        conn.close()


class Warns(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._lock = asyncio.Lock()
        self.mod_sweeper.start()

    async def cog_unload(self):
        self.mod_sweeper.cancel()

    async def _staff(self, ctx) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and (perms.administrator or perms.manage_guild or perms.moderate_members))

    def _has_mod_perm(self, ctx, perm_name: str) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        if not perms:
            return False
        if perms.administrator:
            return True
        return bool(getattr(perms, perm_name, False))

    def _check_target_hierarchy(
        self,
        ctx: commands.Context,
        target: discord.abc.User,
        verb: str,
        *,
        allow_bots: bool = True,
        check_bot_role: bool = True,
    ) -> str | None:
        if target.id == ctx.author.id:
            return f"-# can't {verb} yourself."
        if target.id == ctx.guild.owner_id:
            return f"-# can't {verb} the server owner."
        if self.bot.user and target.id == self.bot.user.id:
            return f"-# can't {verb} myself."
        if not allow_bots and getattr(target, "bot", False):
            return f"-# can't {verb} bots."
        member = target if isinstance(target, discord.Member) else ctx.guild.get_member(target.id)
        if member is not None:
            author_top = getattr(ctx.author, "top_role", None)
            user_top = getattr(member, "top_role", None)
            if author_top and user_top and author_top <= user_top and not is_owner_or_creator(ctx):
                return f"-# you can't {verb} someone with equal or higher role."
            if check_bot_role:
                bot_top = getattr(ctx.guild.me, "top_role", None) if ctx.guild.me else None
                if bot_top and user_top and bot_top <= user_top:
                    return f"-# i can't {verb} that user — my role is too low."
        return None

    async def _log_channel_id(self, guild_id: int) -> int | None:
        raw = (await asyncio.to_thread(_load_warnlog)).get(str(guild_id))
        return int(raw) if raw else None

    async def _post_log(self, guild: discord.Guild, text: str):
        ch_id = await self._log_channel_id(guild.id)
        if not ch_id:
            return
        ch = guild.get_channel(ch_id)
        if ch is None:
            try:
                ch = await guild.fetch_channel(ch_id)
            except Exception:
                return
        if ch is None:
            return
        try:
            await ch.send(f"-# {text}", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    # ── 60-Second Persistent Sweeper ───────────────────────────────────

    @tasks.loop(seconds=60)
    async def mod_sweeper(self):
        """Reconciles expired tempbans and tempmutes across all servers."""
        now = time.time()
        expired: list[dict] = []
        async with self._lock:
            actions = await asyncio.to_thread(_load_mod_actions)
            if not actions:
                return
            remaining = []
            for act in actions:
                if act.get("expires_at", 0) <= now:
                    expired.append(act)
                else:
                    remaining.append(act)
            if expired:
                await asyncio.to_thread(_save_mod_actions, copy.deepcopy(remaining))

        for act in expired:
            try:
                await self._execute_pardon(act)
            except Exception as e:
                log.warning("Failed to pardon expired mod action %s: %s", act, e)

    @mod_sweeper.before_loop
    async def before_mod_sweeper(self):
        try:
            await self.bot.wait_until_ready()
        except Exception:
            pass

    async def _execute_pardon(self, act: dict):
        gid = int(act["guild_id"])
        uid = int(act["user_id"])
        action_type = act.get("action")
        reason = act.get("reason", "expired")
        guild = self.bot.get_guild(gid)
        if not guild:
            return
        if action_type == "tempban":
            try:
                ban_entry = await guild.fetch_ban(discord.Object(id=uid))
            except discord.NotFound:
                return
            except Exception as e:
                log.debug("tempban fetch_ban error for %s: %s", uid, e)
                return
            ban_reason = getattr(ban_entry, "reason", None) or ""
            act_id = act.get("id")
            if act.get("has_marker"):
                if not act_id or f"[tb:{act_id}]" not in ban_reason:
                    log.info("skipping tempban unban for %s in %s: active ban does not match marker", uid, gid)
                    return
            else:
                if "tempban" not in ban_reason.lower() or "[tb:" in ban_reason:
                    log.info("skipping legacy tempban unban for %s in %s: active ban looks permanent", uid, gid)
                    return
            try:
                await guild.unban(discord.Object(id=uid), reason=f"tempban expired ({reason})")
                await self._post_log(guild, f"unbanned <@{uid}> · tempban expired")
            except Exception as e:
                log.debug("tempban unban error for %s: %s", uid, e)
        elif action_type == "tempmute":
            member = guild.get_member(uid)
            if member:
                try:
                    await member.timeout(None, reason=f"tempmute expired ({reason})")
                    await self._post_log(guild, f"timeout lifted for <@{uid}> · tempmute expired")
                except Exception as e:
                    log.debug("tempmute untimeout error for %s: %s", uid, e)

    # ── Moderation Actions ─────────────────────────────────────────────

    @commands.command(name="kick")
    @help_meta(
        usage="`.kick <@user> [reason]`",
        desc="kicks a member from the server",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["kick_members"],
        examples=[".kick @someone breaking rules", ".kick @someone"],
        params=[
            {"name": "user", "type": "member", "required": True, "desc": "Member to kick."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for the kick."},
        ],
        note="requires kick members permission.",
    )
    async def kick(self, ctx: commands.Context, user: discord.Member = None, *, reason: str = "no reason provided"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "kick_members"):
            return await ctx.send("-# kick members permission required")
        if user is None:
            return await ctx.send("-# usage: `.kick <@user> [reason]`")
        err = self._check_target_hierarchy(ctx, user, "kick")
        if err:
            return await ctx.send(err)
        try:
            await user.kick(reason=f"{ctx.author}: {reason}")
            await ctx.send(f"-# kicked **{user.display_name}** · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` kicked <@{user.id}> — {reason}")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to kick that member.")
        except Exception:
            await ctx.send("-# couldn't kick that member.")

    @commands.command(name="ban")
    @help_meta(
        usage="`.ban <@user> [reason]`",
        desc="permanently bans a member from the server",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["ban_members"],
        examples=[".ban @someone spamming", ".ban @someone"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member or User ID to ban."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for the ban."},
        ],
        note="requires ban members permission.",
    )
    async def ban(self, ctx: commands.Context, user: discord.User = None, *, reason: str = "no reason provided"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "ban_members"):
            return await ctx.send("-# ban members permission required")
        if user is None:
            return await ctx.send("-# usage: `.ban <@user> [reason]`")
        err = self._check_target_hierarchy(ctx, user, "ban")
        if err:
            return await ctx.send(err)
        try:
            await ctx.guild.ban(user, reason=f"{ctx.author}: {reason}")
            async with self._lock:
                actions = await asyncio.to_thread(_load_mod_actions)
                actions = [
                    a for a in actions
                    if not (
                        str(a.get("guild_id")) == str(ctx.guild.id)
                        and str(a.get("user_id")) == str(user.id)
                        and a.get("action") == "tempban"
                    )
                ]
                await asyncio.to_thread(_save_mod_actions, copy.deepcopy(actions))
            await ctx.send(f"-# banned **{user.display_name}** · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` banned <@{user.id}> — {reason}")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to ban that user.")
        except Exception:
            await ctx.send("-# couldn't ban that user.")

    @commands.command(name="tempban")
    @help_meta(
        usage="`.tempban <@user> <duration> [reason]`",
        desc="temporarily bans a member and unbans when the timer expires",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["ban_members"],
        examples=[".tempban @someone 7d raid", ".tempban @someone 2h cooldown"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member or User ID to temporarily ban."},
            {"name": "duration", "type": "str", "required": True, "desc": "Time duration (e.g. 10m, 2h, 7d)."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for the temporary ban."},
        ],
        note="persistent across bot reboots via background sweeper.",
    )
    async def tempban(self, ctx: commands.Context, user: discord.User = None, duration: str = None, *, reason: str = "no reason provided"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "ban_members"):
            return await ctx.send("-# ban members permission required")
        if user is None or duration is None:
            return await ctx.send("-# usage: `.tempban <@user> <duration> [reason]` (e.g. `.tempban @user 7d`)")
        secs = parse_duration(duration)
        if not secs:
            return await ctx.send("-# invalid duration. use `10m`, `2h`, `7d`, etc.")
        err = self._check_target_hierarchy(ctx, user, "tempban")
        if err:
            return await ctx.send(err)
        act_id = str(uuid.uuid4())[:8]
        try:
            await ctx.guild.ban(user, reason=f"{ctx.author} tempban ({duration}) [tb:{act_id}]: {reason}"[:500])
            expires_at = time.time() + secs
            async with self._lock:
                actions = await asyncio.to_thread(_load_mod_actions)
                actions = [
                    a for a in actions
                    if not (
                        str(a.get("guild_id")) == str(ctx.guild.id)
                        and str(a.get("user_id")) == str(user.id)
                        and a.get("action") == "tempban"
                    )
                ]
                actions.append({
                    "id": act_id,
                    "has_marker": True,
                    "guild_id": str(ctx.guild.id),
                    "user_id": user.id,
                    "action": "tempban",
                    "created_at": time.time(),
                    "expires_at": expires_at,
                    "reason": reason,
                    "staff_id": ctx.author.id,
                })
                await asyncio.to_thread(_save_mod_actions, copy.deepcopy(actions))
            dur_str = format_duration(secs)
            await ctx.send(f"-# tempbanned **{user.display_name}** for **{dur_str}** · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` tempbanned <@{user.id}> ({dur_str}) — {reason}")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to ban that user.")
        except Exception:
            await ctx.send("-# couldn't tempban that user.")

    @commands.command(name="unban")
    @help_meta(
        usage="`.unban <user_id> [reason]`",
        desc="unbans a user by id",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["ban_members"],
        examples=[".unban 1234567890 pardon"],
        params=[
            {"name": "user_id", "type": "int", "required": True, "desc": "Discord ID of the banned user."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for the unban."},
        ],
        note="requires ban members permission.",
    )
    async def unban(self, ctx: commands.Context, user_id: int = None, *, reason: str = "pardon"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "ban_members"):
            return await ctx.send("-# ban members permission required")
        if user_id is None:
            return await ctx.send("-# usage: `.unban <user_id> [reason]`")
        try:
            await ctx.guild.unban(discord.Object(id=user_id), reason=f"{ctx.author}: {reason}")
            async with self._lock:
                actions = await asyncio.to_thread(_load_mod_actions)
                actions = [a for a in actions if not (str(a.get("guild_id")) == str(ctx.guild.id) and str(a.get("user_id")) == str(user_id) and a.get("action") == "tempban")]
                await asyncio.to_thread(_save_mod_actions, copy.deepcopy(actions))
            try:
                await asyncio.to_thread(_clear_sqlite_tempban, ctx.guild.id, user_id)
            except Exception:
                pass
            await ctx.send(f"-# unbanned <@{user_id}> · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` unbanned <@{user_id}> — {reason}")
        except discord.NotFound:
            await ctx.send("-# user is not banned.")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to unban.")
        except Exception:
            await ctx.send("-# couldn't unban that user.")

    @commands.command(name="timeout", aliases=["mute"])
    @help_meta(
        usage="`.timeout <@user> <duration> [reason]`",
        desc="times out a member for a specified duration",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["moderate_members"],
        examples=[".timeout @someone 10m spam", ".mute @someone 1h breaking rules"],
        params=[
            {"name": "user", "type": "member", "required": True, "desc": "Member to timeout."},
            {"name": "duration", "type": "str", "required": True, "desc": "Duration (e.g. 5m, 1h, 7d). Max 28 days."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for the timeout."},
        ],
        note="requires moderate members permission.",
    )
    async def timeout_cmd(self, ctx: commands.Context, user: discord.Member = None, duration: str = None, *, reason: str = "no reason provided"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "moderate_members"):
            return await ctx.send("-# moderate members permission required")
        if user is None or duration is None:
            return await ctx.send("-# usage: `.timeout <@user> <duration> [reason]`")
        secs = parse_duration(duration)
        if not secs:
            return await ctx.send("-# invalid duration. use `10m`, `1h`, `1d`, etc.")
        if secs > 2419200:  # 28 days Discord limit
            return await ctx.send("-# discord timeout limit is 28 days.")
        err = self._check_target_hierarchy(ctx, user, "timeout", allow_bots=False)
        if err:
            return await ctx.send(err)
        try:
            delta = timedelta(seconds=secs)
            await user.timeout(delta, reason=f"{ctx.author}: {reason}")
            dur_str = format_duration(secs)
            await ctx.send(f"-# timed out **{user.display_name}** for **{dur_str}** · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` timed out <@{user.id}> ({dur_str}) — {reason}")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to timeout that member.")
        except Exception:
            await ctx.send("-# couldn't timeout that member.")

    @commands.command(name="untimeout", aliases=["unmute"])
    @help_meta(
        usage="`.untimeout <@user> [reason]`",
        desc="removes timeout from a member",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["moderate_members"],
        examples=[".untimeout @someone", ".unmute @someone pardon"],
        params=[
            {"name": "user", "type": "member", "required": True, "desc": "Member to untimeout."},
            {"name": "reason", "type": "str", "required": False, "desc": "Reason for lifting timeout."},
        ],
        note="requires moderate members permission.",
    )
    async def untimeout_cmd(self, ctx: commands.Context, user: discord.Member = None, *, reason: str = "pardon"):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "moderate_members"):
            return await ctx.send("-# moderate members permission required")
        if user is None:
            return await ctx.send("-# usage: `.untimeout <@user> [reason]`")
        err = self._check_target_hierarchy(ctx, user, "untimeout", allow_bots=False)
        if err:
            return await ctx.send(err)
        try:
            await user.timeout(None, reason=f"{ctx.author}: {reason}")
            await ctx.send(f"-# lifted timeout for **{user.display_name}** · {reason}", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` untimeouted <@{user.id}> — {reason}")
        except discord.Forbidden:
            await ctx.send("-# missing permissions to untimeout that member.")
        except Exception:
            await ctx.send("-# couldn't untimeout that member.")

    # ── Warnings System ───────────────────────────────────────────────

    @commands.group(name="warn", invoke_without_command=True)
    @help_meta(
        usage="`.warn <@user> <reason>`  ·  `.warnings [@user]`  ·  `.unwarn <@user>`",
        desc="warns a member with automatic progressive penalties (3 warns = 1h timeout, 5 warns = ban)",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["moderate_members"],
        examples=[".warn @someone spamming", ".warn @someone breaking rule 3"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member to issue a warning to."},
            {"name": "reason", "type": "str", "required": True, "desc": "Reason for the warning."},
        ],
        note="requires administrator or moderate members permission. use `.warn log #channel` to configure staff logs.",
    )
    async def warn(self, ctx: commands.Context, user: discord.Member = None, *, reason: str = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "moderate_members"):
            return await ctx.send("-# moderate members permission required")
        if user is None or not reason:
            return await ctx.send("-# usage: `.warn <@user> <reason>`")
        err = self._check_target_hierarchy(ctx, user, "warn", allow_bots=False)
        if err:
            return await ctx.send(err)

        async with self._lock:
            state = await asyncio.to_thread(_load_warns)
            gid = str(ctx.guild.id)
            uid = str(user.id)
            entry = state.setdefault(gid, {}).setdefault(uid, {"warns": []})
            entry["warns"].append({
                "reason": reason.strip()[:300],
                "by": str(ctx.author.id),
                "at": datetime.now(timezone.utc).isoformat(),
            })
            count = len(entry["warns"])
            will_timeout = count == TIMEOUT_AT
            will_ban = count == BAN_AT
            if will_timeout:
                entry["last_timeout_iso"] = datetime.now(timezone.utc).isoformat()
            await asyncio.to_thread(_save_warns, copy.deepcopy(state))

        msg = f"warned {user.mention} — **{count}**/{BAN_AT} ({reason.strip()[:100]})"

        if will_timeout:
            try:
                await user.timeout(
                    timedelta(seconds=TIMEOUT_SECONDS),
                    reason=f"auto-timeout at {TIMEOUT_AT} warns",
                )
                msg += f"\n-# auto-timed out for {TIMEOUT_SECONDS // 60}min"
            except discord.Forbidden:
                msg += "\n-# couldn't timeout (missing perms or hierarchy)"
            except discord.HTTPException:
                msg += "\n-# couldn't timeout (missing perms?)"

        if will_ban:
            try:
                await ctx.guild.ban(user, reason=f"auto-ban at {BAN_AT} warns")
                async with self._lock:
                    actions = await asyncio.to_thread(_load_mod_actions)
                    actions = [
                        a for a in actions
                        if not (
                            str(a.get("guild_id")) == str(ctx.guild.id)
                            and str(a.get("user_id")) == str(user.id)
                            and a.get("action") == "tempban"
                        )
                    ]
                    await asyncio.to_thread(_save_mod_actions, copy.deepcopy(actions))
                msg += "\n-# banned."
            except discord.Forbidden:
                msg += "\n-# couldn't ban (missing perms or hierarchy)"
            except discord.HTTPException:
                msg += "\n-# couldn't ban (missing perms?)"

        await ctx.send(f"-# {msg}", allowed_mentions=discord.AllowedMentions(users=[user]))
        await self._post_log(ctx.guild, f"`{ctx.author.display_name}` warned <@{user.id}> ({count}/{BAN_AT}) — {reason.strip()[:100]}")

    @warn.group(name="log", invoke_without_command=True)
    @help_meta(
        usage="`.warn log [#channel]`",
        desc="shows or sets the audit log channel where warning actions are posted",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".warn log", ".warn log #mod-logs"],
        params=[
            {"name": "channel", "type": "channel", "required": False, "desc": "Channel to post warning logs to. Omit to view current channel."},
        ],
        note="requires administrator or manage server permission.",
    )
    async def warn_log(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "manage_guild"):
            return await ctx.send("-# manage server permission required")
        if channel is None:
            ch_id = await self._log_channel_id(ctx.guild.id)
            if not ch_id:
                return await ctx.send("-# no warn log channel set. `.warn log #channel` to set one.")
            ch = ctx.guild.get_channel(ch_id)
            if ch is None:
                try:
                    ch = await ctx.guild.fetch_channel(ch_id)
                except Exception:
                    ch = None
            return await ctx.send(f"-# warn log on in {ch.mention if ch else ch_id}.")
        async with self._lock:
            state = await asyncio.to_thread(_load_warnlog)
            state[str(ctx.guild.id)] = str(channel.id)
            await asyncio.to_thread(_save_warnlog, copy.deepcopy(state))
        await ctx.send(f"-# warn log set to {channel.mention}.")

    @warn.command(name="clear")
    @help_meta(
        usage="`.warn clear <@user>`",
        desc="clears all active warnings and resets the penalty counter for a member",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".warn clear @someone"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member whose warnings should be cleared."},
        ],
        note="requires administrator permission. this action cannot be undone.",
    )
    async def warn_clear(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "administrator"):
            return await ctx.send("-# administrator permission required")
        if user is None:
            return await ctx.send("-# usage: `.warn clear <@user>`")
        err = self._check_target_hierarchy(ctx, user, "clear warns for", allow_bots=False, check_bot_role=False)
        if err:
            return await ctx.send(err)
        async with self._lock:
            state = await asyncio.to_thread(_load_warns)
            gid = str(ctx.guild.id)
            removed = state.get(gid, {}).pop(str(user.id), None)
            if removed:
                await asyncio.to_thread(_save_warns, copy.deepcopy(state))
        if removed:
            await ctx.send(f"-# cleared all warns for **{user.display_name}**.", allowed_mentions=discord.AllowedMentions.none())
            await self._post_log(ctx.guild, f"`{ctx.author.display_name}` cleared all warns for <@{user.id}>")
        else:
            await ctx.send(f"-# {user.display_name} has no warns.", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="unwarn")
    @help_meta(
        usage="`.unwarn <@user>`",
        desc="removes the most recent warning from a member",
        section="Moderation",
        perm_tier="admin",
        discord_perms=["moderate_members"],
        examples=[".unwarn @someone"],
        params=[{"name": "user", "type": "user", "required": True, "desc": "Member to remove latest warning from."}],
        note="requires administrator or moderate members permission.",
    )
    async def unwarn(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not self._has_mod_perm(ctx, "moderate_members"):
            return await ctx.send("-# moderate members permission required")
        if user is None:
            return await ctx.send("-# usage: `.unwarn <@user>`")
        err = self._check_target_hierarchy(ctx, user, "unwarn", allow_bots=False, check_bot_role=False)
        if err:
            return await ctx.send(err)
        async with self._lock:
            state = await asyncio.to_thread(_load_warns)
            gid = str(ctx.guild.id)
            entry = state.get(gid, {}).get(str(user.id))
            if not entry or not entry.get("warns"):
                return await ctx.send(f"-# {user.display_name} has no warns.", allowed_mentions=discord.AllowedMentions.none())
            removed = entry["warns"].pop()
            remaining_count = len(entry["warns"])
            if remaining_count < TIMEOUT_AT and "last_timeout_iso" in entry:
                entry.pop("last_timeout_iso", None)
            await asyncio.to_thread(_save_warns, copy.deepcopy(state))
        try:
            if user.is_timed_out() and remaining_count < TIMEOUT_AT:
                await user.timeout(None, reason="unwarn below threshold")
        except Exception:
            pass
        await ctx.send(f"-# removed latest warn for **{user.display_name}**.", allowed_mentions=discord.AllowedMentions.none())
        await self._post_log(ctx.guild, f"`{ctx.author.display_name}` unwarned <@{user.id}> — removed: {removed.get('reason', '?')[:100]}")

    @commands.command(name="warnings", aliases=["warns"])
    @help_meta(
        usage="`.warnings [@user]`",
        desc="shows warning history for a member or yourself",
        section="Moderation",
        perm_tier="public",
        examples=[".warnings", ".warnings @someone"],
        params=[{"name": "user", "type": "user", "required": False, "desc": "Member to inspect. Defaults to yourself."}],
        note="staff with moderation permissions can check anyone's warning log.",
    )
    async def warnings(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        target = user or ctx.author
        if user and not await self._staff(ctx):
            return await ctx.send("-# staff only for checking others")
        warns_state = await asyncio.to_thread(_load_warns)
        entry = warns_state.get(str(ctx.guild.id), {}).get(str(target.id))
        warns = entry.get("warns", []) if entry else []
        if not warns:
            return await ctx.send(f"-# {target.display_name} is clean. no warns.", allowed_mentions=discord.AllowedMentions.none())
        lines = []
        for i, w in enumerate(reversed(warns), start=1):
            try:
                when = datetime.fromisoformat(w["at"]).strftime("%b %d")
            except Exception:
                when = "?"
            lines.append(f"`#{len(warns) - i + 1}` **{when}** — {w['reason'][:120]}")
        desc = "\n".join(lines)
        if len(desc) > 4000:
            desc = desc[:4000]
            last_nl = desc.rfind("\n")
            if last_nl > 3000:
                desc = desc[:last_nl] + "\n… truncated"
            else:
                desc = desc[:3997] + "…"
        embed = discord.Embed(
            title=f"warns — {target.display_name}"[:256],
            description=desc,
            color=get_embed_color(ctx.guild.id),
        )
        embed.set_footer(text=f"{len(warns)}/{BAN_AT} warns · {TIMEOUT_AT} = timeout · {BAN_AT} = ban")
        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Warns(bot))
