import os
import time

import aiosqlite
import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta, is_owner_or_creator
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
)

DB_PATH = os.path.join(DATA_DIR, "vanity.db")

# ── cogs/vanity.py ──────────────────────────────────────────────
COG_META = {
    "category": "vanity",
    "label": "Vanity",
    "desc": "Vanity and custom status tools.",
    "staff": True,
}


def is_admin():
    async def predicate(ctx):
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        return ctx.author.guild_permissions.administrator
    return commands.check(predicate)


class VanitySubstringModal(ui.Modal, title="edit vanity substring"):
    def __init__(self, parent_view: "VanityConfigView", current: str | None):
        super().__init__()
        self.parent_view = parent_view
        self.sub_input = ui.TextInput(
            label="status substring (min 2 chars)",
            style=discord.TextStyle.short,
            placeholder=".gg/myguild",
            default=current or "",
            required=True,
            max_length=100,
        )
        self.add_item(self.sub_input)

    async def on_submit(self, interaction: discord.Interaction):
        cleaned = self.sub_input.value.strip()
        if len(cleaned) < 2:
            await interaction.response.send_message("-# substring must be at least 2 non-space characters", ephemeral=True)
            return
        await interaction.response.defer()
        await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
        await self.parent_view.cog.update_rule(self.parent_view.guild.id, substring=cleaned)
        await self.parent_view.load_and_rebuild()
        await refresh(interaction, self.parent_view)


class VanityMessageModal(ui.Modal, title="edit vanity alert message"):
    def __init__(self, parent_view: "VanityConfigView", current: str | None):
        super().__init__()
        self.parent_view = parent_view
        self.msg_input = ui.TextInput(
            label="alert message ({user}, {username}, {server})",
            style=discord.TextStyle.paragraph,
            placeholder="{user} is now repping {server}!",
            default=current or "",
            required=False,
            max_length=400,
        )
        self.add_item(self.msg_input)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        val = self.msg_input.value.strip() or None
        await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
        await self.parent_view.cog.update_rule(self.parent_view.guild.id, channel_msg=val)
        await self.parent_view.load_and_rebuild()
        await refresh(interaction, self.parent_view)


