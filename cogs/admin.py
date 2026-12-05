import asyncio
from contextlib import suppress
from datetime import datetime, timedelta, timezone

import discord
from discord import ui
from discord.ext import commands

from utils import (
    ALIASES_FILE,
    BAIT_CONFIG_FILE,
    BAIT_DEFAULT_DELAY_SECONDS,
    CREATOR_ID,
    IGNORE_LIST_FILE,
    add_bait_exempt_role,
    add_pending_bait_ban,
    clear_bait_settings,
    clear_cmd_channel_rule,
    forgive_bait_user,
    format_bait_delay,
    get_aliases,
    get_bait_banned,
    get_bait_failed,
    get_bait_settings,
    get_cmd_channel_rule,
    get_cmd_channel_rules,
    get_config,
    get_embed_color,
    get_ignore_list,
    get_pending_bait_bans,
    help_meta,
    invalidate_aliases,
    invalidate_config,
    invalidate_ignore,
    is_creator,
    is_owner_or_creator,
    load_json,
    mark_bait_banned,
    mark_bait_failed,
    parse_bait_delay,
    remove_bait_exempt_role,
    remove_pending_bait_ban,
    save_bait_settings,
    save_json,
    set_bait_jailed_role,
    set_bait_logs_channel,
    set_bait_settings,
    set_cmd_channel_rule,
    update_config,
)
from v2ui import (
    OwnedLayoutView,
    PaginatorLayoutView,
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

# ── cogs/admin.py ───────────────────────────────────────────────
COG_META = {
    "category": "admin",
    "label": "Admin",
    "desc": "Server management and AI configuration.",
    "admin": True,
}


# ── Bait Config UI Components ────────────────────────────────────

class BaitDelayModal(ui.Modal, title="set bait delay"):
    delay_input = ui.TextInput(
        label="delay before ban (e.g. 12h, 30m, 1d)",
        placeholder="12h",
        max_length=20,
    )

    def __init__(self, parent: "BaitConfigView"):
        super().__init__()
        self.parent = parent
        cur = self.parent.settings.get("delay_seconds")
        if cur:
            self.delay_input.default = format_bait_delay(cur)

    async def on_submit(self, inter: discord.Interaction):
        raw = self.delay_input.value.strip()
        try:
            sec = parse_bait_delay(raw)
        except ValueError as exc:
            return await inter.response.send_message(f"-# {exc}", ephemeral=True)
        self.parent.settings["delay_seconds"] = sec
        await asyncio.to_thread(save_bait_settings, self.parent.guild.id, self.parent.settings)
        await inter.response.send_message(f"-# delay set to {format_bait_delay(sec)}", ephemeral=True)
        await self.parent.refresh_panel()


class BaitTrapChannelPickerView(ui.View):
    def __init__(self, parent: "BaitConfigView"):
        super().__init__(timeout=60)
        self.parent = parent
        select = ui.ChannelSelect(channel_types=[discord.ChannelType.text], placeholder="select bait trap channel...")

        async def cb(inter: discord.Interaction):
            ch = select.values[0]
            self.parent.settings["channel_id"] = str(ch.id)
            await asyncio.to_thread(save_bait_settings, self.parent.guild.id, self.parent.settings)
            await inter.response.send_message(f"-# trap channel set to <#{ch.id}>", ephemeral=True)
            await self.parent.refresh_panel()

        select.callback = cb
        self.add_item(select)


class BaitLogsChannelPickerView(ui.View):
    def __init__(self, parent: "BaitConfigView"):
        super().__init__(timeout=60)
        self.parent = parent
        select = ui.ChannelSelect(channel_types=[discord.ChannelType.text], placeholder="select bait logs channel...")

        async def cb(inter: discord.Interaction):
            ch = select.values[0]
            self.parent.settings["logs_channel_id"] = str(ch.id)
            await asyncio.to_thread(save_bait_settings, self.parent.guild.id, self.parent.settings)
            await inter.response.send_message(f"-# logs channel set to <#{ch.id}>", ephemeral=True)
            await self.parent.refresh_panel()

        select.callback = cb
        self.add_item(select)


class BaitJailedRolePickerView(ui.View):
    def __init__(self, parent: "BaitConfigView"):
        super().__init__(timeout=60)
        self.parent = parent
        select = ui.RoleSelect(placeholder="select jailed role...")

        async def cb(inter: discord.Interaction):
            role = select.values[0]
            me = getattr(self.parent.guild, "me", None)
            if me is not None and (not me.guild_permissions.manage_roles or role.managed or role >= me.top_role):
                return await inter.response.send_message(
                    "-# i can't manage that role. move my role above it and give manage_roles",
                    ephemeral=True,
                )
            self.parent.settings["jailed_role_id"] = str(role.id)
            await asyncio.to_thread(save_bait_settings, self.parent.guild.id, self.parent.settings)
            await inter.response.send_message(f"-# jailed role set to {role.mention}", ephemeral=True)
            await self.parent.refresh_panel()

        select.callback = cb
        self.add_item(select)


class BaitConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, guild: discord.Guild, settings: dict | None = None):
        super().__init__(author_id=author_id, timeout=180.0)
        self.guild = guild
        self.settings = settings if settings is not None else get_bait_settings(guild.id)
        self.rebuild()

    async def refresh_panel(self) -> None:
        self.settings = await asyncio.to_thread(get_bait_settings, self.guild.id)
        self.rebuild()
        check_limits(self)
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        enabled = bool(self.settings.get("enabled", False))
        trap_cid = self.settings.get("channel_id")
        logs_cid = self.settings.get("logs_channel_id")
        role_id = self.settings.get("jailed_role_id")
        action_mode = self.settings.get("action") or "jail"
        delay_sec = self.settings.get("delay_seconds") or BAIT_DEFAULT_DELAY_SECONDS

        top_row = title_row(
            "**bait trap configuration**",
            accessory=toggle_button(enabled, self._on_master_toggle, text="on" if enabled else "off"),
        )

        trap_label = f"<#{trap_cid}>" if trap_cid else "none"
        trap_row = setting_row(
            f"**trap channel**: {trap_label}",
            "messages posted here trigger bait punishment",
            accessory=edit_button(self._on_edit_trap),
        )

        logs_label = f"<#{logs_cid}>" if logs_cid else "none"
        logs_row = setting_row(
            f"**logs channel**: {logs_label}",
            "channel where bait audit logs are sent",
            accessory=edit_button(self._on_edit_logs),
        )

        role_label = f"<@&{role_id}>" if role_id else "none"
        role_row = setting_row(
            f"**jailed role**: {role_label}",
            "role applied when action is set to jail",
            accessory=edit_button(self._on_edit_role),
        )

        delay_str = format_bait_delay(delay_sec)
        delay_row = setting_row(
            f"**ban delay**: {delay_str}",
            "delay before automated ban executes",
            accessory=edit_button(self._on_edit_delay),
        )

        action_btn = action_button(f"mode: {action_mode}", self._on_toggle_action)

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            trap_row,
            logs_row,
            role_row,
            delay_row,
            sep(),
            discord.ui.ActionRow(action_btn),
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        if not self.settings.get("channel_id"):
            await interaction.response.send_message("-# set a trap channel first", ephemeral=True)
            return
        cur = bool(self.settings.get("enabled", False))
        if (
            not cur
            and (self.settings.get("action") or "jail") == "jail"
            and not self.settings.get("jailed_role_id")
        ):
            await interaction.response.send_message(
                "-# set a jailed role first (or switch mode to timeout)",
                ephemeral=True,
            )
            return
        self.settings["enabled"] = not cur
        await asyncio.to_thread(save_bait_settings, self.guild.id, self.settings)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_toggle_action(self, interaction: discord.Interaction) -> None:
        cur = self.settings.get("action") or "jail"
        nxt = "timeout" if cur == "jail" else "jail"
        self.settings["action"] = nxt
        await asyncio.to_thread(save_bait_settings, self.guild.id, self.settings)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_edit_trap(self, interaction: discord.Interaction) -> None:
        view = BaitTrapChannelPickerView(self)
        await interaction.response.send_message("-# select bait trap channel:", view=view, ephemeral=True)

    async def _on_edit_logs(self, interaction: discord.Interaction) -> None:
        view = BaitLogsChannelPickerView(self)
        await interaction.response.send_message("-# select bait logs channel:", view=view, ephemeral=True)

    async def _on_edit_role(self, interaction: discord.Interaction) -> None:
        view = BaitJailedRolePickerView(self)
        await interaction.response.send_message("-# select jailed role:", view=view, ephemeral=True)

    async def _on_edit_delay(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(BaitDelayModal(self))


class AdminCog(commands.Cog, name="Admin"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._config_lock = asyncio.Lock()
        self._aliases_lock = asyncio.Lock()
        self._ignore_lock = asyncio.Lock()
        self._bait_tasks: dict[tuple[int, int], asyncio.Task] = {}
        self._bait_user_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._bait_global_lock = asyncio.Lock()

    async def cog_load(self):
        self._bait_restore_task = asyncio.create_task(self._restore_bait_tasks())

    def cog_unload(self):
        for task in self._bait_tasks.values():
            task.cancel()
        restore_task = getattr(self, "_bait_restore_task", None)
        if restore_task:
            restore_task.cancel()

    def _is_bait_manager(self, ctx: commands.Context) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        if getattr(ctx.author.guild_permissions, "administrator", False):
            return True
        whitelist = get_config().get(str(ctx.guild.id), {}).get("whitelist", [])
        return str(ctx.author.id) in {str(uid) for uid in whitelist}

    def _is_bait_exempt_member(self, member: discord.Member, settings: dict) -> bool:
        if member.bot:
            return True
        if member.guild and member.id == getattr(member.guild, "owner_id", None):
            return True
        if is_creator(member.id):
            return True
        if getattr(member.guild_permissions, "administrator", False):
            return True
        whitelist = get_config().get(str(member.guild.id), {}).get("whitelist", [])
        if str(member.id) in {str(uid) for uid in whitelist}:
            return True
        exempt_roles = {str(rid) for rid in settings.get("exempt_role_ids") or []}
        return any(str(role.id) in exempt_roles for role in getattr(member, "roles", []))

    def _bot_can_manage_role(self, guild: discord.Guild, role: discord.Role) -> bool:
        me = guild.me
        if me is None:
            return False
        return me.guild_permissions.manage_roles and not role.managed and role < me.top_role

    async def _send_bait_log(self, guild: discord.Guild, title: str, lines: list[str]) -> None:
        settings = await asyncio.to_thread(get_bait_settings, guild.id)
        channel_id = settings.get("logs_channel_id")
        if not channel_id or not str(channel_id).isdigit():
            return
        channel = self.bot.get_channel(int(channel_id))
        if not channel:
            return
        try:
            embed = discord.Embed(
                title=title,
                description="\n".join(lines)[:4000],
                color=get_embed_color(guild.id),
            )
            await channel.send(embed=embed)
        except discord.HTTPException:
            pass

    async def _restore_bait_tasks(self) -> None:
        await self.bot.wait_until_ready()
        config = await asyncio.to_thread(load_json, BAIT_CONFIG_FILE) or {}
        if not isinstance(config, dict):
            return
        for guild_id, settings in config.items():
            if not isinstance(settings, dict):
                continue
            pending = settings.get("pending") or {}
            if not isinstance(pending, dict):
                continue
            for entry in pending.values():
                if not isinstance(entry, dict):
                    continue
                user_id = entry.get("user_id")
                ban_at = entry.get("ban_at")
                if user_id and ban_at:
                    try:
                        self._schedule_bait_ban(int(guild_id), int(user_id), ban_at)
                    except (ValueError, TypeError):
                        continue

    def _schedule_bait_ban(self, guild_id: int, user_id: int, ban_at: str) -> None:
        key = (guild_id, user_id)
        old_task = self._bait_tasks.pop(key, None)
        if old_task:
            old_task.cancel()
        self._bait_tasks[key] = asyncio.create_task(self._bait_ban_after(guild_id, user_id, ban_at))

    async def _bait_ban_after(self, guild_id: int, user_id: int, ban_at: str) -> None:
        try:
            try:
                ban_time = datetime.fromisoformat(ban_at)
            except (ValueError, TypeError):
                ban_time = datetime.now(timezone.utc)
            if ban_time.tzinfo is None:
                ban_time = ban_time.replace(tzinfo=timezone.utc)
            delay = max(0.0, (ban_time - datetime.now(timezone.utc)).total_seconds())
            if delay:
                await asyncio.sleep(delay)

            guild = self.bot.get_guild(guild_id)
            if guild is None:
                await asyncio.to_thread(remove_pending_bait_ban, guild_id, user_id)
                return
            settings = await asyncio.to_thread(get_bait_settings, guild_id)
            pending = settings.get("pending", {}).get(str(user_id))
            if not pending:
                return

            # Re-check exemptions — user may have become admin/whitelisted/exempt
            member = guild.get_member(user_id)
            if member and self._is_bait_exempt_member(member, settings):
                await asyncio.to_thread(remove_pending_bait_ban, guild_id, user_id)
                with suppress(discord.HTTPException):
                    await self._revert_bait_action(guild, pending)
                await self._send_bait_log(
                    guild,
                    "Bait ban cancelled",
                    [f"User ID: `{user_id}`", "Reason: user is now exempt"],
                )
                return

            await guild.ban(discord.Object(id=user_id), reason="Bait channel delayed ban")
            await asyncio.to_thread(
                mark_bait_banned, guild_id, user_id, banned_at=datetime.now(timezone.utc).isoformat()
            )
            await self._send_bait_log(guild, "Bait ban completed", [f"User ID: `{user_id}`"])
        except asyncio.CancelledError:
            raise
        except discord.Forbidden:
            await asyncio.to_thread(
                mark_bait_failed,
                guild_id,
                user_id,
                failed_at=datetime.now(timezone.utc).isoformat(),
                reason="missing ban permissions or role hierarchy",
            )
            guild = self.bot.get_guild(guild_id)
            if guild:
                await self._send_bait_log(
                    guild,
                    "Bait ban failed",
                    [f"User ID: `{user_id}`", "Reason: missing ban permissions or role hierarchy"],
                )
        except discord.HTTPException as exc:
            await asyncio.to_thread(
                mark_bait_failed,
                guild_id,
                user_id,
                failed_at=datetime.now(timezone.utc).isoformat(),
                reason=str(exc),
            )
            guild = self.bot.get_guild(guild_id)
            if guild:
                await self._send_bait_log(guild, "Bait ban failed", [f"User ID: `{user_id}`", f"Reason: `{exc}`"])
        finally:
            # only pop if we're still the registered task — a re-schedule
            # may have replaced us under the same key while we were awaiting
            if self._bait_tasks.get((guild_id, user_id)) is asyncio.current_task():
                self._bait_tasks.pop((guild_id, user_id), None)
            lock = self._bait_user_locks.get((guild_id, user_id))
            if lock is None or not lock.locked():
                self._bait_user_locks.pop((guild_id, user_id), None)

    async def _apply_bait_action(
        self, member: discord.Member, settings: dict, until: datetime,
    ) -> tuple[str, int | None]:
        action = settings.get("action") or "jail"
        if action == "timeout":
            await member.timeout(until, reason="Bait channel trigger")
            return "timeout applied", None

        role_id = settings.get("jailed_role_id")
        role = member.guild.get_role(int(role_id)) if role_id and str(role_id).isdigit() else None
        if role is None:
            raise RuntimeError("jailed role is not configured")
        await member.add_roles(role, reason="Bait channel trigger")
        return "jailed role added", role.id

    async def _revert_bait_action(self, guild: discord.Guild, entry: dict) -> str:
        raw_uid = str(entry.get("user_id") or "")
        if not raw_uid.isdigit():
            return "invalid user id"
        member = guild.get_member(int(raw_uid))
        if member is None:
            return "member not in server"
        if entry.get("action") == "timeout":
            await member.timeout(None, reason="Bait forgiven/cancelled")
            return "timeout removed"
        # Use the role that was actually applied; fall back to current settings for old entries
        role_id = entry.get("applied_role_id")
        if not role_id:
            role_id = (await asyncio.to_thread(get_bait_settings, guild.id)).get("jailed_role_id")
        role = guild.get_role(int(role_id)) if role_id and str(role_id).isdigit() else None
        if role and role in member.roles:
            await member.remove_roles(role, reason="Bait forgiven/cancelled")
            return "jailed role removed"
        return "no jail role to remove"

    def _bait_status_lines(self, guild: discord.Guild, settings: dict) -> list[str]:
        cid = settings.get("channel_id")
        lcid = settings.get("logs_channel_id")
        jrid = settings.get("jailed_role_id")
        channel = guild.get_channel(int(cid)) if cid and str(cid).isdigit() else None
        logs = guild.get_channel(int(lcid)) if lcid and str(lcid).isdigit() else None
        jail_role = guild.get_role(int(jrid)) if jrid and str(jrid).isdigit() else None
        exempt_roles = [guild.get_role(int(rid)) for rid in settings.get("exempt_role_ids") or [] if str(rid).isdigit()]
        exempt_text = ", ".join(role.mention for role in exempt_roles if role) or "none"
        return [
            f"bait: {'on' if settings.get('enabled') else 'off'}",
            f"channel: {channel.mention if channel else 'not set'}",
            f"delay: {format_bait_delay(settings.get('delay_seconds'))}",
            f"action: {settings.get('action') or 'jail'}",
            f"jailed role: {jail_role.mention if jail_role else 'not set'}",
            f"logs: {logs.mention if logs else 'not set'}",
            f"exempt roles: {exempt_text}",
            "whitelist exempt: yes",
            f"pending bans: {len(settings.get('pending') or {})}",
            f"bait bans: {len(settings.get('banned') or {})}",
        ]

    def _parse_bait_user_id(self, raw: str) -> int | None:
        value = (raw or "").strip()
        if value.startswith("<@") and value.endswith(">"):
            value = value[2:-1].lstrip("!")
        try:
            return int(value)
        except ValueError:
            return None

    def _format_bait_entry(self, guild: discord.Guild, entry: dict, *, banned: bool = False) -> str:
        uid = entry.get("user_id")
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        user_text = member.mention if member else f"`{uid}`"
        when_key = "banned_at" if banned else "ban_at"
        when = entry.get(when_key)
        time_text = "unknown time"
        if when:
            try:
                dt = datetime.fromisoformat(when)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                time_text = discord.utils.format_dt(dt, style="R")
            except (ValueError, TypeError):
                time_text = str(when)
        label = "banned" if banned else "bans"
        return f"{user_text} · {label} {time_text} · action {entry.get('action', 'jail')}"

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot:
            return
        if not isinstance(message.author, discord.Member):
            return

        settings = await asyncio.to_thread(get_bait_settings, message.guild.id)
        if not settings.get("enabled"):
            return
        if str(settings.get("channel_id") or "") != str(message.channel.id):
            return
        if self._is_bait_exempt_member(message.author, settings):
            return

        # per-user lock to prevent double pending race
        key = (message.guild.id, message.author.id)
        lock = self._bait_user_locks.get(key)
        if lock is None:
            lock = self._bait_user_locks[key] = asyncio.Lock()
        try:
            async with lock:
                settings = await asyncio.to_thread(get_bait_settings, message.guild.id)
                if not settings.get("enabled"):
                    return
                if str(settings.get("channel_id") or "") != str(message.channel.id):
                    return
                if self._is_bait_exempt_member(message.author, settings):
                    return

                pending = settings.get("pending") or {}
                if str(message.author.id) in pending:
                    with suppress(discord.HTTPException):
                        await message.delete()
                    return
                for entry in pending.values():
                    if isinstance(entry, dict) and entry.get("user_id") == str(message.author.id):
                        with suppress(discord.HTTPException):
                            await message.delete()
                        return

                now = datetime.now(timezone.utc)
                try:
                    delay_seconds = int(settings.get("delay_seconds") or BAIT_DEFAULT_DELAY_SECONDS)
                except (TypeError, ValueError):
                    delay_seconds = BAIT_DEFAULT_DELAY_SECONDS
                delay_seconds = max(60, min(delay_seconds, 28 * 24 * 60 * 60))
                ban_at = now + timedelta(seconds=delay_seconds)

                deleted = "yes"
                try:
                    await message.delete()
                except discord.HTTPException:
                    deleted = "no"

                try:
                    action_result, applied_role_id = await self._apply_bait_action(message.author, settings, ban_at)
                except Exception as exc:
                    await self._send_bait_log(
                        message.guild,
                        "Bait action failed",
                        [f"User: {message.author.mention} / `{message.author.id}`", f"Reason: `{exc}`"],
                    )
                    return

                await asyncio.to_thread(
                    add_pending_bait_ban,
                    message.guild.id,
                    user_id=message.author.id,
                    channel_id=message.channel.id,
                    message_id=message.id,
                    action=settings.get("action") or "jail",
                    triggered_at=now.isoformat(),
                    ban_at=ban_at.isoformat(),
                    applied_role_id=applied_role_id,
                )
                self._schedule_bait_ban(message.guild.id, message.author.id, ban_at.isoformat())
                await self._send_bait_log(
                    message.guild,
                    "Bait triggered",
                    [
                        f"User: {message.author.mention} / `{message.author.id}`",
                        f"Channel: {message.channel.mention}",
                        f"Action: {settings.get('action') or 'jail'} ({action_result})",
                        f"Ban: {discord.utils.format_dt(ban_at, style='R')}",
                        f"Message deleted: {deleted}",
                    ],
                )
        finally:
            if not lock.locked() and self._bait_user_locks.get(key) is lock:
                self._bait_user_locks.pop(key, None)

    # ── whitelist ──────────────────────────────────────────────
    @commands.command(name="whitelist")
    @help_meta(
        usage=".whitelist @user",
        desc="toggles a user on or off the staff whitelist.",
        section="Server Management",
        owner=True,
        examples=[".whitelist", ".whitelist @user"],
        params=[
            {"name": "user", "type": "discord.Member", "required": False, "desc": "The member to toggle. Omit to see usage."},
        ],
        note="Only the bot owner/creator can manage the whitelist.",
    )
    async def whitelist(self, ctx, user: discord.Member = None):
        if not is_owner_or_creator(ctx):
            return await ctx.send("owner only")
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")

        if not user:
            return await ctx.send("`.whitelist @user` to toggle them")

        action = None
        def _m(cfg):
            nonlocal action
            gid = str(ctx.guild.id)
            gcfg = cfg.setdefault(gid, {})
            wl = list(dict.fromkeys(str(w) for w in gcfg.get('whitelist', [])))
            uid = str(user.id)
            if uid in wl:
                wl.remove(uid)
                action = "remove"
            else:
                wl.append(uid)
                action = "add"
            gcfg['whitelist'] = wl
        try:
            await update_config(_m)
        except Exception:
            return await ctx.send("-# couldn't save, try again")

        if action == "remove":
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
        else:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    # ── whitelistshow ──────────────────────────────────────────
    @commands.command(name="whitelistshow")
    @help_meta(
        usage=".whitelistshow",
        desc="shows all users currently on the staff whitelist.",
        section="Server Management",
        owner=True,
        examples=[".whitelistshow"],
        params=[],
        note="Only the bot owner/creator can view this.",
    )
    async def whitelist_show(self, ctx):
        if not is_owner_or_creator(ctx):
            return await ctx.send("owner only")
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")

        config = await asyncio.to_thread(get_config)
        whitelist_ids = config.get(str(ctx.guild.id), {}).get('whitelist', [])

        if not whitelist_ids:
            return await ctx.send("-# no one whitelisted yet")

        lines = [f"• <@{uid}>" for uid in whitelist_ids]
        view = PaginatorLayoutView(
            author_id=ctx.author.id,
            items=lines,
            title="**antiblack whitelist**",
            per_page=15,
            guild_id=ctx.guild.id,
        )
        await send_panel(ctx, view)

    # ── setcolor ───────────────────────────────────────────────
    @commands.command(name='setcolor')
    @help_meta(
        usage=".setcolor #HEX",
        desc="changes the embed accent colour for this server.",
        section="Server Management",
        owner=True,
        examples=[".setcolor #FF0000", ".setcolor FF0000"],
        params=[
            {"name": "color", "type": "str", "required": True, "desc": "Hex colour code with or without #."},
        ],
        note="Only the bot owner/creator can change the colour.",
    )
    async def setcolor(self, ctx, color: str):
        if not is_owner_or_creator(ctx):
            return await ctx.send("no perms")
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")

        color = color.strip('#')
        try:
            color_int = int(color, 16) & 0xFFFFFF
        except ValueError:
            return await ctx.send("invalid color, use hex like `#FF0000` or `FF0000`")

        def _m(cfg):
            cfg.setdefault(str(ctx.guild.id), {})['embed_color'] = color_int
        try:
            await update_config(_m)
        except Exception:
            return await ctx.send("-# couldn't save, try again")
        embed = discord.Embed(description="nya?", color=color_int)
        await ctx.send(embed=embed)

    # ── ignore ─────────────────────────────────────────────────
    @commands.command(name="ignore")
    @help_meta(
        usage=".ignore @user",
        desc="toggles ignoring a user — the bot won't respond to them in ai channels.",
        section="Server Management",
        owner=True,
        examples=[".ignore @user"],
        params=[
            {"name": "user", "type": "discord.Member", "required": True, "desc": "The member to ignore or unignore."},
        ],
        note="Bot creator only.",
    )
    async def ignore_user(self, ctx, user: discord.Member = None):
        # the ignore list is GLOBAL (all guilds) — only the creator can manage it
        if not is_creator(ctx.author.id):
            return await ctx.send("no perms")
        if not user:
            return await ctx.send(".ignore @user")
        async with self._ignore_lock:
            ignore_list = load_json(IGNORE_LIST_FILE)
            if user.id not in ignore_list:
                ignore_list.append(user.id)
                save_json(IGNORE_LIST_FILE, ignore_list)
                invalidate_ignore()
                action = "add"
            else:
                ignore_list.remove(user.id)
                save_json(IGNORE_LIST_FILE, ignore_list)
                invalidate_ignore()
                action = "remove"
        if action == "add":
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        else:
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

    # ── ignorelist ────────────────────────────────────────────
    @commands.command(name="ignorelist")
    @help_meta(
        usage=".ignorelist",
        desc="shows all users currently ignored by the bot in ai channels.",
        section="Server Management",
        staff=True,
        examples=[".ignorelist"],
        params=[],
        note="Staff only (whitelisted users).",
    )
    async def ignore_list(self, ctx):
        if ctx.guild is None:
            return
        config = get_config()
        guild_config = config.get(str(ctx.guild.id), {})
        whitelist = guild_config.get('whitelist', [])
        if not is_owner_or_creator(ctx) and str(ctx.author.id) not in {str(uid) for uid in whitelist}:
            return await ctx.send("no perms")
        ignore_list = get_ignore_list()
        if not is_creator(ctx.author.id):
            ignore_list = [
                uid for uid in ignore_list
                if str(uid).isdigit() and ctx.guild.get_member(int(uid)) is not None
            ]
        if not ignore_list:
            return await ctx.send("-# no one is ignored")
        lines = [f"• <@{uid}>" for uid in ignore_list]
        view = PaginatorLayoutView(
            author_id=ctx.author.id,
            items=lines,
            title="**ignored users**",
            per_page=15,
            guild_id=ctx.guild.id,
        )
        await send_panel(ctx, view)

    # ── confess set ────────────────────────────────────────────
    @commands.command(name="confess")
    @help_meta(
        usage=".confess set #channel",
        desc="sets the confession channel for the server.",
        section="Server Management",
        admin=True,
        examples=[".confess set #confessions"],
        params=[
            {"name": "action", "type": "str", "required": False, "desc": "Currently only `set` is supported."},
            {"name": "channel", "type": "discord.TextChannel", "required": False, "desc": "The channel to send confessions to."},
        ],
        note="Admin only.",
    )
    async def confess_prefix(self, ctx, action: str = None, channel: discord.TextChannel = None):
        if action == "set":
            if ctx.guild is None:
                return
            perms = getattr(ctx.author, "guild_permissions", None)
            if not is_owner_or_creator(ctx) and not (perms and perms.administrator):
                await ctx.send("admin only")
                return

            if not channel:
                await ctx.send("mention a channel. `.confess set #channel`")
                return

            def _m(cfg):
                cfg.setdefault(str(ctx.guild.id), {})['confession_channel'] = str(channel.id)
            try:
                await update_config(_m)
            except Exception:
                return await ctx.send("-# couldn't save, try again")
            await ctx.send(f"drama on {channel.mention} now on.")
        else:
            await ctx.send("Usage: `.confess set #channel`")

    # ── alias ──────────────────────────────────────────────────
    @commands.command(name="alias")
    @help_meta(
        usage=".alias <new> <existing>  ·  .alias remove <name>",
        desc="lists, adds, or removes custom command aliases.",
        section="Server Management",
        admin=True,
        examples=[".alias", ".alias bb .bday", ".alias remove bb"],
        params=[
            {"name": "new", "type": "str", "required": False, "desc": "The new alias name."},
            {"name": "existing", "type": "str", "required": False, "desc": "The existing command to alias."},
            {"name": "action", "type": "str", "required": False, "desc": "Use `remove` to delete an alias."},
        ],
        note="Anyone can view the alias list. Adding/removing requires bot creator. Built-in aliases are shown automatically.",
    )
    async def alias(self, ctx, *args: str):
        """List, add, or remove custom command aliases."""
        # ── show list (anyone) ────────────────────────────────
        if not args:
            return await self._show_alias_list(ctx)

        # ── modifications: creator only ───────────────────────
        if not is_creator(ctx.author.id):
            return await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

        action = args[0].lower()

        # remove
        if action in ("remove", "rm", "del", "delete"):
            if len(args) < 2:
                return await ctx.send("-# `.alias remove <name>`")
            name = args[1].lower().lstrip(".")
            async with self._aliases_lock:
                data = await asyncio.to_thread(load_json, ALIASES_FILE) or {}
                if name not in data:
                    found = False
                else:
                    del data[name]
                    await asyncio.to_thread(save_json, ALIASES_FILE, data)
                    invalidate_aliases()
                    found = True
            if not found:
                return await ctx.send(f"-# `{name}` isn't a custom alias")
            return await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

        # add — accepts both `.alias add <new> <target>` and `.alias <new> <target>`
        if action == "add" and len(args) >= 3:
            new_name, target = args[1], args[2]
        elif len(args) >= 2:
            new_name, target = args[0], args[1]
        else:
            return await ctx.send(
                "-# usage: `.alias <new> <existing>` or `.alias remove <name>`"
            )

        new_name = new_name.lower().lstrip(".")
        target = target.lower().lstrip(".")

        if not self.bot.get_command(target):
            return await ctx.send(f"-# `{target}` isn't a real command")

        # don't shadow a real command or built-in alias
        if self.bot.get_command(new_name):
            return await ctx.send(
                f"-# `{new_name}` is already a command (or built-in alias)"
            )

        async with self._aliases_lock:
            data = await asyncio.to_thread(load_json, ALIASES_FILE) or {}
            if new_name in data:
                return await ctx.send(f"-# `{new_name}` is already a custom alias for `.{data[new_name]}` — remove it first")
            data[new_name] = target
            await asyncio.to_thread(save_json, ALIASES_FILE, data)
            invalidate_aliases()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    async def _show_alias_list(self, ctx):
        builtin_lines = []
        for cmd in sorted(self.bot.commands, key=lambda c: c.name):
            if cmd.aliases:
                aka = ", ".join(f"`.{a}`" for a in cmd.aliases)
                builtin_lines.append(f"`.{cmd.name}` → {aka}")

        custom = await asyncio.to_thread(get_aliases) or {}
        custom_lines = [
            f"`.{a}` → `.{t}`" for a, t in sorted(custom.items())
        ]

        if not builtin_lines and not custom_lines:
            return await ctx.send("-# no aliases yet — add one with `.alias <new> <existing>`")

        all_lines = []
        if custom_lines:
            all_lines.append("**custom aliases**:")
            all_lines.extend(f"• {line}" for line in custom_lines)
        if builtin_lines:
            all_lines.append("**built-in aliases**:")
            all_lines.extend(f"• {line}" for line in builtin_lines)

        view = PaginatorLayoutView(
            author_id=ctx.author.id,
            items=all_lines,
            title="**command aliases**",
            per_page=15,
            guild_id=ctx.guild.id if ctx.guild else None,
        )
        await send_panel(ctx, view)

    # ── purge ─────────────────────────────────────────────────
    @commands.group(name="purge", invoke_without_command=True)
    @help_meta(
        usage=".purge  ·  .purge bots [limit]",
        desc="shows purge subcommands. `.purge bots` bulk-deletes bot and prefix messages.",
        section="Moderation",
        examples=[".purge", ".purge bots 100"],
        params=[],
        note="Subcommand: `bots`.",
    )
    async def purge_group(self, ctx):
        await ctx.send("-# subcommands: `bots` — `.purge bots`")

    # ── bait ──────────────────────────────────────────────────
    @commands.group(name="bait", invoke_without_command=True)
    @help_meta(
        usage=".bait <set|off|status|logs|jailrole|exempt|unexempt|pending|banned|forgive>",
        desc=(
            "configures a bait channel that deletes messages, jails or timeouts users, "
            "then bans them."
        ),
        section="Moderation",
        admin=True,
        examples=[".bait set #trap 12h jail", ".bait pending", ".bait forgive @user appealed"],
        params=[],
        note="Admins, whitelisted members, owner/creator, bots, and exempt roles are never punished.",
    )
    async def bait_group(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        await ctx.send(
            "-# usage:\n"
            "`.bait set #channel [delay] [jail|timeout]`\n"
            "`.bait off`\n"
            "`.bait status`\n"
            "`.bait pending` / `.bait banned`\n"
            "`.bait forgive @user [reason]`"
        )

    @bait_group.command(name="config")
    @help_meta(
        usage=".bait config",
        desc="interactive components v2 panel to configure bait trap settings.",
        section="Moderation",
        admin=True,
        examples=[".bait config"],
        params=[],
        note="Administrator or whitelisted manager only.",
    )
    async def bait_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        settings = await asyncio.to_thread(get_bait_settings, ctx.guild.id)
        view = BaitConfigView(ctx.author.id, ctx.guild, settings=settings)
        await send_panel(ctx, view)

    @bait_group.command(name="set")
    @help_meta(
        usage=".bait set #channel [delay] [jail|timeout]",
        desc="sets the bait channel. users are jailed or timed out, then banned after the delay.",
        section="Moderation",
        admin=True,
        examples=[".bait set #trap", ".bait set #trap 12h jail", ".bait set #trap 6h timeout"],
        params=[
            {"name": "channel", "type": "discord.TextChannel", "required": True, "desc": "The bait channel."},
            {"name": "delay", "type": "str", "required": False, "desc": "Delay before ban: 30m, 12h, 1d. Default 12h."},
            {
                "name": "action",
                "type": "str",
                "required": False,
                "desc": "Immediate action: jail or timeout. Default jail.",
            },
        ],
        note="Jail mode requires `.bait jailrole @role` first.",
    )
    async def bait_set(
        self,
        ctx: commands.Context,
        channel: discord.TextChannel = None,
        delay: str = None,
        action: str = "jail",
    ):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        if channel is None:
            return await ctx.send("-# usage: `.bait set #channel [delay] [jail|timeout]`")

        if delay and delay.lower() in ("jail", "timeout"):
            action = delay
            delay = None
        action = (action or "jail").lower().strip()
        if action not in ("jail", "timeout"):
            return await ctx.send("-# action must be `jail` or `timeout`")
        try:
            delay_seconds = parse_bait_delay(delay)
        except ValueError as exc:
            return await ctx.send(f"-# {exc}")

        me = ctx.guild.me
        if me is None or not me.guild_permissions.ban_members:
            return await ctx.send("-# i need `ban_members` for bait")
        perms = channel.permissions_for(me)
        if not perms.manage_messages:
            return await ctx.send("-# i need `manage_messages` in that channel")
        if action == "timeout" and not me.guild_permissions.moderate_members:
            return await ctx.send("-# i need `moderate_members` for timeout bait")
        if action == "jail":
            settings = get_bait_settings(ctx.guild.id)
            role_id = settings.get("jailed_role_id")
            role = ctx.guild.get_role(int(role_id)) if role_id and str(role_id).isdigit() else None
            if role is None:
                return await ctx.send("-# set jailed role first: `.bait jailrole @role`")
            if not self._bot_can_manage_role(ctx.guild, role):
                return await ctx.send("-# i can't manage that jailed role. move my role above it and give manage_roles")

        set_bait_settings(ctx.guild.id, channel_id=channel.id, delay_seconds=delay_seconds, action=action)
        await ctx.send(f"-# bait set: {channel.mention} · {format_bait_delay(delay_seconds)} · `{action}`")

    @bait_group.command(name="off")
    @help_meta(
        usage=".bait off",
        desc="disables bait and cancels all pending bait bans.",
        section="Moderation",
        admin=True,
        examples=[".bait off"],
        params=[],
        note="Cancels pending bans and tries to remove the immediate jail/timeout action.",
    )
    async def bait_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")

        pending = await asyncio.to_thread(get_pending_bait_bans, ctx.guild.id)
        failed = await asyncio.to_thread(get_bait_failed, ctx.guild.id)
        reverted = 0
        for entry in pending:
            raw_uid = str(entry.get("user_id") or "")
            if not raw_uid.isdigit():
                continue
            user_id = int(raw_uid)
            task = self._bait_tasks.pop((ctx.guild.id, user_id), None)
            if task:
                task.cancel()
            lock = self._bait_user_locks.get((ctx.guild.id, user_id))
            if lock is None or not lock.locked():
                self._bait_user_locks.pop((ctx.guild.id, user_id), None)
            try:
                await self._revert_bait_action(ctx.guild, entry)
                reverted += 1
            except discord.HTTPException:
                pass
        # failed entries never had jail role applied successfully — don't revert
        await asyncio.to_thread(clear_bait_settings, ctx.guild.id)
        total_cancelled = len(pending) + len(failed)
        await self._send_bait_log(
            ctx.guild,
            "Bait disabled",
            [f"By: {ctx.author.mention}", f"Pending/failed bans cancelled: `{total_cancelled}`"],
        )
        await ctx.send(f"-# bait off — cancelled {total_cancelled} pending/failed bans, reverted {reverted} users")

    @bait_group.command(name="status")
    @help_meta(
        usage=".bait status",
        desc="shows bait channel configuration, exempt roles, and pending/banned counts.",
        section="Moderation",
        admin=True,
        examples=[".bait status"],
        params=[],
        note="Shows exempt roles only; whitelisted members are always exempt.",
    )
    async def bait_status(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        await ctx.send("-# " + "\n-# ".join(self._bait_status_lines(ctx.guild, get_bait_settings(ctx.guild.id))))

    @bait_group.command(name="logs")
    @help_meta(
        usage=".bait logs #channel",
        desc="sets the channel where bait trigger, ban, and forgive events are logged.",
        section="Moderation",
        admin=True,
        examples=[".bait logs #mod-logs"],
        params=[{"name": "channel", "type": "discord.TextChannel", "required": True, "desc": "Log channel."}],
        note="Admin or whitelisted only.",
    )
    async def bait_logs(self, ctx: commands.Context, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        if channel is None:
            return await ctx.send("-# usage: `.bait logs #channel`")
        set_bait_logs_channel(ctx.guild.id, channel.id)
        await ctx.send(f"-# bait logs set to {channel.mention}")

    @bait_group.command(name="jailrole")
    @help_meta(
        usage=".bait jailrole @role",
        desc="sets the role used by jail-mode bait.",
        section="Moderation",
        admin=True,
        examples=[".bait jailrole @jailed"],
        params=[{"name": "role", "type": "discord.Role", "required": True, "desc": "Role to add when bait triggers."}],
        note="The bot must be able to add and remove this role.",
    )
    async def bait_jailrole(self, ctx: commands.Context, role: discord.Role = None):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        if role is None:
            return await ctx.send("-# usage: `.bait jailrole @role`")
        if not self._bot_can_manage_role(ctx.guild, role):
            return await ctx.send("-# i can't manage that role. move my role above it and give manage_roles")
        set_bait_jailed_role(ctx.guild.id, role.id)
        await ctx.send(f"-# bait jailed role set to {role.mention}")

    @bait_group.command(name="exempt")
    @help_meta(
        usage=".bait exempt @role",
        desc="adds a role that bait will ignore.",
        section="Moderation",
        admin=True,
        examples=[".bait exempt @staff"],
        params=[{"name": "role", "type": "discord.Role", "required": True, "desc": "Role to exempt."}],
        note="Owner/creator, admins, bots, and whitelisted members are already exempt.",
    )
    async def bait_exempt(self, ctx: commands.Context, role: discord.Role = None):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        if role is None:
            return await ctx.send("-# usage: `.bait exempt @role`")
        add_bait_exempt_role(ctx.guild.id, role.id)
        await ctx.send(f"-# bait will ignore {role.mention}")

    @bait_group.command(name="unexempt")
    @help_meta(
        usage=".bait unexempt @role",
        desc="removes a bait-exempt role.",
        section="Moderation",
        admin=True,
        examples=[".bait unexempt @staff"],
        params=[
            {
                "name": "role",
                "type": "discord.Role",
                "required": True,
                "desc": "Role to remove from bait exemptions.",
            }
        ],
        note="Does not affect the existing whitelist exemption.",
    )
    async def bait_unexempt(self, ctx: commands.Context, role: discord.Role = None):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        if role is None:
            return await ctx.send("-# usage: `.bait unexempt @role`")
        removed = remove_bait_exempt_role(ctx.guild.id, role.id)
        await ctx.send(f"-# {'removed' if removed else 'not exempt'}: {role.mention}")

    @bait_group.command(name="pending")
    @help_meta(
        usage=".bait pending",
        desc="lists users waiting for delayed bait bans.",
        section="Moderation",
        admin=True,
        examples=[".bait pending"],
        params=[],
        note="Use `.bait forgive @user` to cancel a pending bait ban.",
    )
    async def bait_pending(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        pending = get_pending_bait_bans(ctx.guild.id)
        if not pending:
            return await ctx.send("-# pending bans: none")
        lines = ["pending bans:"] + [self._format_bait_entry(ctx.guild, entry) for entry in pending[:20]]
        await ctx.send("-# " + "\n-# ".join(lines))

    @bait_group.command(name="banned")
    @help_meta(
        usage=".bait banned",
        desc="lists users banned by the bait system.",
        section="Moderation",
        admin=True,
        examples=[".bait banned"],
        params=[],
        note="Use `.bait forgive @user` to unban a bait-banned user.",
    )
    async def bait_banned(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        banned = get_bait_banned(ctx.guild.id)
        if not banned:
            return await ctx.send("-# bait bans: none")
        lines = ["bait bans:"] + [self._format_bait_entry(ctx.guild, entry, banned=True) for entry in banned[:20]]
        await ctx.send("-# " + "\n-# ".join(lines))

    @bait_group.command(name="forgive")
    @help_meta(
        usage=".bait forgive @user|user_id [reason]",
        desc="cancels a pending bait ban or unbans a user already banned by bait.",
        section="Moderation",
        admin=True,
        examples=[".bait forgive @user appealed", ".bait forgive 123456789012345678 verified human"],
        params=[
            {"name": "user", "type": "discord.Member|int", "required": True, "desc": "Pending or banned bait user."},
            {"name": "reason", "type": "str", "required": False, "desc": "Appeal/forgive reason."},
        ],
        note="Works for pending bait users and users in `.bait banned`.",
    )
    async def bait_forgive(self, ctx: commands.Context, user: str = None, *, reason: str = "no reason provided"):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._is_bait_manager(ctx):
            return await ctx.send("-# administrator or whitelisted only")
        user_id = self._parse_bait_user_id(user or "")
        if user_id is None:
            return await ctx.send("-# usage: `.bait forgive @user|user_id [reason]`")

        settings = get_bait_settings(ctx.guild.id)
        pending_entry = (settings.get("pending") or {}).get(str(user_id))
        banned_entry = (settings.get("banned") or {}).get(str(user_id))
        failed_entry = (settings.get("failed") or {}).get(str(user_id))
        if not pending_entry and not banned_entry and not failed_entry:
            return await ctx.send("-# that user is not in pending bans, bait bans, or failed bans")

        task = self._bait_tasks.pop((ctx.guild.id, user_id), None)
        if task:
            task.cancel()

        action_result = "none"
        if pending_entry or failed_entry:
            # Pending and failed both need action reverted (jail role / timeout)
            entry = forgive_bait_user(ctx.guild.id, user_id)
            try:
                action_result = await self._revert_bait_action(ctx.guild, entry)
            except discord.HTTPException as exc:
                action_result = f"revert failed: {exc}"
        else:
            # Banned — need to unban from Discord first, only remove from records on success
            try:
                await ctx.guild.unban(discord.Object(id=user_id), reason=f"Bait forgive by {ctx.author} - {reason}")
                action_result = "unbanned"
            except discord.NotFound:
                action_result = "not currently banned"
            except discord.HTTPException as exc:
                return await ctx.send(f"-# unban failed, keeping user in bait bans: `{exc}`")
            forgive_bait_user(ctx.guild.id, user_id)

        await self._send_bait_log(
            ctx.guild,
            "Bait forgive",
            [
                f"User ID: `{user_id}`",
                f"Moderator: {ctx.author.mention}",
                f"Reason: {reason}",
                f"Action reverted: {action_result}",
            ],
        )
        await ctx.send(f"-# forgiven `{user_id}` — {action_result}")

    # ── cmd channel rules ──────────────────────────────────────────
    @commands.group(name="cmd", invoke_without_command=True)
    @help_meta(
        usage=".cmd <allow|deny|clear|show>",
        desc="manages command channel rules — restrict or allow commands in specific channels.",
        section="Command Channels",
        examples=[".cmd allow #mod purge", ".cmd deny #general .ping", ".cmd show"],
        params=[],
        note="Admin only. Subcommands: allow, deny, clear, show.",
    )
    async def cmd_group(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not getattr(ctx.author.guild_permissions, "administrator", False):
            return await ctx.send("-# administrator only")

        await ctx.send(
            "-# usage:\n"
            "`.cmd allow <#ch>... <category|command>`\n"
            "`.cmd deny  <#ch>... <category|command>`\n"
            "`.cmd clear <category|command>`\n"
            "`.cmd show [category|command]`"
        )

    def _require_admin(self, ctx: commands.Context) -> bool:
        return bool(ctx.guild and getattr(ctx.author.guild_permissions, "administrator", False))

    def _parse_channel_ids(self, parts: list[str]) -> list[int]:
        ids: list[int] = []
        for p in parts:
            s = (p or "").strip()
            if s.startswith("<#") and s.endswith(">"):
                s = s[2:-1]
            try:
                ids.append(int(s))
            except ValueError:
                continue
        return ids

    @cmd_group.command(name="allow")
    @help_meta(
        usage=".cmd allow <#channel>... <category|command>",
        desc="restricts a category or command to only the specified channels.",
        section="Command Channels",
        examples=[".cmd allow #mod #staff purge", ".cmd allow #mod .ping"],
        params=[
            {"name": "channels", "type": "discord.TextChannel", "required": True, "desc": "One or more channel mentions."},
            {"name": "target", "type": "str", "required": True, "desc": "A command name (e.g. `.ping`) or category name."},
        ],
        note="Admin only. Overrides any existing rule for the target.",
    )
    async def cmd_allow(self, ctx: commands.Context, *args: str):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._require_admin(ctx):
            return await ctx.send("-# administrator only")

        if len(args) < 2:
            return await ctx.send("-# usage: `.cmd allow <#channel>... <category|command>`")

        channel_ids = []
        target_parts = []
        for a in args:
            parsed = self._parse_channel_ids([a])
            if parsed and not target_parts:
                channel_ids.extend(parsed)
            else:
                target_parts.append(a)

        if not channel_ids or not target_parts:
            return await ctx.send("-# couldn't resolve any channels. use mentions or ids.")

        target = " ".join(target_parts).strip().lower().lstrip(".")

        known = getattr(self.bot, "_known_rule_targets", set()) or set()
        if known and target not in known:
            return await ctx.send(f"-# unknown command or category `{target}`.")

        set_cmd_channel_rule(ctx.guild.id, target, "allow", channel_ids)
        await ctx.send(f"-# allowed `{target}` only in {len(channel_ids)} channel(s).")

    @cmd_group.command(name="deny")
    @help_meta(
        usage=".cmd deny <#channel>... <category|command>",
        desc="blocks a category or command in the specified channels.",
        section="Command Channels",
        examples=[".cmd deny #general .play", ".cmd deny #chat music"],
        params=[
            {"name": "channels", "type": "discord.TextChannel", "required": True, "desc": "One or more channel mentions."},
            {"name": "target", "type": "str", "required": True, "desc": "A command name (e.g. `.play`) or category name."},
        ],
        note="Admin only.",
    )
    async def cmd_deny(self, ctx: commands.Context, *args: str):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._require_admin(ctx):
            return await ctx.send("-# administrator only")

        if len(args) < 2:
            return await ctx.send("-# usage: `.cmd deny <#channel>... <category|command>`")

        channel_ids = []
        target_parts = []
        for a in args:
            parsed = self._parse_channel_ids([a])
            if parsed and not target_parts:
                channel_ids.extend(parsed)
            else:
                target_parts.append(a)

        if not channel_ids or not target_parts:
            return await ctx.send("-# couldn't resolve any channels. use mentions or ids.")

        target = " ".join(target_parts).strip().lower().lstrip(".")

        known = getattr(self.bot, "_known_rule_targets", set()) or set()
        if known and target not in known:
            return await ctx.send(f"-# unknown command or category `{target}`.")

        set_cmd_channel_rule(ctx.guild.id, target, "deny", channel_ids)
        await ctx.send(f"-# denied `{target}` in {len(channel_ids)} channel(s).")

    @cmd_group.command(name="clear")
    @help_meta(
        usage=".cmd clear <category|command>",
        desc="removes the channel rule for a category or command so it works everywhere again.",
        section="Command Channels",
        examples=[".cmd clear .ping", ".cmd clear music"],
        params=[
            {"name": "target", "type": "str", "required": True, "desc": "The command or category to clear the rule for."},
        ],
        note="Admin only. The command/category will work in all channels after clearing.",
    )
    async def cmd_clear(self, ctx: commands.Context, *args: str):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._require_admin(ctx):
            return await ctx.send("-# administrator only")

        if not args:
            return await ctx.send("-# usage: `.cmd clear <category|command>`")

        # target can contain spaces; rebuild from all args
        target = " ".join(a.strip() for a in args if a.strip()).lower().lstrip(".")

        known = getattr(self.bot, "_known_rule_targets", set()) or set()
        if known and target not in known:
            return await ctx.send(f"-# unknown command or category `{target}`.")

        clear_cmd_channel_rule(ctx.guild.id, target)
        await ctx.send(f"-# cleared rule for `{target}`.")

    @cmd_group.command(name="show")
    @help_meta(
        usage=".cmd show [category|command]",
        desc="shows active channel rules for this server, or for a specific target.",
        section="Command Channels",
        examples=[".cmd show", ".cmd show .ping"],
        params=[
            {"name": "target", "type": "str", "required": False, "desc": "Optional command or category to check."},
        ],
        note="Admin only. Run without arguments to see all rules.",
    )
    async def cmd_show(self, ctx: commands.Context, *args: str):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        if not self._require_admin(ctx):
            return await ctx.send("-# administrator only")

        if args:
            target = " ".join(a.strip() for a in args if a.strip()).lower().lstrip(".")
            rule = get_cmd_channel_rule(ctx.guild.id, target)
            if not rule:
                return await ctx.send(f"-# no rule for `{target}`.")
            return await ctx.send(
                f"-# rule for `{target}`: mode=`{rule.get('mode')}` channels={len(rule.get('channels') or [])}"
            )

        # show all targets for this guild
        targets = get_cmd_channel_rules().get(str(ctx.guild.id), {}).get("targets", {}) or {}
        if not targets:
            return await ctx.send("-# no command/channel rules set for this server.")

        lines = []
        for k, v in targets.items():
            lines.append(f"`{k}`: {v.get('mode')} · {len(v.get('channels') or [])} channel(s)")
        await ctx.send("-# active rules:\n" + "\n".join(lines))

    @purge_group.command(name="bots")
    @help_meta(
        usage=".purge bots [limit]",
        desc="bulk-deletes bot messages and prefix (`.`) messages in this channel.",
        section="Moderation",
        examples=[".purge bots", ".purge bots 100"],
        params=[
            {"name": "limit", "type": "int", "required": False, "desc": "Number of messages to scan (max 200, default 50)."},
        ],
        note="Requires manage_messages permission. Only deletes bot messages and messages starting with `.`.",
    )
    async def purge_bots(self, ctx, limit: int = 50):
        if ctx.guild is None:
            return await ctx.send("-# this command is guild-only.")
        perms = getattr(ctx.author, "guild_permissions", None)
        if not is_owner_or_creator(ctx) and not getattr(perms, "manage_messages", False):
            return await ctx.send("-# need `manage_messages` perm")

        # Fast predicate: only delete bot messages or messages that *start* with '.'
        # (guard against empty content to avoid extra work / errors)
        def _check(m: discord.Message) -> bool:
            if m.author.bot:
                return True
            c = m.content or ""
            return bool(c) and c[0] == "."

        # clamp limit to 1-200 to avoid negative or huge values
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        purge_limit = max(1, min(limit, 200))

        # Try bulk deletion for speed (discord.py versions vary).
        try:
            deleted = await ctx.channel.purge(
                limit=purge_limit,
                check=_check,
                bulk=True,
            )
        except TypeError:
            deleted = await ctx.channel.purge(
                limit=purge_limit,
                check=_check,
            )

        await ctx.send(f"-# purged {len(deleted)} messages", delete_after=5)

    async def _can_disable(self, ctx) -> bool:
        if is_creator(ctx.author.id):
            return True
        if ctx.guild and ctx.author.id == ctx.guild.owner_id:
            return True
        whitelist = (get_config() or {}).get(str(ctx.guild.id), {}).get("whitelist", [])
        return str(ctx.author.id) in {str(uid) for uid in whitelist}

    def _disabled_list_text(self, ctx) -> str:
        from utils import get_disabled_commands
        names = get_disabled_commands(ctx.guild.id)
        if not names:
            return "-# nothing disabled here."
        return "-# disabled here: " + ", ".join(f".{n}" for n in names)

    @commands.command(name="disable")
    @help_meta(
        section="Server Management",
        usage=".disable <command>  ·  .disable",
        desc="disables a command for this server (owner/creator/whitelist only).",
        examples=[".disable rtop", ".disable welcome test"],
        params=[
            {
                "name": "command",
                "type": "str",
                "required": False,
                "desc": "Command to disable. Omit to list disabled commands. `level` disables the leveling system.",
            },
        ],
        note="Guild owner, creator, or whitelisted users only.",
    )
    async def disable_cmd(self, ctx, *, command: str = None):
        """Disable a command for this guild, or the leveling system."""
        command = command.lower().strip() if command else None
        if command == "level":
            if ctx.guild is None:
                return await ctx.send("-# this command only works in servers.")
            if not await self._can_disable(ctx):
                return await ctx.send("-# no perms")
            lvl_cog = self.bot.get_cog("Leveling")
            if lvl_cog:
                if hasattr(lvl_cog, "_disabled_guilds"):
                    lvl_cog._disabled_guilds.add(str(ctx.guild.id))
            from utils import _db
            with _db() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS leveling_settings ("
                    "guild_id TEXT PRIMARY KEY, "
                    "notifications_enabled INTEGER DEFAULT 1, "
                    "disabled INTEGER DEFAULT 0)"
                )
                conn.execute(
                    "INSERT INTO leveling_settings (guild_id, notifications_enabled, disabled) "
                    "VALUES (?, 1, 1) "
                    "ON CONFLICT(guild_id) DO UPDATE SET disabled = 1",
                    (str(ctx.guild.id),)
                )
            return await ctx.send("-# leveling system disabled")

        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._can_disable(ctx):
            return await ctx.send("-# no perms")
        if command is None:
            return await ctx.send(self._disabled_list_text(ctx))
        cmd_name = command.lower().lstrip(".")
        cmd_name = get_aliases().get(cmd_name, cmd_name)
        if cmd_name in ("disable", "enable", "help"):
            return await ctx.send("-# can't disable that")
        cmd = self.bot.get_command(cmd_name)
        if cmd is None:
            return await ctx.send("-# no command called that")
        cmd_name = cmd.qualified_name.lower()
        from utils import add_disabled_command
        add_disabled_command(ctx.guild.id, cmd_name)
        await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

    @commands.command(name="enable")
    @help_meta(
        section="Server Management",
        usage=".enable <command>  ·  .enable",
        desc="re-enables a disabled command for this server (owner/creator/whitelist only).",
        examples=[".enable rtop"],
        params=[
            {
                "name": "command",
                "type": "str",
                "required": False,
                "desc": "Command to re-enable. Omit to list disabled commands. `level` re-enables the leveling system.",
            },
        ],
        note="Guild owner, creator, or whitelisted users only.",
    )
    async def enable_cmd(self, ctx, *, command: str = None):
        """Re-enable a command for this guild, or the leveling system."""
        command = command.lower().strip() if command else None
        if command == "level":
            if ctx.guild is None:
                return await ctx.send("-# this command only works in servers.")
            if not await self._can_disable(ctx):
                return await ctx.send("-# no perms")
            lvl_cog = self.bot.get_cog("Leveling")
            if lvl_cog:
                if hasattr(lvl_cog, "_disabled_guilds"):
                    lvl_cog._disabled_guilds.discard(str(ctx.guild.id))
            from utils import _db
            with _db() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS leveling_settings ("
                    "guild_id TEXT PRIMARY KEY, "
                    "notifications_enabled INTEGER DEFAULT 1, "
                    "disabled INTEGER DEFAULT 0)"
                )
                conn.execute(
                    "INSERT INTO leveling_settings (guild_id, notifications_enabled, disabled) "
                    "VALUES (?, 1, 0) "
                    "ON CONFLICT(guild_id) DO UPDATE SET disabled = 0",
                    (str(ctx.guild.id),)
                )
            return await ctx.send("-# leveling system enabled")

        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._can_disable(ctx):
            return await ctx.send("-# no perms")
        if command is None:
            return await ctx.send(self._disabled_list_text(ctx))
        cmd_name = command.lower().lstrip(".")
        cmd_name = get_aliases().get(cmd_name, cmd_name)
        if cmd_name in ("disable", "enable", "help"):
            return await ctx.send("-# can't enable that")
        cmd = self.bot.get_command(cmd_name)
        if cmd is None:
            return await ctx.send("-# no command called that")
        cmd_name = cmd.qualified_name.lower()
        from utils import remove_disabled_command
        remove_disabled_command(ctx.guild.id, cmd_name)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @commands.command(name="approve")
    @help_meta(
        section="Server Management",
        usage=".approve [guild_id]",
        desc="approves a server to allow bot commands",
        examples=[".approve", ".approve 123456789012345678"],
        params=[
            {
                "name": "guild_id",
                "type": "int",
                "required": False,
                "desc": "server id to approve. defaults to current server",
            },
        ],
        note="Bot creator only.",
    )
    async def approve_cmd(self, ctx, guild_id: int = None):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# creator only")
        gid = guild_id or (ctx.guild.id if ctx.guild else None)
        if not gid:
            return await ctx.send("-# specify a server id")
        from utils import set_guild_approved
        set_guild_approved(gid, True)
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @commands.command(name="unapprove")
    @help_meta(
        section="Server Management",
        usage=".unapprove [guild_id]",
        desc="unapproves a server to disable bot commands",
        examples=[".unapprove", ".unapprove 123456789012345678"],
        params=[
            {
                "name": "guild_id",
                "type": "int",
                "required": False,
                "desc": "server id to unapprove. defaults to current server",
            },
        ],
        note="Bot creator only.",
    )
    async def unapprove_cmd(self, ctx, guild_id: int = None):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# creator only")
        gid = guild_id or (ctx.guild.id if ctx.guild else None)
        if not gid:
            return await ctx.send("-# specify a server id")
        from utils import set_guild_approved
        set_guild_approved(gid, False)
        await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

    @commands.command(name="leaveserver")
    @help_meta(
        section="Server Management",
        usage=".leaveserver [guild_id]",
        desc="makes the bot leave a server",
        examples=[".leaveserver", ".leaveserver 123456789012345678"],
        params=[
            {
                "name": "guild_id",
                "type": "int",
                "required": False,
                "desc": "server id to leave. defaults to current server",
            },
        ],
        note="Bot creator only.",
    )
    async def leaveserver_cmd(self, ctx, guild_id: int = None):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# creator only")
        gid = guild_id or (ctx.guild.id if ctx.guild else None)
        if not gid:
            return await ctx.send("-# specify a server id")
        target_guild = self.bot.get_guild(int(gid))
        if not target_guild:
            return await ctx.send("-# server not found")
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        await target_guild.leave()


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminCog(bot))

