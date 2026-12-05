"""
cogs/autoresponse.py  —  custom trigger → reply (per server, admin managed)
"""

import asyncio
import copy
import logging
import random
import re
import time

import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta, is_owner_or_creator, load_json, save_json
from v2ui import (
    OwnedLayoutView,
    PaginatorLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    setting_row,
    title_row,
)

log = logging.getLogger(__name__)

AUTO_FILE = f"{DATA_DIR}/autoresponses.json"

COG_META = {
    "category": "admin",
    "label": "Admin",
    "desc": "Custom keyword trigger and auto-reply system with dynamic template variables.",
}

_COOLDOWN_SECONDS = 5
_MAX_RESPONSE = 1500


def _load_auto() -> dict:
    return load_json(AUTO_FILE) or {}


def _save_auto(state: dict) -> None:
    save_json(AUTO_FILE, state)


def _format_response(template: str, message: discord.Message) -> str:
    """Formats dynamic placeholders in the autoresponse template."""
    author = message.author
    guild = message.guild
    channel = message.channel

    res = template
    replacements = [
        ("{user.mention}", author.mention),
        ("{user.display_name}", author.display_name),
        ("{user.avatar}", author.display_avatar.url),
        ("{user.name}", author.name),
        ("{user.nick}", author.display_name),
        ("{user.id}", str(author.id)),
        ("{user}", author.mention),
        ("{avatar}", author.display_avatar.url),
    ]
    for placeholder, value in sorted(replacements, key=lambda x: len(x[0]), reverse=True):
        res = res.replace(placeholder, value)

    if guild:
        server_replacements = [
            ("{server.name}", guild.name),
            ("{server.count}", str(guild.member_count or 0)),
            ("{server.members}", str(guild.member_count or 0)),
            ("{server.id}", str(guild.id)),
            ("{server}", guild.name),
        ]
        for placeholder, value in sorted(server_replacements, key=lambda x: len(x[0]), reverse=True):
            res = res.replace(placeholder, value)

    if channel:
        channel_replacements = [
            ("{channel.mention}", channel.mention if hasattr(channel, "mention") else str(channel.name)),
            ("{channel.name}", channel.name if hasattr(channel, "name") else ""),
            ("{channel}", channel.mention if hasattr(channel, "mention") else str(channel.name)),
        ]
        for placeholder, value in sorted(channel_replacements, key=lambda x: len(x[0]), reverse=True):
            res = res.replace(placeholder, value)

    def _repl_num(match):
        try:
            low = int(match.group(1))
            high = int(match.group(2))
            return str(random.randint(min(low, high), max(low, high)))
        except Exception:
            return match.group(0)

    res = re.sub(r"\{random:(\d+)-(\d+)\}", _repl_num, res)

    def _repl_choice(match):
        choices = [c.strip() for c in match.group(1).split("|") if c.strip()]
        return random.choice(choices) if choices else ""

    res = re.sub(r"\{random:([^{}]+?\|[^{}]+?)\}", _repl_choice, res)

    return res