class VanityChannelPickerView(ui.View):
    def __init__(self, parent_view: "VanityConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select notification channel",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            await sel_interaction.response.defer(ephemeral=True)
            chosen = select.values[0]
            await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
            await self.parent_view.cog.update_rule(self.parent_view.guild.id, channel_id=chosen.id)
            await self.parent_view.refresh_panel()
            await sel_interaction.followup.send(f"-# notification channel set to <#{chosen.id}>", ephemeral=True)

        select.callback = channel_cb
        self.add_item(select)

        clear_btn = ui.Button(label="clear channel", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            await btn_interaction.response.defer(ephemeral=True)
            await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
            await self.parent_view.cog.update_rule(self.parent_view.guild.id, channel_id=None)
            await self.parent_view.refresh_panel()
            await btn_interaction.followup.send("-# notification channel cleared", ephemeral=True)

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class VanityRolePickerView(ui.View):
    def __init__(self, parent_view: "VanityConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.RoleSelect(placeholder="select vanity reward role")

        async def role_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            if chosen.is_default() or chosen.managed:
                return await sel_interaction.response.send_message("-# cannot use that role", ephemeral=True)
            await sel_interaction.response.defer(ephemeral=True)
            await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
            await self.parent_view.cog.update_rule(self.parent_view.guild.id, role_id=chosen.id)
            await self.parent_view.refresh_panel()
            await sel_interaction.followup.send(f"-# reward role set to <@&{chosen.id}>", ephemeral=True)

        select.callback = role_cb
        self.add_item(select)

        clear_btn = ui.Button(label="clear role", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            await btn_interaction.response.defer(ephemeral=True)
            await self.parent_view.cog.ensure_rule(self.parent_view.guild.id)
            await self.parent_view.cog.update_rule(self.parent_view.guild.id, role_id=None)
            await self.parent_view.refresh_panel()
            await btn_interaction.followup.send("-# reward role cleared", ephemeral=True)

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class VanityConfigView(OwnedLayoutView):
    def __init__(
        self,
        author_id: int,
        cog: "Vanity",
        guild: discord.Guild,
        rule: tuple | None,
    ):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.rule = rule or (None, None, None, None)
        self.rebuild()

    async def load_and_rebuild(self) -> None:
        self.rule = (await self.cog.get_rule(self.guild.id)) or (None, None, None, None)
        self.rebuild()

    async def refresh_panel(self) -> None:
        await self.load_and_rebuild()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        substring, channel_id, channel_msg, role_id = self.rule

        top_row = title_row("**vanity config**")

        sub_label = f"`{substring}`" if substring else "not set"
        sub_row = setting_row(
            f"**substring**: {sub_label}",
            "matched in member custom status",
            accessory=edit_button(self._on_edit_substring),
        )

        ch_label = f"<#{channel_id}>" if channel_id else "not set"
        ch_row = setting_row(
            f"**notification channel**: {ch_label}",
            "where vanity rep alerts are posted",
            accessory=edit_button(self._on_edit_channel),
        )

        msg_label = f"`{channel_msg[:50]}`" if channel_msg else "not set"
        msg_row = setting_row(
            f"**notification message**: {msg_label}",
            "supports {user}, {username}, {server}",
            accessory=edit_button(self._on_edit_message),
        )

        role_label = f"<@&{role_id}>" if role_id else "not set"
        role_row = setting_row(
            f"**role**: {role_label}",
            "auto-assigned while vanity is active",
            accessory=edit_button(self._on_edit_role),
        )

        reset_btn = action_button("reset vanity config", self._on_reset)
        container = panel(
            self.guild.id,
            top_row,
            sep(),
            sub_row,
            ch_row,
            msg_row,
            role_row,
            sep(),
            ui.ActionRow(reset_btn),
        )
        self.add_item(container)

    async def _on_edit_substring(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(VanitySubstringModal(self, self.rule[0]))

    async def _on_edit_channel(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select a notification channel:",
            view=VanityChannelPickerView(self),
            ephemeral=True,
        )

    async def _on_edit_message(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(VanityMessageModal(self, self.rule[2]))

    async def _on_edit_role(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "-# select a vanity reward role:",
            view=VanityRolePickerView(self),
            ephemeral=True,
        )

    async def _on_reset(self, interaction: discord.Interaction) -> None:
        if getattr(self.cog, "db_ready", False) and self.cog.conn is not None:
            await self.cog.conn.execute("DELETE FROM vanity_rules WHERE guild_id = ?", (self.guild.id,))
            await self.cog.conn.commit()
        self.cog._rules_cache[self.guild.id] = None
        await self.load_and_rebuild()
        await refresh(interaction, self)


class Vanity(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.conn = None
        self.db_ready = False
        self._welcomed: dict[tuple[int, int], float] = {}
        self._welcomed_ttl = 7 * 86400
        self._welcomed_max = 5000
        self._rules_cache: dict[int, tuple | None] = {}

    def _is_welcomed(self, key: tuple[int, int]) -> bool:
        ts = self._welcomed.get(key)
        if ts is None:
            return False
        if time.monotonic() - ts > self._welcomed_ttl:
            self._welcomed.pop(key, None)
            return False
        return True

    def _mark_welcomed(self, key: tuple[int, int]):
        now = time.monotonic()
        stale = [k for k, t in self._welcomed.items() if now - t > self._welcomed_ttl]
        for k in stale:
            self._welcomed.pop(k, None)
        if len(self._welcomed) >= self._welcomed_max:
            oldest = min(self._welcomed, key=lambda k: self._welcomed[k])
            self._welcomed.pop(oldest, None)
        self._welcomed[key] = now

    async def cog_load(self):
        self.conn = await aiosqlite.connect(DB_PATH)
        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS vanity_rules (
                guild_id INTEGER PRIMARY KEY,
                substring TEXT,
                channel_id INTEGER,
                channel_msg TEXT,
                role_id INTEGER
            )
        """)
        await self.conn.commit()
        self.db_ready = True
        self._rules_cache.clear()
        try:
            async with self.conn.execute("SELECT guild_id, substring, channel_id, channel_msg, role_id FROM vanity_rules") as cursor:
                async for row in cursor:
                    self._rules_cache[row[0]] = (row[1], row[2], row[3], row[4])
        except Exception:
            pass

    async def cog_unload(self):
        if self.conn:
            await self.conn.close()
            self.conn = None
        self.db_ready = False
        self._rules_cache.clear()

    async def get_rule(self, guild_id):
        if guild_id in self._rules_cache:
            return self._rules_cache[guild_id]
        if not self.db_ready or self.conn is None:
            return None
        try:
            async with self.conn.execute(
                "SELECT substring, channel_id, channel_msg, role_id FROM vanity_rules WHERE guild_id = ?",
                (guild_id,),
            ) as cursor:
                row = await cursor.fetchone()
                self._rules_cache[guild_id] = row
                return row
        except Exception:
            return None

    async def ensure_rule(self, guild_id):
        if not self.db_ready or self.conn is None:
            return
        await self.conn.execute(
            "INSERT OR IGNORE INTO vanity_rules (guild_id) VALUES (?)", (guild_id,)
        )
        await self.conn.commit()

    async def update_rule(self, guild_id, **kwargs):
        if not self.db_ready or self.conn is None:
            return
        if not kwargs:
            return
        sql_by_col = {
            "substring": "UPDATE vanity_rules SET substring = ? WHERE guild_id = ?",
            "channel_id": "UPDATE vanity_rules SET channel_id = ? WHERE guild_id = ?",
            "channel_msg": "UPDATE vanity_rules SET channel_msg = ? WHERE guild_id = ?",
            "role_id": "UPDATE vanity_rules SET role_id = ? WHERE guild_id = ?",
        }
        updated = False
        for key, value in kwargs.items():
            sql = sql_by_col.get(key)
            if sql is None:
                raise ValueError(f"invalid column: {key}")
            await self.conn.execute(sql, (value, guild_id))
            updated = True
        if updated:
            await self.conn.commit()
            try:
                async with self.conn.execute(
                    "SELECT substring, channel_id, channel_msg, role_id FROM vanity_rules WHERE guild_id = ?",
                    (guild_id,),
                ) as cursor:
                    self._rules_cache[guild_id] = await cursor.fetchone()
            except Exception:
                self._rules_cache.pop(guild_id, None)

    def format_msg(self, template, member):
        return (
            template
            .replace("{{user}}", member.mention)
            .replace("{{username}}", member.name)
            .replace("{{server}}", member.guild.name)
            .replace("{user}", member.mention)
            .replace("{username}", member.name)
            .replace("{server}", member.guild.name)
        )

    @commands.group(name="vanity", invoke_without_command=True)
    @help_meta(
        usage="`.vanity [config|substring|channel|message|role|reset]`",
        desc="automated vanity status tracker awarding roles and alerts for server rep",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity", ".vanity config", ".vanity substring .gg/myguild"],
        params=[],
        note="requires administrator permission. subcommands: `config`, `substring`, `channel`, `message`, `role`, `reset`.",
    )
    async def vanity(self, ctx):
        await ctx.send("-# vanity commands: `config`, `substring`, `channel`, `message`, `role`, `reset`")

    @vanity.command(name="config")
    @is_admin()
    @help_meta(
        usage="`.vanity config`",
        desc="opens the interactive vanity tracker configuration panel for this server",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity config"],
        params=[],
        note="requires administrator permission",
    )
    async def vanity_config(self, ctx):
        await self.ensure_rule(ctx.guild.id)
        rule = await self.get_rule(ctx.guild.id)
        view = VanityConfigView(ctx.author.id, self, ctx.guild, rule)
        await send_panel(ctx, view)

    @vanity.command(name="substring")
    @is_admin()
    @help_meta(
        usage="`.vanity substring <text>`",
        desc="sets the status text substring matched in member custom statuses",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity substring myguild", ".vanity substring .gg/myguild"],
        params=[
            {"name": "text", "type": "str", "required": True, "desc": "The text snippet to match inside member statuses."},
        ],
        note="requires administrator permission. when matched, the vanity role is awarded.",
    )
    async def set_substring(self, ctx, *, substring: str):
        cleaned = substring.strip()
        if not cleaned or len(cleaned) < 2:
            return await ctx.send("-# substring must be at least 2 non-space characters")
        if cleaned.lower() in ("", " "):
            return await ctx.send("-# invalid substring")
        await self.ensure_rule(ctx.guild.id)
        await self.update_rule(ctx.guild.id, substring=cleaned)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send(f"-# substring set to `{cleaned}`")

    @vanity.command(name="channel")
    @is_admin()
    @help_meta(
        usage="`.vanity channel <#channel>`",
        desc="sets the announcement channel where vanity status alerts are posted",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity channel #announcements", ".vanity channel #reps"],
        params=[
            {"name": "channel", "type": "channel", "required": True, "desc": "The channel to send vanity match alerts to."},
        ],
        note="requires administrator permission.",
    )
    async def set_channel(self, ctx, channel: discord.TextChannel):
        await self.ensure_rule(ctx.guild.id)
        await self.update_rule(ctx.guild.id, channel_id=channel.id)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send(f"-# notification channel set to {channel.mention}")

    @vanity.command(name="message")
    @is_admin()
    @help_meta(
        usage="`.vanity message <text>`",
        desc="sets the vanity announcement message template with user/server placeholders",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity message {{user}} is now repping {{server}}!"],
        params=[
            {"name": "text", "type": "str", "required": True, "desc": "Message template supporting `{{user}}`, `{{username}}`, and `{{server}}` placeholders."},
        ],
        note="requires administrator permission.",
    )
    async def set_message(self, ctx, *, message: str):
        await self.ensure_rule(ctx.guild.id)
        await self.update_rule(ctx.guild.id, channel_msg=message)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send(f"-# notification message set to `{message}`")

    @vanity.command(name="role")
    @is_admin()
    @help_meta(
        usage="`.vanity role <@role>`",
        desc="sets the reward role auto-assigned when a member reps the vanity status",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity role @Vanity Rep", ".vanity role @Supporter"],
        params=[
            {"name": "role", "type": "role", "required": True, "desc": "The role to automatically grant."},
        ],
        note="requires administrator permission. bot role must be higher than the target role.",
    )
    async def set_role(self, ctx, role: discord.Role):
        if role.guild.id != ctx.guild.id or role.is_default() or role.managed:
            return await ctx.send("-# cannot assign that role")
        me = ctx.guild.me
        if me and role >= me.top_role:
            return await ctx.send("-# my highest role must be above that role")
        await self.ensure_rule(ctx.guild.id)
        await self.update_rule(ctx.guild.id, role_id=role.id)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send(f"-# role set to {role.mention}")

    @vanity.command(name="reset")
    @is_admin()
    @help_meta(
        usage="`.vanity reset`",
        desc="completely resets all vanity tracker settings for this server",
        section="Vanity",
        perm_tier="admin",
        discord_perms=["administrator"],
        examples=[".vanity reset"],
        params=[],
        note="requires administrator permission. this cannot be undone.",
    )
    async def reset_config(self, ctx):
        if not self.db_ready or self.conn is None:
            return await ctx.send("-# vanity database unavailable")
        await self.conn.execute("DELETE FROM vanity_rules WHERE guild_id = ?", (ctx.guild.id,))
        await self.conn.commit()
        self._rules_cache[ctx.guild.id] = None
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send("-# vanity config reset")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self._rules_cache.pop(guild.id, None)
        for k in [key for key in self._welcomed if key[0] == guild.id]:
            self._welcomed.pop(k, None)

    @commands.Cog.listener()
    async def on_presence_update(self, before: discord.Member, after: discord.Member):
        if not self.db_ready:
            return
        if getattr(after, "bot", False) or after.guild is None:
            return

        if after.guild.id in self._rules_cache:
            rule = self._rules_cache[after.guild.id]
        else:
            rule = await self.get_rule(after.guild.id)
        if not rule or not rule[0] or not str(rule[0]).strip() or len(str(rule[0]).strip()) < 2:
            return

        substring, channel_id, channel_msg, role_id = rule

        custom_status = next(
            (a for a in after.activities if isinstance(a, discord.CustomActivity)),
            None,
        )

        status_text = f"{custom_status.state or ''} {custom_status.name or ''}".lower() if custom_status else ""
        has_vanity = custom_status is not None and substring.lower() in status_text

        user_key = (after.guild.id, after.id)
        if has_vanity:
            if role_id:
                role = after.guild.get_role(role_id)
                if role and role not in after.roles:
                    try:
                        if after.guild.me.guild_permissions.manage_roles and role < after.guild.me.top_role:
                            await after.add_roles(role, reason="Vanity substring matched.")
                    except discord.Forbidden:
                        pass
            if channel_id and channel_msg and not self._is_welcomed(user_key):
                channel = self.bot.get_channel(channel_id)
                if channel:
                    try:
                        await channel.send(
                            self.format_msg(channel_msg, after),
                            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[after])
                        )
                    except discord.HTTPException:
                        return
                    self._mark_welcomed(user_key)
        else:
            if role_id:
                role = after.guild.get_role(role_id)
                if role and role in after.roles:
                    try:
                        if after.guild.me.guild_permissions.manage_roles and role < after.guild.me.top_role:
                            await after.remove_roles(role, reason="Vanity substring no longer present.")
                    except discord.Forbidden:
                        pass

    @vanity.error
    async def vanity_error(self, ctx, error):
        if isinstance(error, commands.CheckFailure):
            await ctx.send("-# you need administrator permissions to use this")


async def setup(bot):
    await bot.add_cog(Vanity(bot))
