"""
cogs/counting.py  —  counting channel game
"""

import asyncio
import copy
import logging

import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, help_meta, is_owner_or_creator, load_json, save_json
from v2ui import (
    OwnedLayoutView,
    action_button,
    check_limits,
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

COUNTING_FILE = f"{DATA_DIR}/counting.json"

COG_META = {
    "category": "minigames",
    "label": "Mini-Games",
    "desc": "Channel counting game with automated turn validation and streak tracking.",
}


class CountingChannelPickerView(ui.View):
    def __init__(self, parent_view: "CountingConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select counting channel",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            gid = str(self.parent_view.guild.id)
            async with self.parent_view.cog._get_lock(gid):
                conf = self.parent_view.cog._state.setdefault(
                    gid, {"channel": str(chosen.id), "current": 0, "last_user": None, "scores": {}}
                )
                conf["channel"] = str(chosen.id)
                await self.parent_view.cog._save_async()
            await sel_interaction.response.send_message(f"-# counting channel set to <#{chosen.id}>", ephemeral=True)
            await self.parent_view.refresh_panel()

        select.callback = channel_cb
        self.add_item(select)


class CountingRolePickerView(ui.View):
    def __init__(self, parent_view: "CountingConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.RoleSelect(placeholder="select fail role (assigned on miscount)")

        async def role_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            gid = str(self.parent_view.guild.id)
            async with self.parent_view.cog._get_lock(gid):
                conf = self.parent_view.cog._state.get(gid)
                if not conf:
                    await sel_interaction.response.send_message("-# set a counting channel first", ephemeral=True)
                    return
                conf["fail_role"] = str(chosen.id)
                await self.parent_view.cog._save_async()
            await sel_interaction.response.send_message(f"-# fail role set to <@&{chosen.id}>", ephemeral=True)
            await self.parent_view.refresh_panel()

        select.callback = role_cb
        self.add_item(select)

        clear_btn = ui.Button(label="clear fail role", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            gid = str(self.parent_view.guild.id)
            async with self.parent_view.cog._get_lock(gid):
                conf = self.parent_view.cog._state.get(gid)
                if conf:
                    conf.pop("fail_role", None)
                    await self.parent_view.cog._save_async()
            await btn_interaction.response.send_message("-# fail role cleared", ephemeral=True)
            await self.parent_view.refresh_panel()

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class CountingConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "Counting", guild: discord.Guild):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.rebuild()

    async def refresh_panel(self) -> None:
        self.rebuild()
        check_limits(self)
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        conf = self.cog._state.get(str(self.guild.id))
        active = bool(conf and conf.get("channel"))

        master_btn = toggle_button(active, self._on_master_toggle, text="on" if active else "off")
        top_row = title_row("**counting game**", accessory=master_btn)

        cid = conf.get("channel") if conf else None
        ch_label = f"<#{cid}>" if cid else "none"
        cur_count = conf.get("current", 0) if conf else 0
        ch_sub = f"current count: {cur_count} · best: { max(cur_count, int(conf.get('high_score', cur_count))) if conf else 0 }"
        ch_row = setting_row(f"**channel**: {ch_label}", ch_sub, accessory=edit_button(self._on_edit_channel))

        fid = conf.get("fail_role") if conf else None
        role_label = f"<@&{fid}>" if fid else "off"
        role_row = setting_row(
            f"**fail role**: {role_label}",
            "assigned when a member breaks the count",
            accessory=edit_button(self._on_edit_role),
        )

        reset_btn = action_button("reset counter to 0", self._on_reset_count, disabled=not active)
        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ch_row,
            role_row,
            sep(),
            ui.ActionRow(reset_btn),
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        gid = str(self.guild.id)
        conf = self.cog._state.get(gid)
        if conf and conf.get("channel"):
            async with self.cog._get_lock(gid):
                self.cog._state.pop(gid, None)
                await self.cog._save_async()
            self.rebuild()
            await refresh(interaction, self)
        else:
            await interaction.response.send_message(
                "-# select a counting channel first:",
                view=CountingChannelPickerView(self),
                ephemeral=True,
            )

    async def _on_edit_channel(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select a counting channel:",
            view=CountingChannelPickerView(self),
            ephemeral=True,
        )

    async def _on_edit_role(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select or clear the fail role:",
            view=CountingRolePickerView(self),
            ephemeral=True,
        )

    async def _on_reset_count(self, interaction: discord.Interaction) -> None:
        gid = str(self.guild.id)
        async with self.cog._get_lock(gid):
            conf = self.cog._state.get(gid)
            if conf:
                conf["current"] = 0
                conf["last_user"] = None
                await self.cog._save_async()
        self.rebuild()
        await refresh(interaction, self)


class Counting(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._state: dict[str, dict] = {}
        self._guild_locks: dict[str, asyncio.Lock] = {}
        self._save_lock = asyncio.Lock()

    def _get_lock(self, gid: str) -> asyncio.Lock:
        lock = self._guild_locks.get(gid)
        if lock is None:
            lock = self._guild_locks[gid] = asyncio.Lock()
        return lock

    async def cog_load(self):
        self._state = await asyncio.to_thread(load_json, COUNTING_FILE) or {}
        for g in self._state.values():
            g.setdefault("scores", {})

    def _save(self):
        save_json(COUNTING_FILE, self._state)

    async def _save_async(self):
        snapshot = copy.deepcopy(self._state)
        async with self._save_lock:
            await asyncio.to_thread(save_json, COUNTING_FILE, snapshot)

    @commands.group(name="counting", invoke_without_command=True)
    @help_meta(
        usage="`.counting <#channel>`  ·  `.counting config`  ·  `.counting off`",
        desc="Turns a channel into an interactive counting game where numbers must increment by 1.",
        section="Mini-Games",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".counting config", ".counting #counting", ".counting off", ".counting"],
        params=[
            {
                "name": "channel",
                "type": "channel",
                "required": False,
                "desc": "Channel to designate for counting, or omit to check current count status.",
            },
        ],
        note="Wrong numbers or consecutive turns by the same user resets the counter to 0.",
    )
    async def counting(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if channel is not None and not isinstance(channel, discord.TextChannel):
            return await ctx.send("-# please mention a text channel (e.g. #counting), not a voice or thread.")
        gid = str(ctx.guild.id)
        if channel is None:
            cur = self._state.get(gid)
            if not cur:
                return await ctx.send("-# no counting channel set. `.counting #channel` to start.")
            ch = ctx.guild.get_channel(int(cur["channel"]))
            return await ctx.send(
                f"-# counting is on in {ch.mention if ch else cur['channel']} — current count: **{cur['current']}**"
            )
        if not is_owner_or_creator(ctx) and not getattr(getattr(ctx.author, "guild_permissions", None), "administrator", False):
            return await ctx.send("-# admin only")
        if channel.id == ctx.channel.id:
            return await ctx.send("-# can't use this channel, it'd be chaos")

        existing = self._state.get(gid, {})
        scores = dict(existing.get("scores", {}))
        async with self._get_lock(gid):
            self._state[gid] = {"channel": str(channel.id), "current": 0, "last_user": None, "scores": scores}
            await self._save_async()
        await ctx.send(f"-# counting game on in {channel.mention}. start at **1**.")

    @counting.error
    async def counting_error(self, ctx, error):
        if isinstance(error, commands.BadArgument):
            await ctx.send("-# invalid channel. please mention a text channel (e.g. #counting).")
        elif isinstance(error, commands.ChannelNotFound):
            await ctx.send("-# channel not found. please mention a valid text channel.")
        else:
            raise error

    @counting.command(name="config")
    @help_meta(
        usage="`.counting config`",
        desc="Opens the interactive Components V2 configuration panel for the counting game.",
        section="Mini-Games",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".counting config"],
        params=[],
        note="Requires Administrator permission.",
    )
    async def counting_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not is_owner_or_creator(ctx) and not getattr(getattr(ctx.author, "guild_permissions", None), "administrator", False):
            return await ctx.send("-# admin only")
        view = CountingConfigView(ctx.author.id, self, ctx.guild)
        await send_panel(ctx, view)

    @counting.command(name="off")
    @help_meta(
        usage="`.counting off`",
        desc="Disables the counting game for this server.",
        section="Mini-Games",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".counting off"],
        params=[],
        note="Requires Administrator permission.",
    )
    async def counting_cmd_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not is_owner_or_creator(ctx) and not getattr(getattr(ctx.author, "guild_permissions", None), "administrator", False):
            return await ctx.send("-# admin only")
        gid = str(ctx.guild.id)
        async with self._get_lock(gid):
            if gid in self._state:
                del self._state[gid]
                await self._save_async()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @counting.command(name="top")
    @help_meta(
        usage="`.counting top`",
        desc="shows leaderboard of top counters in the server",
        section="Mini-Games",
        perm_tier="public",
        examples=[".counting top"],
        params=[],
        note="counts valid successive numbers only",
    )
    async def counting_top(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        gid = str(ctx.guild.id)
        conf = self._state.get(gid)
        if not conf:
            return await ctx.send("-# no counting channel set.")
        scores = conf.get("scores", {})
        if not scores:
            return await ctx.send("-# nobody has counted correctly yet. start at **1**.")
        rows = sorted(((int(uid), n) for uid, n in scores.items()), key=lambda x: -x[1])
        from cogs.serverstats import LBPageView
        view = LBPageView(
            self.bot, ctx, rows,
            title="Counting Leaderboard",
            subtitle=f"most correct counts in {ctx.guild.name}",
            unit=" counts",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)

    @commands.command(name="countingoff", hidden=True)
    @help_meta(
        usage="`.countingoff`",
        desc="Turns the counting game off (bot creator only).",
        section="Mini-Games",
        perm_tier="creator",
        examples=[".countingoff"],
        params=[],
        note="Bot Creator only. Alias for `.counting off`.",
    )
    @commands.check(lambda ctx: is_owner_or_creator(ctx))
    async def counting_off(self, ctx):
        gid = str(ctx.guild.id)
        async with self._get_lock(gid):
            if gid in self._state:
                del self._state[gid]
                await self._save_async()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        gid = str(message.guild.id)
        reaction_to_add = None
        send_message_text = None
        fail_role_id = None

        async with self._get_lock(gid):
            conf = self._state.get(gid)
            if not conf or str(message.channel.id) != str(conf["channel"]):
                return
            content = (message.content or "").strip()
            if not content.isdigit():
                return
            if len(content) > 10:
                conf["current"] = 0
                conf["last_user"] = None
                fail_role_id = conf.get("fail_role")
                await self._save_async()
                reaction_to_add = "<:redlotus:1263556248310386800>"
            else:
                try:
                    n = int(content)
                except ValueError:
                    return
                if n > 1_000_000:
                    conf["current"] = 0
                    conf["last_user"] = None
                    fail_role_id = conf.get("fail_role")
                    await self._save_async()
                    reaction_to_add = "<:redlotus:1263556248310386800>"
                elif n == conf["current"] + 1 and conf.get("last_user") != message.author.id:
                    conf["current"] = n
                    if n > int(conf.get("high_score", 0)):
                        conf["high_score"] = n
                    conf["last_user"] = message.author.id
                    scores = conf.setdefault("scores", {})
                    scores[str(message.author.id)] = scores.get(str(message.author.id), 0) + 1
                    await self._save_async()
                    reaction_to_add = "<:pinklotus:1263556545686405170>"
                else:
                    conf["current"] = 0
                    conf["last_user"] = None
                    fail_role_id = conf.get("fail_role")
                    await self._save_async()
                    reaction_to_add = "<:redlotus:1263556248310386800>"

        if reaction_to_add:
            try:
                await message.add_reaction(reaction_to_add)
            except discord.HTTPException:
                pass
        if fail_role_id and isinstance(message.author, discord.Member):
            role = message.guild.get_role(int(fail_role_id))
            if role:
                try:
                    await message.author.add_roles(role, reason="counting game miscount")
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if send_message_text:
            try:
                await message.channel.send(send_message_text)
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if after.guild is None or after.author.bot:
            return
        gid = str(after.guild.id)
        react_after = None
        async with self._get_lock(gid):
            conf = self._state.get(gid)
            if not conf or str(after.channel.id) != str(conf["channel"]):
                return
            before_content = (before.content or "").strip()
            after_content = (after.content or "").strip()
            if before_content == after_content:
                return
            if before_content.isdigit() and after_content != before_content:
                try:
                    before_n = int(before_content) if len(before_content) <= 10 else None
                except ValueError:
                    before_n = None
                if before_n is not None and before_n == conf.get("current") and conf.get("last_user") == after.author.id:
                    conf["current"] = 0
                    conf["last_user"] = None
                    await self._save_async()
                    react_after = "<:redlotus:1263556248310386800>"

        if react_after:
            try:
                await after.add_reaction(react_after)
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        gid = str(message.guild.id)
        async with self._get_lock(gid):
            conf = self._state.get(gid)
            if not conf or str(message.channel.id) != str(conf["channel"]):
                return
            content = (message.content or "").strip()
            if not content.isdigit():
                return
            try:
                n = int(content) if len(content) <= 10 else None
            except ValueError:
                return
            if n is not None and n == conf.get("current"):
                conf["current"] = 0
                conf["last_user"] = None
                await self._save_async()


async def setup(bot: commands.Bot):
    await bot.add_cog(Counting(bot))