class AutoAddModal(ui.Modal, title="add auto-response"):
    def __init__(self, parent_view: "AutoResponseConfigView"):
        super().__init__()
        self.parent_view = parent_view
        self.trigger_input = ui.TextInput(
            label="trigger keyword (min 2 chars)",
            style=discord.TextStyle.short,
            placeholder="hello",
            required=True,
            max_length=60,
        )
        self.response_input = ui.TextInput(
            label="response ({user}, {server}, {random:1-6})",
            style=discord.TextStyle.paragraph,
            placeholder="hey {user.mention}, welcome to {server.name}!",
            required=True,
            max_length=_MAX_RESPONSE,
        )
        self.add_item(self.trigger_input)
        self.add_item(self.response_input)

    async def on_submit(self, interaction: discord.Interaction):
        trig = self.trigger_input.value.strip().lower()
        resp = self.response_input.value.strip()
        if len(trig) < 2 or len(trig) > 100 or all(not c.isalnum() for c in trig):
            await interaction.response.send_message("-# trigger must be 2–100 chars and include alphanumeric text", ephemeral=True)
            return
        if not resp:
            await interaction.response.send_message("-# response cannot be empty", ephemeral=True)
            return
        await interaction.response.defer()
        gid = str(self.parent_view.guild.id)
        async with self.parent_view.cog._auto_lock:
            state = copy.deepcopy(self.parent_view.cog._get_cached_state())
            g_trigs = state.setdefault(gid, {})
            if trig not in g_trigs and len(g_trigs) >= 15:
                await interaction.followup.send("-# max 15 triggers per server", ephemeral=True)
                return
            g_trigs[trig] = resp[:_MAX_RESPONSE]
            snap = copy.deepcopy(state)
            await asyncio.to_thread(self.parent_view.cog._save, snap)
            self.parent_view.cog._invalidate_cache(state)
        self.parent_view.cog._get_pattern(trig)
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class AutoResponseConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "AutoResponse", guild: discord.Guild):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self._del_select: ui.Select | None = None
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        state = self.cog._get_cached_state()
        triggers = state.get(str(self.guild.id), {})
        count = len(triggers)

        add_btn = action_button("add trigger", self._on_add, disabled=(count >= 15))
        top_row = title_row(f"**auto-responses** ({count}/15)", accessory=add_btn)

        children: list[ui.Item] = [top_row, sep()]
        if triggers:
            lines = []
            options = []
            for t, r in sorted(triggers.items())[:15]:
                preview = r.replace("\n", " ")[:70]
                lines.append(f"**`{t}`** → {preview}")
                options.append(discord.SelectOption(label=t[:100], value=t[:100], description=(preview[:100] or None)))
            children.append(ui.TextDisplay("\n".join(lines)))
            children.append(sep())
            self._del_select = ui.Select(placeholder="remove a trigger...", options=options)
            self._del_select.callback = self._on_delete_select
            children.append(ui.ActionRow(self._del_select))
            clear_btn = action_button("clear all triggers", self._on_clear_all)
            children.append(ui.ActionRow(clear_btn))
        else:
            children.append(ui.TextDisplay("-# no auto-responses configured"))

        self.add_item(panel(self.guild.id, *children))

    async def _on_add(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(AutoAddModal(self))

    async def _on_delete_select(self, interaction: discord.Interaction) -> None:
        if not self._del_select or not self._del_select.values:
            return
        await interaction.response.defer()
        key = self._del_select.values[0]
        gid = str(self.guild.id)
        async with self.cog._auto_lock:
            state = copy.deepcopy(self.cog._get_cached_state())
            if state.get(gid, {}).pop(key, None) is not None:
                if not state.get(gid):
                    state.pop(gid, None)
                snap = copy.deepcopy(state)
                await asyncio.to_thread(self.cog._save, snap)
                self.cog._invalidate_cache(state)
                self.cog._patterns.pop(key, None)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_clear_all(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        gid = str(self.guild.id)
        async with self.cog._auto_lock:
            state = copy.deepcopy(self.cog._get_cached_state())
            removed = state.pop(gid, None)
            if removed:
                snap = copy.deepcopy(state)
                await asyncio.to_thread(self.cog._save, snap)
                self.cog._invalidate_cache(state)
                for trig in list(removed.keys()):
                    self.cog._patterns.pop(trig, None)
        self.rebuild()
        await refresh(interaction, self)


class AutoResponse(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._cooldowns: dict[tuple[int, str], float] = {}
        self._patterns: dict[str, re.Pattern] = {}
        self._auto_cache: dict | None = None
        self._auto_lock = asyncio.Lock()
        self._global_cooldowns: dict[tuple[int, int], float] = {}
        self._channel_cooldowns: dict[int, float] = {}
        self._last_prune: float = 0.0

    async def cog_load(self):
        loaded = await asyncio.to_thread(_load_auto)
        async with self._auto_lock:
            self._auto_cache = loaded or {}

    def _get_cached_state(self) -> dict:
        if self._auto_cache is None:
            self._auto_cache = _load_auto() or {}
        return self._auto_cache

    def _invalidate_cache(self, state: dict):
        self._auto_cache = state

    def _save(self, state: dict | None = None):
        target = state if state is not None else (self._auto_cache or _load_auto())
        _save_auto(target)

    def _get_pattern(self, trigger: str) -> re.Pattern:
        if trigger not in self._patterns:
            self._patterns[trigger] = re.compile(rf"(?<!\w){re.escape(trigger)}(?!\w)", re.IGNORECASE)
        return self._patterns[trigger]

    def _prune_cooldowns(self, now: float) -> None:
        self._global_cooldowns = {k: v for k, v in self._global_cooldowns.items() if now - v < 60.0}
        self._cooldowns = {k: v for k, v in self._cooldowns.items() if now - v < 300.0}
        self._channel_cooldowns = {k: v for k, v in self._channel_cooldowns.items() if now - v < 60.0}
        self._last_prune = now

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        gid = guild.id
        self._global_cooldowns = {k: v for k, v in self._global_cooldowns.items() if k[0] != gid}
        self._cooldowns = {k: v for k, v in self._cooldowns.items() if k[0] != gid}

    async def _admin(self, ctx) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and (perms.administrator or perms.manage_guild))

    @commands.group(name="auto", aliases=["autoresponse"], invoke_without_command=True)
    @help_meta(
        usage="`.auto config`  ·  `.auto add <trigger> => <response>`  ·  `.auto remove <trigger>`  ·  `.auto list`",
        desc="creates automated keyword responses with dynamic variables",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[
            ".auto config",
            ".auto add hello => Hey {user.mention}, welcome to {server.name}!",
            ".auto add count => We currently have {server.count} members.",
            ".auto list",
            ".auto remove hello",
        ],
        params=[
            {"name": "trigger", "type": "str", "required": False, "desc": "Keyword or phrase that triggers the bot."},
            {"name": "response", "type": "str", "required": False, "desc": "Reply text supporting `{user}`, `{user.name}`, `{server.name}`, `{server.count}`, `{channel}`, `{random:1-100}` placeholders."},
        ],
        note="requires administrator or manage server permission. max 15 triggers per server.",
    )
    async def auto(self, ctx: commands.Context, *, args: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        if not args:
            return await ctx.send("-# usage: `.auto config` · `.auto add <trigger> => <response>` · `.auto remove <trigger>` · `.auto list`")
        raw = args.strip()
        if raw.lower().startswith("add "):
            raw = raw[4:].strip()
        parts = raw.split("=>", 1)
        if len(parts) == 2:
            trigger, response = parts[0].strip().lower(), parts[1].strip()
        else:
            words = raw.split(None, 1)
            trigger, response = words[0].strip().lower(), (words[1].strip() if len(words) > 1 else "")
        if not trigger or not response:
            return await ctx.send("-# usage: `.auto add <trigger> => <response>`")
        if len(response) > _MAX_RESPONSE:
            return await ctx.send(f"-# response too long (max {_MAX_RESPONSE} chars)")

        if not trigger.strip() or len(trigger.strip()) < 2:
            return await ctx.send("-# trigger too short (min 2 chars)")
        if len(trigger.strip()) > 100:
            return await ctx.send("-# trigger too long (max 100 chars)")
        if trigger.strip() and all(not c.isalnum() for c in trigger.strip()):
            return await ctx.send("-# trigger cannot be only symbols")
        async with self._auto_lock:
            state = copy.deepcopy(self._get_cached_state())
            gid = str(ctx.guild.id)
            if trigger in state.get(gid, {}):
                return await ctx.send(f"-# `{trigger}` already exists. remove it first or use `.auto remove`")
            if len(state.get(gid, {})) >= 15:
                return await ctx.send("-# max 15 triggers per server")
            state.setdefault(gid, {})[trigger] = response
            snap = copy.deepcopy(state)
            await asyncio.to_thread(self._save, snap)
            self._invalidate_cache(state)
        self._get_pattern(trigger)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @auto.command(name="config")
    @help_meta(
        usage="`.auto config`",
        desc="opens the interactive components v2 panel for server auto-responses",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".auto config"],
        params=[],
        note="requires administrator or manage server permission.",
    )
    async def auto_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        view = AutoResponseConfigView(ctx.author.id, self, ctx.guild)
        await send_panel(ctx, view)

    @auto.command(name="remove")
    @help_meta(
        usage="`.auto remove <trigger>`",
        desc="removes a configured auto-response trigger",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".auto remove hello"],
        params=[{"name": "trigger", "type": "str", "required": True, "desc": "The trigger keyword to delete."}],
        note="requires administrator or manage server permission.",
    )
    async def auto_remove(self, ctx: commands.Context, trigger: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        if not trigger:
            return await ctx.send("-# usage: `.auto remove <trigger>`")
        key = trigger.strip().lower()
        async with self._auto_lock:
            state = copy.deepcopy(self._get_cached_state())
            gid = str(ctx.guild.id)
            if state.get(gid, {}).pop(key, None) is not None:
                if not state.get(gid):
                    state.pop(gid, None)
                snap = copy.deepcopy(state)
                await asyncio.to_thread(self._save, snap)
                self._invalidate_cache(state)
                self._patterns.pop(key, None)
                await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
            else:
                await ctx.send(f"-# no trigger named `{key}`")

    @auto.command(name="list")
    @help_meta(
        usage="`.auto list`",
        desc="lists all active auto-responses configured in this server",
        section="Server Management",
        perm_tier="public",
        examples=[".auto list"],
        params=[],
        note="available to all members.",
    )
    async def auto_list(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        state = self._get_cached_state()
        triggers = state.get(str(ctx.guild.id), {})
        if not triggers:
            return await ctx.send("-# no auto-responses set")
        lines = [f"**`{t}`** → {r[:80]}" for t, r in sorted(triggers.items())]
        view = PaginatorLayoutView.from_items(
            ctx.author.id,
            lines,
            per_page=10,
            guild_id=ctx.guild.id,
            title="**auto-responses**",
        )
        await send_panel(ctx, view)

    @auto.command(name="clear")
    @help_meta(
        usage="`.auto clear`",
        desc="removes all auto-response triggers from this server",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".auto clear"],
        params=[],
        note="requires administrator or manage server permission. this cannot be undone.",
    )
    async def auto_clear(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        async with self._auto_lock:
            state = copy.deepcopy(self._get_cached_state())
            gid = str(ctx.guild.id)
            removed = state.pop(gid, None)
            if removed:
                snap = copy.deepcopy(state)
                await asyncio.to_thread(self._save, snap)
                self._invalidate_cache(state)
                for trig in list(removed.keys()):
                    self._patterns.pop(trig, None)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        content = message.content or ""
        bot_mention = f"<@{self.bot.user.id}>" if self.bot.user else ""
        bot_mention_nick = f"<@!{self.bot.user.id}>" if self.bot.user else ""
        if content.startswith(".") or (
            self.bot.user and (content.startswith(f"{bot_mention} ") or content.startswith(f"{bot_mention_nick} "))
        ):
            return

        state = self._get_cached_state()
        triggers = dict(state.get(str(message.guild.id), {}))
        if not triggers:
            return
        now = time.time()
        if (
            now - self._last_prune >= 60.0
            or len(self._global_cooldowns) > 1000
            or len(self._cooldowns) > 1000
            or len(self._channel_cooldowns) > 500
        ):
            self._prune_cooldowns(now)

        if now - self._channel_cooldowns.get(message.channel.id, 0) < 1.0:
            return
        if now - self._global_cooldowns.get((message.guild.id, message.author.id), 0) < 3.0:
            return
        for trigger, raw_response in triggers.items():
            pat = self._get_pattern(trigger)
            if not pat.search(content):
                continue
            key = (message.guild.id, trigger)
            if now - self._cooldowns.get(key, 0.0) < _COOLDOWN_SECONDS:
                continue
            self._cooldowns[key] = now
            self._global_cooldowns[(message.guild.id, message.author.id)] = now
            self._channel_cooldowns[message.channel.id] = now

            reply = _format_response(raw_response, message)
            if len(reply) > 2000:
                reply = reply[:1997] + "..."
            try:
                await message.channel.send(reply, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[message.author]))
            except discord.HTTPException:
                pass
            return


async def setup(bot: commands.Bot):
    await bot.add_cog(AutoResponse(bot))
