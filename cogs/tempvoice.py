"""
cogs/tempvoice.py  —  join-to-create voice rooms
(Pattern from CorwinDev/TitanBot: a master "tap to enter" channel spawns private
rooms; empties self-destruct; ownership transfers when the owner leaves.)
"""

import asyncio
import copy
import logging

import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, help_meta, load_json, save_json
from v2ui import (
    OwnedLayoutView,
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

TEMPVOICE_FILE = f"{DATA_DIR}/tempvoice.json"

MASTER_NAME = "\uff0b create · tap to enter"
NAME_CAP = 100

COG_META = {
    "category": "utility",
    "label": "Temp Voice",
    "desc": "Join-to-create temporary voice channels with owner controls.",
}


def next_owner(members, leaving: int) -> int | None:
    """First remaining non-bot member after the owner bails."""
    for m in members:
        if getattr(m, "bot", False):
            continue
        if m.id == leaving:
            continue
        return m.id
    return None


def apply_template(template: str, owner: str, count: int) -> str:
    out = template.replace("{owner}", owner).replace("{count}", str(count))
    return out[:NAME_CAP] or "voice room"


class TempVoiceTemplateModal(ui.Modal, title="edit room name template"):
    def __init__(self, parent_view: "TempVoiceConfigView"):
        super().__init__()
        self.parent_view = parent_view
        conf = parent_view.cog._conf(parent_view.guild.id) or {}
        default_val = conf.get("template") or "{owner}'s room"
        self.tpl_input = ui.TextInput(
            label="room name template ({owner}, {count})",
            style=discord.TextStyle.short,
            placeholder="{owner}'s room",
            default=default_val,
            required=True,
            max_length=NAME_CAP,
        )
        self.add_item(self.tpl_input)

    async def on_submit(self, interaction: discord.Interaction):
        val = self.tpl_input.value.strip()[:NAME_CAP] or "{owner}'s room"
        gid = str(self.parent_view.guild.id)
        conf = self.parent_view.cog.configs.setdefault(gid, {"master": None, "template": val})
        conf["template"] = val
        await self.parent_view.cog._save_async()
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class TempVoiceHubPickerView(ui.View):
    def __init__(self, parent_view: "TempVoiceConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.voice],
            placeholder="select existing voice hub channel",
        )

        async def hub_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            gid = str(self.parent_view.guild.id)
            conf = self.parent_view.cog.configs.setdefault(gid, {"master": chosen.id, "template": "{owner}'s room"})
            conf["master"] = chosen.id
            await self.parent_view.cog._save_async()
            await sel_interaction.response.send_message(f"-# master hub set to <#{chosen.id}>", ephemeral=True)
            await self.parent_view.refresh_panel()

        select.callback = hub_cb
        self.add_item(select)


class TempVoiceConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "TempVoice", guild: discord.Guild):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.rebuild()

    async def refresh_panel(self) -> None:
        self.rebuild()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        conf = self.cog._conf(self.guild.id)
        mid = conf.get("master") if conf else None
        master_ch = self.guild.get_channel(int(mid)) if mid else None
        active = bool(mid)

        master_btn = toggle_button(active, self._on_master_toggle, text="on" if active else "off")
        top_row = title_row("**temp voice hub**", accessory=master_btn)

        hub_label = f"<#{mid}>" if mid else "none"
        cat_name = getattr(getattr(master_ch, "category", None), "name", None)
        active_rooms = len([r for r in self.cog.rooms.values() if r.get("guild") == self.guild.id])
        hub_sub = f"category: {cat_name or 'top-level'} · {active_rooms} active rooms" if mid else "toggle on to create hub or pick channel"
        hub_row = setting_row(f"**hub channel**: {hub_label}", hub_sub, accessory=edit_button(self._on_edit_hub))

        tpl = (conf.get("template") if conf else None) or "{owner}'s room"
        tpl_row = setting_row(
            f"**room template**: {tpl}",
            "placeholders: {owner}, {count}",
            accessory=edit_button(self._on_edit_template),
        )

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            hub_row,
            tpl_row,
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        gid = str(self.guild.id)
        conf = self.cog._conf(self.guild.id)
        if conf and conf.get("master"):
            master = self.guild.get_channel(int(conf["master"]))
            if master:
                try:
                    await master.delete(reason="temp voice disabled")
                except Exception:
                    pass
            self.cog.configs.pop(gid, None)
            await self.cog._save_async()
            self.rebuild()
            await refresh(interaction, self)
        else:
            me = getattr(self.guild, "me", None)
            if me and not me.guild_permissions.manage_channels:
                await interaction.response.send_message("-# i need Manage Channels permission first", ephemeral=True)
                return
            try:
                master = await self.guild.create_voice_channel(MASTER_NAME)
            except Exception:
                await interaction.response.send_message("-# couldn't create hub channel — check permissions", ephemeral=True)
                return
            self.cog.configs[gid] = {"master": master.id, "template": (conf or {}).get("template") or "{owner}'s room"}
            await self.cog._save_async()
            self.rebuild()
            await refresh(interaction, self)

    async def _on_edit_hub(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select an existing voice channel to act as the join-to-create hub:",
            view=TempVoiceHubPickerView(self),
            ephemeral=True,
        )

    async def _on_edit_template(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(TempVoiceTemplateModal(self))


class TempVoice(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.configs: dict[str, dict] = {}
        self.rooms: dict[int, dict] = {}
        self._temp_channels = self.rooms
        self._save_lock = asyncio.Lock()
        self._cleanup_task: asyncio.Task | None = None

    async def cog_load(self):
        data = await asyncio.to_thread(load_json, TEMPVOICE_FILE) or {}
        if isinstance(data, dict):
            raw_rooms = data.pop("_rooms", {})
            self.configs = data
            self.rooms.clear()
            if isinstance(raw_rooms, dict):
                for k, v in raw_rooms.items():
                    try:
                        cid = int(k)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(v, dict):
                        self.rooms[cid] = dict(v)
        else:
            self.configs = {}
        self._cleanup_task = asyncio.create_task(self._startup_cleanup())

    async def cog_unload(self):
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
        self._cleanup_task = None

    async def _startup_cleanup(self):
        try:
            await self.bot.wait_until_ready()
        except Exception:
            return
        changed = False
        for ch_id in list(self._temp_channels.keys()):
            ch = self.bot.get_channel(ch_id)
            if ch is None:
                self._temp_channels.pop(ch_id, None)
                changed = True
                continue
            try:
                if len([m for m in getattr(ch, "members", []) if not m.bot]) == 0:
                    await ch.delete(reason="temp voice startup cleanup (empty)")
                    self._temp_channels.pop(ch_id, None)
                    changed = True
            except Exception:
                self._temp_channels.pop(ch_id, None)
                changed = True
        if changed:
            await self._save_async()

    def _build_save_payload(self) -> dict:
        payload = copy.deepcopy(self.configs)
        payload["_rooms"] = {str(cid): dict(r) for cid, r in self.rooms.items()}
        return payload

    def _save(self):
        save_json(TEMPVOICE_FILE, self._build_save_payload())

    async def _save_async(self):
        payload = self._build_save_payload()
        async with self._save_lock:
            await asyncio.to_thread(save_json, TEMPVOICE_FILE, payload)

    def _conf(self, guild_id: int) -> dict | None:
        return self.configs.get(str(guild_id))

    async def _create_room(self, guild: discord.Guild, member: discord.Member):
        conf = self._conf(guild.id)
        if conf is None or not conf.get("master"):
            return
        master = guild.get_channel(int(conf["master"]))
        if master is None:
            return
        count = len([r for r in self.rooms.values() if r["guild"] == guild.id]) + 1
        name = apply_template(conf.get("template") or "{owner}'s room",
                              member.display_name, count)
        try:
            overwrites = {
                member: discord.PermissionOverwrite(connect=True, move_members=True,
                                                    manage_channels=True),
                guild.default_role: discord.PermissionOverwrite(connect=True),
            }
            room = await guild.create_voice_channel(name=name, category=master.category,
                                                    overwrites=overwrites)
        except discord.Forbidden:
            log.warning("tempvoice: missing manage_channels in %s", guild.id)
            return
        except Exception:
            log.exception("tempvoice: failed creating room for %s", guild.id)
            return
        self.rooms[room.id] = {"guild": guild.id, "owner": member.id, "locked": False}
        await self._save_async()
        moved = False
        if guild.me and guild.me.guild_permissions.move_members and member.voice:
            try:
                await member.move_to(room)
                moved = True
            except (discord.HTTPException, discord.Forbidden):
                pass
        if not moved and not [m for m in getattr(room, "members", []) if not getattr(m, "bot", False)]:
            await self._destroy_room(self.rooms[room.id], room)

    async def _destroy_room(self, room: dict, channel):
        try:
            await channel.delete(reason="temp voice emptied")
        except Exception:
            pass
        finally:
            self.rooms.pop(channel.id, None)
            await self._save_async()

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.guild is None:
            return
        guild = member.guild

        joined = after.channel
        if joined is not None and not member.bot:
            conf = self._conf(guild.id)
            if conf and str(joined.id) == str(conf.get("master")):
                await self._create_room(guild, member)

        left = before.channel
        if left is None or left.id not in self.rooms:
            return
        if guild.get_channel(left.id) is None:
            return
        room = self.rooms[left.id]
        members_now = [m for m in left.members]
        humans = [m for m in members_now if not m.bot]
        if humans:
            if room["owner"] == member.id:
                new_owner = next_owner(humans, member.id)
                if new_owner:
                    room["owner"] = new_owner
                    await self._save_async()
                    try:
                        await left.send(f"-# <@{new_owner}> got the keys to this room")
                    except Exception:
                        pass
        else:
            await self._destroy_room(room, left)

    @commands.group(name="voice", aliases=["vc"], invoke_without_command=True)
    @help_meta(
        usage=".voice config  ·  .voice setup  ·  .voice off  ·  .voice limit n  ·  .voice lock/unlock  ·  .voice rename",
        desc="join-to-create voice rooms: set one master channel; every join gets its own room with the creator as owner.",
        section="Utility",
        staff=True,
        examples=[".voice config", ".voice setup", ".voice limit 4", ".voice lock", ".voice rename duet spot"],
        params=[],
        note="Setup needs admin + Manage Channels. Owner controls work inside your own room.",
    )
    async def voice_group(self, ctx: commands.Context):
        await ctx.send("-# `.voice config` / `.voice setup` / `.voice off` for admins · owners use `limit|lock|unlock|rename`")

    @voice_group.command(name="config")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.voice config`",
        desc="opens the interactive components v2 configuration panel for join-to-create voice rooms.",
        section="Utility",
        staff=True,
        examples=[".voice config"],
        params=[],
        note="Admin only.",
    )
    async def voice_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        view = TempVoiceConfigView(ctx.author.id, self, ctx.guild)
        await send_panel(ctx, view)

    @voice_group.command(name="setup")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage=".voice setup [template]",
        desc="creates (or replaces) the master join-to-create channel.",
        section="Utility",
        staff=True,
        examples=[".voice setup", ".voice setup {owner}'s room"],
        params=[{"name": "template", "type": "str", "required": False, "desc": "{owner} and {count} supported."}],
        note="Admin only.",
    )
    async def voice_setup(self, ctx: commands.Context, *, template: str = None):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        me = ctx.guild.me
        if not me.guild_permissions.manage_channels:
            return await ctx.send("-# i need **Manage Channels** first.")
        existing = self._conf(ctx.guild.id)
        if existing and existing.get("master"):
            old = ctx.guild.get_channel(int(existing["master"]))
            if old:
                try:
                    await old.delete(reason="replaced by new master channel")
                except Exception:
                    pass
        try:
            master = await ctx.guild.create_voice_channel(MASTER_NAME)
        except discord.Forbidden:
            return await ctx.send("-# couldn't create the master channel — check my permissions.")
        self.configs[str(ctx.guild.id)] = {
            "master": master.id,
            "template": template or "{owner}'s room",
        }
        await self._save_async()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @voice_group.command(name="off")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage=".voice off",
        desc="deletes the master channel and disables temp voice here.",
        section="Utility",
        staff=True,
        examples=[".voice off"],
        params=[],
        note="Existing rooms die once they empty.",
    )
    async def voice_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        conf = self._conf(ctx.guild.id)
        if not conf:
            return await ctx.send("-# nothing was set up.")
        if conf.get("master"):
            master = ctx.guild.get_channel(int(conf["master"]))
            if master:
                try:
                    await master.delete(reason="temp voice disabled")
                except Exception:
                    pass
        del self.configs[str(ctx.guild.id)]
        await self._save_async()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    async def _guard_owner(self, ctx: commands.Context):
        vc = getattr(ctx.author, "voice", None)
        ch = vc.channel if vc else None
        if ch is None or ch.id not in self.rooms:
            await ctx.send("-# you're not standing in a temp room.")
            return None, None
        room = self.rooms[ch.id]
        if room["owner"] != ctx.author.id:
            await ctx.send("-# only the room's owner can do that — hop into yours.")
            return None, None
        return room, ch

    @voice_group.command(name="limit")
    @help_meta(
        usage=".voice limit <0-99>",
        desc="caps how many people fit your temp room. 0 removes the cap.",
        section="Utility",
        perm_tier="public",
        examples=[".voice limit 4", ".voice limit 0"],
        params=[{"name": "limit", "type": "int", "required": True, "desc": "User cap (0 = unlimited)."}],
        note="Only works inside your own room.",
    )
    async def voice_limit(self, ctx: commands.Context, limit: int):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        room, ch = await self._guard_owner(ctx)
        if not room:
            return
        limit = max(0, min(limit, 99))
        try:
            await ch.edit(user_limit=limit)
        except Exception:
            return await ctx.send("-# couldn't resize the room.")
        room["limit"] = limit
        if limit:
            return await ctx.send(f"-# room capped at **{limit}**")
        return await ctx.send("-# cap removed")

    @voice_group.command(name="lock")
    @help_meta(
        usage=".voice lock",
        desc="locks your room so nobody new can connect.",
        section="Utility",
        perm_tier="public",
        examples=[".voice lock"],
        params=[],
        note="Owner control.",
    )
    async def voice_lock(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        room, ch = await self._guard_owner(ctx)
        if not room:
            return
        over = ch.overwrites_for(ctx.guild.default_role)
        over.connect = False
        try:
            await ch.set_permissions(ctx.guild.default_role, overwrite=over)
        except Exception:
            return await ctx.send("-# couldn't flip the lock.")
        room["locked"] = True
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @voice_group.command(name="unlock")
    @help_meta(
        usage=".voice unlock",
        desc="reopens your locked room.",
        section="Utility",
        perm_tier="public",
        examples=[".voice unlock"],
        params=[],
        note="Owner control.",
    )
    async def voice_unlock(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        room, ch = await self._guard_owner(ctx)
        if not room:
            return
        over = ch.overwrites_for(ctx.guild.default_role)
        over.connect = None
        try:
            await ch.set_permissions(ctx.guild.default_role, overwrite=over)
        except Exception:
            return await ctx.send("-# couldn't open the door.")
        room["locked"] = False
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @voice_group.command(name="rename", aliases=["name"])
    @help_meta(
        usage=".voice rename <name>",
        desc="renames your temp room.",
        section="Utility",
        perm_tier="public",
        examples=[".voice rename study hall"],
        params=[{"name": "name", "type": "str", "required": True, "desc": "New room name."}],
        note="Owner control. Rate-limited by Discord twice per 10 minutes per channel.",
    )
    @commands.cooldown(2, 300, commands.BucketType.channel)
    async def voice_rename(self, ctx: commands.Context, *, name: str):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        room, ch = await self._guard_owner(ctx)
        if not room:
            return
        name = name.strip()[:NAME_CAP]
        if len(name) < 2:
            return await ctx.send("-# name too short.")
        try:
            await asyncio.wait_for(ch.edit(name=name), timeout=5.0)
        except asyncio.TimeoutError:
            return await ctx.send("-# discord rate limit on channel renames (max 2 per 10m), try again later")
        except Exception:
            return await ctx.send("-# rename bounced (Discord limits these — wait a bit).")
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")


async def setup(bot: commands.Bot):
    await bot.add_cog(TempVoice(bot))
