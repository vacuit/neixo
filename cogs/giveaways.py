"""
cogs/giveaways.py  —  reaction-based giveaways
"""

import asyncio
import copy
import logging
import random
import re
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from utils import DATA_DIR, help_meta, is_owner_or_creator, load_json_strict, save_json_strict
from v2ui import action_button, panel, refresh, send_panel, sep, title_row

log = logging.getLogger(__name__)

GIVEAWAYS_FILE = f"{DATA_DIR}/giveaways.json"
ENTRY_EMOJI = "\U0001f389"  # 🎉

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Reaction-based giveaways with automatic winner selection.",
}

_giveaways_lock = asyncio.Lock()


def _load_giveaways() -> dict:
    try:
        data = load_json_strict(GIVEAWAYS_FILE)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("failed to load giveaways")
        return {}


def _save_giveaways(state: dict) -> None:
    save_json_strict(GIVEAWAYS_FILE, state)

def _has_giveaway_perms(ctx) -> bool:
    if is_owner_or_creator(ctx):
        return True
    perms = getattr(ctx.author, "guild_permissions", None)
    return bool(perms and (perms.administrator or perms.manage_guild))


class GiveawayView(discord.ui.LayoutView):
    def __init__(
        self,
        guild_id: int,
        prize: str,
        end_ts: int,
        host_id: int,
        host_name: str,
        ended: bool = False,
        cancelled: bool = False,
        entrants: set[int] | list[int] | None = None,
        msg_id: int | None = None,
    ):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.prize = prize
        self.end_ts = end_ts
        self.host_id = host_id
        self.host_name = host_name
        self.ended = ended
        self.cancelled = cancelled
        self.entrants = set(entrants or [])
        self.msg_id = msg_id
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        if self.cancelled:
            children: list[discord.ui.Item] = [
                title_row("**giveaway cancelled**"),
                sep(),
                discord.ui.TextDisplay(f"**{self.prize}**\n-# hosted by {self.host_name}"),
            ]
        elif self.ended:
            children = [
                title_row("**giveaway ended**"),
                sep(),
                discord.ui.TextDisplay(f"prize: **{self.prize}**\n-# hosted by {self.host_name}"),
            ]
        else:
            btn = action_button(
                f"enter ({len(self.entrants)})",
                self._on_enter,
                style=discord.ButtonStyle.secondary,
                custom_id="giveaway_enter_btn",
            )
            children = [
                title_row("**giveaway**"),
                sep(),
                discord.ui.TextDisplay(
                    f"prize: **{self.prize}**\nends: <t:{self.end_ts}:R>\n-# hosted by {self.host_name} · click enter or react"
                ),
                sep(),
                discord.ui.ActionRow(btn),
            ]

        self.add_item(panel(self.guild_id, *children))

    async def _on_enter(self, interaction: discord.Interaction):
        if self.ended or self.cancelled:
            return await interaction.response.send_message("-# giveaway has ended", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        uid = interaction.user.id
        gid = str(self.guild_id or interaction.guild_id or 0)
        msg_id_str = str(self.msg_id or (interaction.message.id if interaction.message else 0))

        need_refresh = False
        reply_text = ""
        async with _giveaways_lock:
            state = await asyncio.to_thread(_load_giveaways)
            g = state.get(gid, {}).get(msg_id_str)
            if not g:
                reply_text = "-# giveaway not found"
            elif g.get("ended") or g.get("cancelled"):
                self.ended = bool(g.get("ended"))
                self.cancelled = bool(g.get("cancelled"))
                self.rebuild()
                need_refresh = True
                reply_text = "-# giveaway has ended"
            elif uid == int(g.get("host_id") or 0):
                reply_text = "-# hosts can't enter their own giveaway"
            else:
                cur_entrants = set(g.get("entrants", []))
                if uid in cur_entrants:
                    cur_entrants.remove(uid)
                    reply_text = "-# left giveaway"
                else:
                    cur_entrants.add(uid)
                    reply_text = "-# entered giveaway"
                self.entrants = cur_entrants
                g["entrants"] = list(cur_entrants)
                await asyncio.to_thread(_save_giveaways, copy.deepcopy(state))
                self.rebuild()
                need_refresh = True

        if need_refresh:
            try:
                await refresh(interaction, self)
            except discord.HTTPException:
                pass
        await interaction.followup.send(reply_text, ephemeral=True)


class Giveaways(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._tasks: dict[str, asyncio.Task] = {}

    async def cog_load(self):
        asyncio.create_task(self._startup_recovery())

    async def _startup_recovery(self):
        try:
            await self.bot.wait_until_ready()
        except Exception as e:
            log.debug(f"startup wait_until_ready skipped: {e}")
            return
        state = await asyncio.to_thread(_load_giveaways)
        for gid, gs in state.items():
            for mid, g in gs.items():
                if g.get("ended") or g.get("cancelled"):
                    continue
                try:
                    end = datetime.fromisoformat(g["end_iso"])
                    guild_id_int = int(gid)
                    msg_id_int = int(mid)
                except Exception:
                    continue
                host_id = int(g.get("host_id") or 0)
                host_name = "host"
                guild_obj = self.bot.get_guild(guild_id_int)
                if guild_obj and host_id:
                    m = guild_obj.get_member(host_id)
                    if m:
                        host_name = m.display_name
                view = GiveawayView(
                    guild_id=guild_id_int,
                    prize=g.get("prize", "giveaway"),
                    end_ts=int(end.timestamp()),
                    host_id=host_id,
                    host_name=host_name,
                    entrants=g.get("entrants", []),
                    msg_id=msg_id_int,
                )
                try:
                    self.bot.add_view(view, message_id=msg_id_int)
                except Exception:
                    pass
                delay = (end - datetime.now(timezone.utc)).total_seconds()
                key = f"{gid}:{mid}"
                if delay <= 0:
                    asyncio.create_task(self._finish(guild_id_int, msg_id_int))
                else:
                    self._tasks[key] = asyncio.create_task(self._wait_and_finish(delay, guild_id_int, msg_id_int))

    def cog_unload(self):
        for t in self._tasks.values():
            if not t.done():
                t.cancel()
        self._tasks.clear()

    async def _wait_and_finish(self, delay: float, guild_id: int, msg_id: int):
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        await self._finish(guild_id, msg_id)

    async def _finish(self, guild_id: int, msg_id: int):
        key = f"{guild_id}:{msg_id}"
        self._tasks.pop(key, None)
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            try:
                guild = await self.bot.fetch_guild(guild_id)
            except Exception:
                guild = None
        if guild is None:
            return

        state = await asyncio.to_thread(_load_giveaways)
        g = state.get(str(guild_id), {}).get(str(msg_id))
        if not g or g.get("ended") or g.get("cancelled"):
            return

        channel = guild.get_channel(int(g["channel_id"]))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(g["channel_id"]))
            except Exception:
                channel = None
        if channel is None:
            return
        try:
            message = await channel.fetch_message(msg_id)
        except discord.HTTPException:
            return

        async with _giveaways_lock:
            state = await asyncio.to_thread(_load_giveaways)
            g = state.get(str(guild_id), {}).get(str(msg_id))
            if not g or g.get("ended") or g.get("cancelled"):
                return
            g["ended"] = True
            await asyncio.to_thread(_save_giveaways, copy.deepcopy(state))

        winner = None
        # Combine button entrants and reaction entrants
        all_entrant_ids = set(g.get("entrants", []))
        try:
            entry_reaction = next((r for r in message.reactions if str(r.emoji) == ENTRY_EMOJI), None)
            if entry_reaction:
                async for u in entry_reaction.users(limit=None):
                    if not u.bot:
                        all_entrant_ids.add(u.id)
        except Exception:
            pass

        host_id = int(g.get("host_id") or 0)
        eligible_ids = [uid for uid in all_entrant_ids if uid != host_id]
        if eligible_ids:
            picked_id = random.choice(eligible_ids)
            winner = guild.get_member(picked_id)
            if not winner:
                try:
                    winner = await self.bot.fetch_user(picked_id)
                except Exception:
                    pass

        # resolve host display name
        host_name = f"host {host_id}" if host_id else "host"
        if host_id:
            try:
                host_member = guild.get_member(host_id)
                if host_member:
                    host_name = host_member.display_name
                else:
                    try:
                        host_user = await self.bot.fetch_user(host_id)
                        if host_user:
                            host_name = host_user.display_name
                    except Exception:
                        pass
            except Exception:
                pass

        end_ts = 0
        try:
            end_ts = int(datetime.fromisoformat(g["end_iso"]).timestamp())
        except Exception:
            pass

        view = GiveawayView(
            guild_id=guild_id,
            prize=g["prize"],
            end_ts=end_ts,
            host_id=host_id,
            host_name=host_name,
            ended=True,
            msg_id=msg_id,
        )
        try:
            await message.edit(view=view)
        except discord.HTTPException:
            pass
        if winner:
            await channel.send(
                f"{winner.mention} won **{g['prize']}** (giveaway by <@{g['host_id']}>)",
                allowed_mentions=discord.AllowedMentions(users=[winner]),
            )
        else:
            await channel.send(f"-# no eligible entries for **{g['prize']}**.", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="giveaway")
    @help_meta(
        usage="`.giveaway <duration> <prize>`",
        desc="starts a reaction-based giveaway and picks a winner when it ends",
        section="Utility",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".giveaway 1h Discord Nitro", ".giveaway 2d VIP Role", ".giveaway 30m 500 Credits"],
        params=[
            {"name": "duration", "type": "str", "required": True, "desc": "Duration string: `30m`, `2h`, `1d`, `1w`."},
            {"name": "prize", "type": "str", "required": True, "desc": "Name or description of the giveaway prize."},
        ],
        note="requires administrator or manage server permission.",
    )
    async def giveaway(self, ctx: commands.Context, duration: str = None, *, prize: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not _has_giveaway_perms(ctx):
            return await ctx.send("-# no perms")
        if not duration or not prize:
            return await ctx.send("-# usage: `.giveaway <duration> <prize>` — e.g. `.giveaway 1h nitro`")
        secs = _parse_duration(duration)
        if not secs:
            return await ctx.send("-# couldn't parse that duration. try `30m`, `2h`, `1d`, `1w`")
        if secs < 60:
            return await ctx.send("-# giveaways need at least a minute")

        end = datetime.now(timezone.utc) + timedelta(seconds=secs)
        end_ts = int(end.timestamp())
        prize_clean = prize.strip()[:100]

        view = GiveawayView(
            guild_id=ctx.guild.id,
            prize=prize_clean,
            end_ts=end_ts,
            host_id=ctx.author.id,
            host_name=ctx.author.display_name,
        )
        try:
            msg = await send_panel(ctx, view)
            if not msg:
                return
            view.msg_id = msg.id
            await msg.add_reaction(ENTRY_EMOJI)
        except discord.HTTPException:
            return await ctx.send("-# couldn't start the giveaway (missing perms?)")

        async with _giveaways_lock:
            state = await asyncio.to_thread(_load_giveaways)
            state.setdefault(str(ctx.guild.id), {})[str(msg.id)] = {
                "channel_id": str(ctx.channel.id),
                "prize": prize_clean,
                "end_iso": end.isoformat(),
                "host_id": ctx.author.id,
                "ended": False,
                "entrants": [],
            }
            await asyncio.to_thread(_save_giveaways, copy.deepcopy(state))
        try:
            self.bot.add_view(view, message_id=msg.id)
        except Exception:
            pass
        key = f"{ctx.guild.id}:{msg.id}"
        self._tasks[key] = asyncio.create_task(self._wait_and_finish(secs, ctx.guild.id, msg.id))

    @commands.command(name="giveawaycancel")
    @help_meta(
        usage="`.giveawaycancel`",
        desc="cancels the most recent active giveaway in the current channel",
        section="Utility",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".giveawaycancel"],
        params=[],
        note="requires administrator or manage server permission.",
    )
    async def giveaway_cancel(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not _has_giveaway_perms(ctx):
            return await ctx.send("-# no perms")
        async with _giveaways_lock:
            state = await asyncio.to_thread(_load_giveaways)
            gs = state.get(str(ctx.guild.id), {})
            active = [
                (mid, g) for mid, g in gs.items()
                if not g.get("ended") and not g.get("cancelled") and str(g.get("channel_id")) == str(ctx.channel.id)
            ]
            if not active:
                return await ctx.send("-# no active giveaway in this channel")
            mid, g = max(active, key=lambda x: x[1]["end_iso"])
            g["ended"] = True
            g["cancelled"] = True
            await asyncio.to_thread(_save_giveaways, copy.deepcopy(state))
        key = f"{ctx.guild.id}:{mid}"
        t = self._tasks.pop(key, None)
        if t and not t.done():
            t.cancel()
        try:
            msg = await ctx.channel.fetch_message(int(mid))
            host_id = int(g.get("host_id") or 0)
            host_member = ctx.guild.get_member(host_id)
            host_name = host_member.display_name if host_member else "host"
            end_ts = 0
            try:
                end_ts = int(datetime.fromisoformat(g["end_iso"]).timestamp())
            except Exception:
                pass
            view = GiveawayView(
                guild_id=ctx.guild.id,
                prize=g["prize"],
                end_ts=end_ts,
                host_id=host_id,
                host_name=host_name,
                cancelled=True,
                msg_id=int(mid),
            )
            await msg.edit(view=view)
        except discord.HTTPException:
            pass
        await ctx.send("-# giveaway cancelled")

    @commands.command(name="reroll", aliases=["greroll"])
    @help_meta(
        usage="`.reroll [message_id]`",
        desc="picks a new winner for an ended giveaway in this channel",
        section="Utility",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".reroll", ".reroll 123456789012345678"],
        params=[
            {"name": "message_id", "type": "int", "required": False, "desc": "Message ID of the ended giveaway. Defaults to latest in channel."},
        ],
        note="requires administrator or manage server permission",
    )
    async def reroll(self, ctx: commands.Context, message_id: int = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not _has_giveaway_perms(ctx):
            return await ctx.send("-# no perms")

        state = await asyncio.to_thread(_load_giveaways)
        gs = state.get(str(ctx.guild.id), {})

        if message_id:
            g = gs.get(str(message_id))
            mid = message_id
            if not g:
                return await ctx.send("-# giveaway not found")
            if g.get("cancelled"):
                return await ctx.send("-# giveaway was cancelled")
            if not g.get("ended"):
                return await ctx.send("-# giveaway hasn't ended yet")
        else:
            ended_in_ch = [
                (int(m), g) for m, g in gs.items()
                if g.get("ended") and not g.get("cancelled") and str(g.get("channel_id")) == str(ctx.channel.id)
            ]
            if not ended_in_ch:
                return await ctx.send("-# no ended giveaways in this channel")
            mid, g = max(ended_in_ch, key=lambda x: x[1].get("end_iso", ""))

        channel = ctx.guild.get_channel(int(g["channel_id"]))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(g["channel_id"]))
            except Exception:
                channel = None
        if channel is None:
            return await ctx.send("-# giveaway channel not found")

        try:
            message = await channel.fetch_message(mid)
        except discord.HTTPException:
            return await ctx.send("-# could not fetch giveaway message")

        all_entrant_ids = set(g.get("entrants", []))
        try:
            entry_reaction = next((r for r in message.reactions if str(r.emoji) == ENTRY_EMOJI), None)
            if entry_reaction:
                async for u in entry_reaction.users(limit=None):
                    if not u.bot:
                        all_entrant_ids.add(u.id)
        except Exception:
            pass

        host_id = int(g.get("host_id") or 0)
        eligible_ids = [uid for uid in all_entrant_ids if uid != host_id]
        winner = None
        if eligible_ids:
            picked_id = random.choice(eligible_ids)
            winner = ctx.guild.get_member(picked_id)
            if not winner:
                try:
                    winner = await self.bot.fetch_user(picked_id)
                except Exception:
                    pass

        if not winner:
            return await ctx.send(f"-# no eligible entries for **{g.get('prize', 'giveaway')}**")

        await channel.send(
            f"new winner: {winner.mention} won **{g.get('prize', 'giveaway')}** (giveaway by <@{g.get('host_id')}>)",
            allowed_mentions=discord.AllowedMentions(users=[winner]),
        )

    _end_giveaway = _finish



def _parse_duration(s: str) -> int | None:
    m = re.match(r"^(\d+)([smhdw])$", s.strip().lower())
    if not m:
        return None
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    return int(m.group(1)) * units[m.group(2)]


async def setup(bot: commands.Bot):
    await bot.add_cog(Giveaways(bot))
