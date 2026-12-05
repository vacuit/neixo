"""
cogs/milestones.py  —  member count milestone cards
"""

import asyncio
import io
import logging

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta, is_owner_or_creator, load_json, safe_fetch_bytes, save_json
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

log = logging.getLogger(__name__)

MILESTONES_FILE = f"{DATA_DIR}/milestones.json"

MILESTONES = [50, 100, 150, 200, 250, 300, 400, 500, 750, 1000, 1500, 2000, 2500, 3000, 4000, 5000]

COG_META = {
    "category": "admin",
    "label": "Admin",
    "desc": "Member milestone celebration cards and announcements.",
}


def _render_milestone_card(
    icon_bytes: bytes | None,
    guild_name: str,
    count: int,
) -> io.BytesIO:
    from PIL import Image, ImageDraw
    from cogs.serverstats import _load_font, _make_glass_backdrop

    W, H = 900, 500
    bg = _make_glass_backdrop(icon_bytes, W, H, dark_tint=0.55, blur_radius=20)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 35
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    title_font = _load_font(64, bold=True)
    sub_font = _load_font(26, bold=False)

    title_font.draw(draw, (W // 2, 165), f"{count:,}", fill=(255, 255, 255, 255), anchor="mm")
    sub_font.draw(draw, (W // 2, 245), "members!", fill=(225, 230, 240, 220), anchor="mm")
    sub_font.draw(draw, (W // 2, 315), guild_name[:45], fill=(160, 165, 175, 180), anchor="mm")

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=92)
    buf.seek(0)
    return buf


class MilestoneChannelPickerView(ui.View):
    def __init__(self, parent_view: "MilestoneConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select milestone announcement channel",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            await sel_interaction.response.defer(ephemeral=True)
            chosen = select.values[0]
            count = self.parent_view.guild.member_count or len(getattr(self.parent_view.guild, "members", []))
            passed = [m for m in MILESTONES if m <= count]
            gid = str(self.parent_view.guild.id)
            async with self.parent_view.cog._milestone_lock:
                state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
                prev_last = (state.get(gid) or {}).get("last", 0)
                conf = {
                    "channel_id": str(chosen.id),
                    "last": max(prev_last, max(passed, default=0)),
                    "enabled": True,
                }
                state[gid] = conf
                await asyncio.to_thread(save_json, MILESTONES_FILE, state)
            await self.parent_view.refresh_panel(conf)
            await sel_interaction.followup.send(f"-# milestone channel set to <#{chosen.id}>", ephemeral=True)

        select.callback = channel_cb
        self.add_item(select)


class MilestoneConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "Milestones", guild: discord.Guild, conf: dict | None = None):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self._conf: dict | None = conf
        self.rebuild(self._conf)

    async def refresh_panel(self, conf: dict | None = None) -> None:
        if conf is None:
            state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
            conf = state.get(str(self.guild.id))
        self.rebuild(conf)
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self, conf: dict | None = None) -> None:
        self.clear_items()
        if conf is not None:
            self._conf = conf
        conf = self._conf
        cid = conf.get("channel_id") if conf else None
        enabled = bool(conf and conf.get("enabled", True) and cid)

        master_btn = toggle_button(enabled, self._on_master_toggle, text="on" if enabled else "off")
        top_row = title_row("**milestone cards**", accessory=master_btn)

        count = self.guild.member_count or len(getattr(self.guild, "members", []))
        next_target = next((m for m in MILESTONES if m > count), MILESTONES[-1])
        last_hit = conf.get("last", 0) if conf else 0

        ch_label = f"<#{cid}>" if cid else "none"
        ch_sub = f"current: {count:,} · next goal: {next_target:,} · last: {last_hit:,}"
        ch_row = setting_row(f"**channel**: {ch_label}", ch_sub, accessory=edit_button(self._on_edit_channel))

        preview_btn = action_button("preview milestone card", self._on_preview)
        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ch_row,
            sep(),
            ui.ActionRow(preview_btn),
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        gid = str(self.guild.id)
        updated_conf = None
        async with self.cog._milestone_lock:
            state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
            conf = state.get(gid)
            if conf and conf.get("channel_id"):
                conf["enabled"] = not bool(conf.get("enabled", True))
                state[gid] = conf
                await asyncio.to_thread(save_json, MILESTONES_FILE, state)
                updated_conf = dict(conf)
        if updated_conf is not None:
            self.rebuild(updated_conf)
            await refresh(interaction, self)
            return
        await interaction.response.send_message(
            "-# select a channel to enable milestone cards:",
            view=MilestoneChannelPickerView(self),
            ephemeral=True,
        )

    async def _on_edit_channel(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select a channel for milestone announcements:",
            view=MilestoneChannelPickerView(self),
            ephemeral=True,
        )

    async def _on_preview(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        count = self.guild.member_count or len(getattr(self.guild, "members", []))
        next_target = next((m for m in MILESTONES if m >= count), MILESTONES[-1])
        icon_bytes = None
        try:
            if self.guild.icon:
                session = self.cog._http_session
                if session is None or session.closed:
                    session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
                    self.cog._http_session = session
                icon_bytes = await safe_fetch_bytes(self.guild.icon.url, session=session, timeout=8)
        except Exception:
            pass
        buf = await asyncio.to_thread(_render_milestone_card, icon_bytes, self.guild.name, next_target)
        await interaction.followup.send(
            content=f"-# preview: **{next_target:,}** members milestone",
            file=discord.File(fp=buf, filename="milestone.png"),
            ephemeral=True,
        )


class Milestones(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._milestone_lock = asyncio.Lock()
        self._guild_locks: dict[int, asyncio.Lock] = {}
        self._http_session: aiohttp.ClientSession | None = None
        self._pending_hits: dict[int, list[int]] = {}

    def _get_guild_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    async def cog_load(self):
        self._http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))

    async def cog_unload(self):
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()

    async def _admin(self, ctx) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and perms.administrator)

    @commands.group(name="milestone", aliases=["milestones"], invoke_without_command=True)
    @help_meta(
        usage="`.milestone <#channel>`  ·  `.milestone config`  ·  `.milestone off`  ·  `.milestone status`",
        desc="Automatically posts a celebratory dark milestone card when the server reaches member goals (100, 250, 500...).",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".milestone config", ".milestone #announcements", ".milestone status", ".milestone off"],
        params=[{"name": "channel", "type": "channel", "required": False, "desc": "Channel to send milestone cards to (enables milestones)."}],
        note="Requires Administrator or Manage Server permission.",
    )
    async def milestone(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if channel is not None:
            return await self.milestone_set(ctx, channel)
        await ctx.send("-# milestone commands: `.milestone config` · `.milestone <#channel>` · `.milestone off` · `.milestone status`")

    @milestone.command(name="config")
    @help_meta(
        usage="`.milestone config`",
        desc="Opens the interactive Components V2 configuration panel for milestone celebration cards.",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".milestone config"],
        params=[],
        note="Requires Administrator permission.",
    )
    async def milestone_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
        conf = state.get(str(ctx.guild.id))
        view = MilestoneConfigView(ctx.author.id, self, ctx.guild, conf=conf)
        await send_panel(ctx, view)

    @milestone.command(name="off")
    @help_meta(
        usage="`.milestone off`",
        desc="Disables milestone celebration cards in the server.",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".milestone off"],
        params=[],
        note="Requires Administrator permission.",
    )
    async def milestone_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        async with self._milestone_lock:
            state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
            conf = state.get(str(ctx.guild.id))
            if conf:
                conf["enabled"] = False
                await asyncio.to_thread(save_json, MILESTONES_FILE, state)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @milestone.command(name="status")
    @help_meta(
        usage="`.milestone status`",
        desc="Shows whether milestone celebration cards are enabled and which channel they post to.",
        section="Server Management",
        perm_tier="public",
        examples=[".milestone status"],
        params=[],
        note="Available to all members.",
    )
    async def milestone_status(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
        conf = state.get(str(ctx.guild.id))
        if not conf or not conf.get("enabled", True) or not conf.get("channel_id"):
            return await ctx.send("-# milestone cards are off. `.milestone #channel` to turn on.")
        ch = ctx.guild.get_channel(int(conf["channel_id"]))
        await ctx.send(f"-# milestone cards on in {ch.mention if ch else conf['channel_id']}.")

    @milestone.command(name="set", aliases=["on"])
    @help_meta(
        usage="`.milestone set <#channel>`",
        desc="Turns on milestone celebration cards and sets the announcement channel.",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".milestone set #announcements", ".milestone on #general"],
        params=[{"name": "channel", "type": "channel", "required": True, "desc": "Channel to post milestone cards to."}],
        note="Requires Administrator or Manage Server permission.",
    )
    async def milestone_set(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        if channel is None:
            return await ctx.send("-# usage: `.milestone #channel`")
        perms = channel.permissions_for(ctx.guild.me or ctx.guild.get_member(self.bot.user.id))
        if not perms.send_messages or not perms.attach_files:
            return await ctx.send("-# I need send_messages + attach_files in that channel.")
        count = ctx.guild.member_count
        if count is None or not ctx.guild.chunked:
            try:
                if not ctx.guild.chunked:
                    await ctx.guild.chunk(cache=True)
                count = ctx.guild.member_count or len(ctx.guild.members)
            except Exception:
                count = len(ctx.guild.members)
        else:
            count = count or len(ctx.guild.members)
        passed = [m for m in MILESTONES if m <= count]
        async with self._milestone_lock:
            state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
            prev_last = (state.get(str(ctx.guild.id)) or {}).get("last", 0)
            state[str(ctx.guild.id)] = {
                "channel_id": str(channel.id),
                "last": max(prev_last, max(passed, default=0)),
                "enabled": True,
            }
            await asyncio.to_thread(save_json, MILESTONES_FILE, state)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        gid = member.guild.id
        count = member.guild.member_count
        if count is None or not member.guild.chunked:
            count = len(member.guild.members)
            if not member.guild.chunked and count < 50:
                try:
                    await member.guild.chunk(cache=True)
                    count = member.guild.member_count or len(member.guild.members)
                except Exception:
                    pass

        async with self._get_guild_lock(gid):
            async with self._milestone_lock:
                state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
                conf = state.get(str(gid))
                if not conf or not conf.get("enabled", True) or not conf.get("channel_id"):
                    return
                channel_id = conf["channel_id"]
                last = conf.get("last", 0)

            channel = member.guild.get_channel(int(channel_id))
            if channel is None:
                return
            hits = [m for m in MILESTONES if last < m <= count]
            if not hits:
                return

            icon_bytes = None
            try:
                if member.guild.icon:
                    session = self._http_session
                    if session is None or session.closed:
                        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
                        self._http_session = session
                    icon_bytes = await safe_fetch_bytes(member.guild.icon.url, session=session, timeout=8)
            except Exception:
                pass

            for h in hits:
                try:
                    buf = await asyncio.to_thread(_render_milestone_card, icon_bytes, member.guild.name, h)
                    await channel.send(
                        f"we hit **{h:,}** members!",
                        file=discord.File(fp=buf, filename="milestone.png"),
                    )
                    async with self._milestone_lock:
                        fresh_state = await asyncio.to_thread(load_json, MILESTONES_FILE) or {}
                        fresh_conf = fresh_state.get(str(gid))
                        if fresh_conf is not None and h > fresh_conf.get("last", 0):
                            fresh_conf["last"] = h
                            fresh_state[str(gid)] = fresh_conf
                            await asyncio.to_thread(save_json, MILESTONES_FILE, fresh_state)
                    if len(hits) > 1:
                        await asyncio.sleep(0.5)
                except discord.HTTPException:
                    pass
                except Exception as e:
                    log.warning(f"milestone send failed: {e}")
                    break

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        pass


async def setup(bot: commands.Bot):
    await bot.add_cog(Milestones(bot))
