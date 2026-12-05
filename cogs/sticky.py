"""
cogs/sticky.py  —  anchored repeating channel messages, minimalist edition
(Concept from CorwinDev's stickymessages, minus the delete-every-message churn.)
"""

import asyncio
import copy
import logging
import time

import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, help_meta, is_owner_or_creator, load_json, save_json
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

STICKY_FILE = f"{DATA_DIR}/sticky.json"
STICKY_EVERY = 6          # repost after this many user messages
STALE_AFTER = 600         # ... or after 10 quiet minutes
MAX_LEN = 1000

COG_META = {
    "category": "utility",
    "label": "Sticky",
    "desc": "Anchored messages that keep returning to the bottom of a channel.",
}


def should_repost(count: int) -> bool:
    return count > 0 and count % STICKY_EVERY == 0


def sanitize_content(text: str) -> str:
    for bad in ("@everyone", "@here"):
        text = text.replace(bad, bad[0] + "\u200b" + bad[1:])
    return text[:MAX_LEN]


def _stale(conf: dict, last_ts: float | None) -> bool:
    if last_ts is None:
        return False
    return time.time() - last_ts >= STALE_AFTER


class StickyModal(ui.Modal, title="edit sticky message"):
    def __init__(self, parent_view: "StickyConfigView"):
        super().__init__()
        self.parent_view = parent_view
        cur = parent_view.get_channel_conf()
        default_val = cur.get("content", "") if cur else ""
        self.content_input = ui.TextInput(
            label="sticky message content",
            style=discord.TextStyle.paragraph,
            placeholder="read the rules before chatting...",
            default=default_val,
            required=True,
            max_length=MAX_LEN,
        )
        self.add_item(self.content_input)

    async def on_submit(self, interaction: discord.Interaction):
        val = sanitize_content(self.content_input.value.strip())
        if len(val) < 2:
            await interaction.response.send_message("-# message too short", ephemeral=True)
            return
        await interaction.response.defer()
        gid = str(self.parent_view.guild.id)
        cid_int = int(self.parent_view.channel_id)
        cid = str(cid_int)
        lock = self.parent_view.cog._locks.setdefault(cid_int, asyncio.Lock())
        async with lock:
            old_conf = (self.parent_view.cog.state.get(gid) or {}).get(cid)
            old_anchor = old_conf.get("anchor") if old_conf else None
            self.parent_view.cog.state.setdefault(gid, {})
            self.parent_view.cog.state[gid][cid] = {"content": val, "anchor": old_anchor, "since": 0}
            await self.parent_view.cog._save_async()
            ch = self.parent_view.guild.get_channel(cid_int)
            if isinstance(ch, discord.TextChannel):
                await self.parent_view.cog._repost_locked(self.parent_view.guild, ch)
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class StickyChannelPickerView(ui.View):
    def __init__(self, parent_view: "StickyConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select channel to configure sticky",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            await sel_interaction.response.defer(ephemeral=True)
            chosen = select.values[0]
            self.parent_view.channel_id = chosen.id
            await self.parent_view.refresh_panel()
            await sel_interaction.followup.send(f"-# selected <#{chosen.id}>", ephemeral=True)

        select.callback = channel_cb
        self.add_item(select)


class StickyConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "Sticky", guild: discord.Guild, channel_id: int):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.channel_id = channel_id
        self.rebuild()

    def get_channel_conf(self) -> dict | None:
        return (self.cog.state.get(str(self.guild.id)) or {}).get(str(self.channel_id))

    async def refresh_panel(self) -> None:
        self.rebuild()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        conf = self.get_channel_conf()
        active = bool(conf and conf.get("content"))
        g_entries = self.cog.state.get(str(self.guild.id)) or {}

        status_btn = toggle_button(active, self._on_toggle, text="active" if active else "off")
        top_row = title_row("**sticky messages**", accessory=status_btn)

        ch_row = setting_row(
            f"**channel**: <#{self.channel_id}>",
            f"{len(g_entries)} anchored in server",
            accessory=edit_button(self._on_pick_channel),
        )

        if active:
            raw = conf["content"].replace("\n", " ")
            preview = (raw[:70] + "…") if len(raw) > 70 else raw
            msg_row = setting_row("**message**: set", preview, accessory=edit_button(self._on_edit_message))
        else:
            msg_row = setting_row("**message**: none", "click edit to anchor a message", accessory=edit_button(self._on_edit_message))

        clear_btn = action_button("clear channel sticky", self._on_clear, disabled=not active)
        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ch_row,
            msg_row,
            sep(),
            ui.ActionRow(clear_btn),
        )
        self.add_item(container)

    async def _on_toggle(self, interaction: discord.Interaction) -> None:
        conf = self.get_channel_conf()
        if conf:
            await self._on_clear(interaction)
        else:
            await interaction.response.send_modal(StickyModal(self))

    async def _on_pick_channel(self, interaction: discord.Interaction) -> None:
        view = StickyChannelPickerView(self)
        await interaction.response.send_message("-# select a channel to inspect or edit:", view=view, ephemeral=True)

    async def _on_edit_message(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(StickyModal(self))

    async def _on_clear(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        gid = str(self.guild.id)
        cid_int = int(self.channel_id)
        cid = str(cid_int)
        lock = self.cog._locks.setdefault(cid_int, asyncio.Lock())
        async with lock:
            g_map = self.cog.state.get(gid) or {}
            conf = g_map.pop(cid, None)
            if gid in self.cog.state and not g_map:
                self.cog.state.pop(gid, None)
            self.cog.last_anchor_ts.pop(cid_int, None)
            await self.cog._save_async()
            if conf and conf.get("anchor"):
                ch = self.guild.get_channel(cid_int)
                if ch:
                    try:
                        old = await ch.fetch_message(int(conf["anchor"]))
                        await old.delete()
                    except Exception:
                        pass
        self.rebuild()
        await refresh(interaction, self)


class Sticky(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.state: dict = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self.locks = self._locks
        self._save_lock = asyncio.Lock()
        self.last_anchor_ts: dict[int, float] = {}

    async def cog_load(self):
        self.state = await asyncio.to_thread(load_json, STICKY_FILE) or {}

    def _save(self):
        save_json(STICKY_FILE, copy.deepcopy(self.state))

    async def _save_async(self):
        async with self._save_lock:
            snap = copy.deepcopy(self.state)
            await asyncio.to_thread(save_json, STICKY_FILE, snap)

    async def _repost(self, guild: discord.Guild, channel: discord.TextChannel):
        lock = self._locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            await self._repost_locked(guild, channel)

    async def _repost_locked(self, guild: discord.Guild, channel: discord.TextChannel):
        conf = self.state.get(str(guild.id), {}).get(str(channel.id))
        if not conf:
            return
        old_id = conf.get("anchor")
        if old_id:
            try:
                old = await channel.fetch_message(int(old_id))
                await old.delete()
            except Exception:
                pass
        try:
            msg = await channel.send(
                f"{sanitize_content(conf['content'])}\n-# anchored · reposts as the channel moves",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            conf["anchor"] = msg.id
            conf["since"] = 0
            self.last_anchor_ts[channel.id] = time.time()
            await self._save_async()
        except discord.Forbidden:
            log.warning("sticky: lost send perms in #%s (%s)", channel.name, guild.id)
        except Exception:
            log.exception("sticky repost failed in %s/%s", guild.id, channel.id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        gconf = self.state.get(str(message.guild.id)) or {}
        if str(message.channel.id) not in gconf:
            return
        channel = message.channel
        lock = self._locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            conf = (self.state.get(str(message.guild.id)) or {}).get(str(channel.id))
            if not conf:
                return
            conf["since"] = conf.get("since", 0) + 1
            if should_repost(conf["since"]) or _stale(conf, self.last_anchor_ts.get(channel.id)):
                conf["since"] = 0
                self.last_anchor_ts[channel.id] = time.time()
                await self._repost_locked(message.guild, channel)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.guild is None:
            return
        gid = str(message.guild.id)
        cid = str(message.channel.id)
        if cid not in (self.state.get(gid) or {}):
            return
        lock = self._locks.setdefault(message.channel.id, asyncio.Lock())
        async with lock:
            conf = (self.state.get(gid) or {}).get(cid)
            if conf and conf.get("anchor") == message.id:
                conf["anchor"] = None
                await self._save_async()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        gid = str(guild.id)
        removed = self.state.pop(gid, None)
        if removed:
            for cid in removed:
                try:
                    self.last_anchor_ts.pop(int(cid), None)
                    self._locks.pop(int(cid), None)
                except ValueError:
                    pass
            await self._save_async()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        guild = getattr(channel, "guild", None)
        if guild is None:
            return
        gid = str(guild.id)
        cid = str(channel.id)
        lock = self._locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            g_map = self.state.get(gid) or {}
            if g_map.pop(cid, None) is not None:
                if not g_map:
                    self.state.pop(gid, None)
                self.last_anchor_ts.pop(channel.id, None)
                await self._save_async()
        self._locks.pop(channel.id, None)

    async def _admin(self, ctx: commands.Context) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and perms.administrator)

    @commands.group(name="sticky", invoke_without_command=True)
    @help_meta(
        usage="`.sticky [#channel] <message>`  ·  `.sticky config`  ·  `.sticky unset [#channel]`  ·  `.sticky list`",
        desc="keeps an anchored message at the bottom of a channel",
        section="Utility",
        perm_tier="admin",
        staff=True,
        admin=True,
        discord_perms=["administrator"],
        examples=[".sticky config", ".sticky #rules read the rules before chatting", ".sticky unset #rules", ".sticky list"],
        params=[
            {"name": "channel", "type": "channel", "required": False, "desc": "Target channel; defaults to this one."},
            {"name": "message", "type": "str", "required": True, "desc": "The anchored content."},
        ],
        note="requires administrator permission. one sticky per channel. mass mentions are neutralised.",
    )
    async def sticky_group(
        self,
        ctx: commands.Context,
        channel: discord.TextChannel = None,
        *,
        content: str = None,
    ):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        target = channel or ctx.channel
        if content is None:
            cur = (self.state.get(str(ctx.guild.id)) or {}).get(str(target.id))
            if cur:
                preview = (cur["content"][:120] + "\u2026") if len(cur["content"]) > 120 else cur["content"]
                return await ctx.send(f"-# {target.mention} is anchored: **{preview}**", allowed_mentions=discord.AllowedMentions.none())
            return await ctx.send("-# nothing anchored there yet — `.sticky <#chan> <message>` to set one.")
        content = content.strip()
        if len(content) < 2:
            return await ctx.send("-# that's barely a message.")
        gid = str(ctx.guild.id)
        real = self.bot.get_channel(target.id) or target
        lock = self._locks.setdefault(target.id, asyncio.Lock())
        async with lock:
            old_conf = (self.state.get(gid) or {}).get(str(target.id))
            old_anchor = old_conf.get("anchor") if old_conf else None
            self.state.setdefault(gid, {})
            self.state[gid][str(target.id)] = {"content": sanitize_content(content), "anchor": old_anchor, "since": 0}
            await self._save_async()
            if isinstance(real, discord.TextChannel):
                await self._repost_locked(ctx.guild, real)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @sticky_group.command(name="config")
    @help_meta(
        usage="`.sticky config [#channel]`",
        desc="opens the interactive components v2 sticky message configuration panel",
        section="Utility",
        perm_tier="admin",
        staff=True,
        admin=True,
        discord_perms=["administrator"],
        examples=[".sticky config", ".sticky config #rules"],
        params=[{"name": "channel", "type": "channel", "required": False, "desc": "Channel to inspect; defaults to current."}],
        note="requires administrator permission.",
    )
    async def sticky_config(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        target = channel or ctx.channel
        view = StickyConfigView(ctx.author.id, self, ctx.guild, target.id)
        await send_panel(ctx, view)

    @sticky_group.command(name="unset")
    @help_meta(
        usage="`.sticky unset [#channel]`",
        desc="removes the anchored message from a channel",
        section="Utility",
        perm_tier="admin",
        staff=True,
        admin=True,
        discord_perms=["administrator"],
        examples=[".sticky unset #rules"],
        params=[{"name": "channel", "type": "channel", "required": False, "desc": "Defaults to current channel."}],
        note="requires administrator permission. deletes the existing anchor when found.",
    )
    async def sticky_unset(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        target = channel or ctx.channel
        gid = str(ctx.guild.id)
        lock = self._locks.setdefault(target.id, asyncio.Lock())
        async with lock:
            g_map = self.state.get(gid) or {}
            conf = g_map.pop(str(target.id), None)
            if gid in self.state and not g_map:
                self.state.pop(gid, None)
            self.last_anchor_ts.pop(target.id, None)
            await self._save_async()
            if not conf:
                return await ctx.send("-# nothing was anchored there.")
            anchor_id = conf.get("anchor")
            if anchor_id:
                try:
                    old = await target.fetch_message(int(anchor_id))
                    await old.delete()
                except Exception:
                    pass
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @sticky_group.command(name="list")
    @help_meta(
        usage="`.sticky list`",
        desc="lists every anchored channel on this server",
        section="Utility",
        perm_tier="admin",
        staff=True,
        admin=True,
        discord_perms=["administrator"],
        examples=[".sticky list"],
        params=[],
        note="requires administrator permission.",
    )
    async def sticky_list(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        entries = self.state.get(str(ctx.guild.id)) or {}
        if not entries:
            return await ctx.send("-# no anchors anywhere.")
        lines = []
        for cid, conf in entries.items():
            ch = ctx.guild.get_channel(int(cid))
            name = ch.mention if ch else f"<#{cid}>"
            preview = conf["content"][:60].replace("\n", " ")
            lines.append(f"· {name} — {preview}")
        out = "\n".join(lines)
        if len(out) > 1950:
            out = out[:1947] + "..."
        await ctx.send(out, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(Sticky(bot))
