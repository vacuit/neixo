"""
cogs/bumps.py  —  disboard bump detection, bump reminders (v2 pilot) + bump leaderboard

Watches for Disboard's "Bump done!" message (DISBOARD_ID = 302050872383242240).
"""

import asyncio
import logging
import os
import re
import sqlite3 as _sql
import time
from datetime import datetime, timezone
from typing import Any

import discord
from discord import ui
from discord.ext import commands

from utils import (
    DATA_DIR,
    get_embed_color,
    help_meta,
    load_json_strict,
    save_json_strict,
)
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

# disboard's bot id + signal
DISBOARD_ID = 302050872383242240
DISBOARD_SIGNAL = "bump done"

# disboard's bump cooldown is 2h
BUMP_WINDOW_SECONDS = 7200

BUMPS_DB = f"{DATA_DIR}/bumps.db"
BUMPS_CONFIG_FILE = f"{DATA_DIR}/bumps_config.json"
os.makedirs(DATA_DIR, exist_ok=True)

_bump_conn: _sql.Connection | None = None

_MENTION_RE = re.compile(r"<@!?(\d+)>")

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Disboard bump tracking, reminders, and leaderboards.",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "channel_id": None,
    "role_id": None,
    "ping": False,
    "remind_text": None,
    "thanks_text": None,
    "auto_clean": False,
    "auto_lock": False,
    "next_bump_at": None,
}


def get_default_config() -> dict[str, Any]:
    return DEFAULT_CONFIG.copy()


def format_guild_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = get_default_config()
    if isinstance(raw, dict):
        cfg.update(raw)
    return cfg


def render_thanks_text(template: str, user_mention: str, count: int, streak: int) -> str:
    """Safely replace known placeholders in thank-you template without arbitrary format/eval."""
    res = template.replace("{user}", str(user_mention))
    res = res.replace("{count}", str(count))
    res = res.replace("{streak}", str(streak))
    return res


def render_remind_text(template: str | None, role_mention: str = "") -> str:
    """Format the bump reminder text with optional role mention."""
    if not template:
        if role_mention:
            return f"-# {role_mention} time to bump! `/bump` is ready."
        return "-# time to bump! `/bump` is ready."
    if "{role}" in template:
        return template.replace("{role}", role_mention).strip()
    if role_mention:
        return f"{role_mention} {template}".strip()
    return template.strip()


def compute_recovery_delay(next_bump_at: float | None, now: float) -> float | None:
    """Compute remaining delay for a reminder. Overdue returns 0.0, None if unset."""
    if next_bump_at is None:
        return None
    return max(0.0, float(next_bump_at) - float(now))


def _get_conn() -> _sql.Connection:
    global _bump_conn
    if _bump_conn is None:
        _bump_conn = _sql.connect(BUMPS_DB, check_same_thread=False, timeout=5.0)
        _bump_conn.execute("PRAGMA journal_mode=WAL")
        _bump_conn.execute("PRAGMA synchronous=NORMAL")
        _bump_conn.execute("PRAGMA busy_timeout=5000")
        _bump_conn.executescript("""
            CREATE TABLE IF NOT EXISTS bump_counts (
                guild_id  TEXT NOT NULL,
                user_id   TEXT NOT NULL,
                count     INTEGER DEFAULT 1,
                last_bump TEXT,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        cols = [r[1] for r in _bump_conn.execute("PRAGMA table_info(bump_counts)").fetchall()]
        if "current_streak" not in cols:
            _bump_conn.executescript(
                "ALTER TABLE bump_counts ADD COLUMN current_streak INTEGER DEFAULT 0;"
                "ALTER TABLE bump_counts ADD COLUMN best_streak INTEGER DEFAULT 0;"
                "ALTER TABLE bump_counts ADD COLUMN streak_updated TEXT;"
            )
            _bump_conn.commit()
    return _bump_conn


def _extract_bumper(message_or_content, text_or_mentions=None) -> int | None:
    """Return the bumper's user id from interaction metadata, mentions, or text regex."""
    if isinstance(message_or_content, str):
        content = message_or_content
        mentions = text_or_mentions or []
        for u in mentions:
            if not getattr(u, "bot", False):
                return u.id
        m = _MENTION_RE.search(content or "")
        if m:
            return int(m.group(1))
        return None

    message = message_or_content
    text = text_or_mentions if isinstance(text_or_mentions, str) else (message.content or "")
    meta_user = getattr(getattr(message, "interaction_metadata", None), "user", None) or \
                getattr(getattr(message, "interaction", None), "user", None)
    if meta_user and not getattr(meta_user, "bot", False):
        return meta_user.id
    for u in getattr(message, "mentions", []):
        if not getattr(u, "bot", False):
            return u.id
    m = _MENTION_RE.search(text or "")
    if m:
        return int(m.group(1))
    return None


# ── Interactive V2 Configuration Panel ─────────────────────────────

class ReminderModal(ui.Modal, title="edit reminder text"):
    def __init__(self, parent_view: "BumpConfigView"):
        super().__init__()
        self.parent_view = parent_view
        default_val = parent_view.cfg.get("remind_text") or ""
        self.remind_input = ui.TextInput(
            label="reminder text ({role} placeholder optional)",
            style=discord.TextStyle.paragraph,
            placeholder="-# time to bump! `/bump` is ready.",
            default=default_val,
            required=False,
            max_length=300,
        )
        self.add_item(self.remind_input)

    async def on_submit(self, interaction: discord.Interaction):
        val = self.remind_input.value.strip() or None
        self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
            self.parent_view.guild.id, {"remind_text": val}
        )
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class ThanksModal(ui.Modal, title="edit thank you text"):
    def __init__(self, parent_view: "BumpConfigView"):
        super().__init__()
        self.parent_view = parent_view
        default_val = parent_view.cfg.get("thanks_text") or ""
        self.thanks_input = ui.TextInput(
            label="thank you text ({user}, {count}, {streak})",
            style=discord.TextStyle.paragraph,
            placeholder="thank you {user} for bumping! (bump #{count})",
            default=default_val,
            required=False,
            max_length=300,
        )
        self.add_item(self.thanks_input)

    async def on_submit(self, interaction: discord.Interaction):
        val = self.thanks_input.value.strip() or None
        self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
            self.parent_view.guild.id, {"thanks_text": val}
        )
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class ChannelPickerView(ui.View):
    def __init__(self, parent_view: "BumpConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            placeholder="select bump channel",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
                self.parent_view.guild.id, {"channel_id": chosen.id}
            )
            await sel_interaction.response.send_message(f"-# channel set to <#{chosen.id}>", ephemeral=True)
            await self.parent_view.refresh_panel()

        select.callback = channel_cb
        self.add_item(select)

        clear_btn = ui.Button(label="clear channel", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
                self.parent_view.guild.id, {"channel_id": None}
            )
            await btn_interaction.response.send_message("-# channel cleared", ephemeral=True)
            await self.parent_view.refresh_panel()

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class RolePickerView(ui.View):
    def __init__(self, parent_view: "BumpConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.RoleSelect(
            placeholder="select role to ping",
        )

        async def role_cb(sel_interaction: discord.Interaction):
            chosen = select.values[0]
            self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
                self.parent_view.guild.id, {"role_id": chosen.id, "ping": True}
            )
            await sel_interaction.response.send_message(f"-# ping role set to <@&{chosen.id}>", ephemeral=True)
            await self.parent_view.refresh_panel()

        select.callback = role_cb
        self.add_item(select)

        ping_toggle_btn = ui.Button(
            label="toggle ping on/off",
            style=discord.ButtonStyle.secondary,
        )

        async def ping_toggle_cb(btn_interaction: discord.Interaction):
            new_ping = not self.parent_view.cfg.get("ping", False)
            self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
                self.parent_view.guild.id, {"ping": new_ping}
            )
            status = "enabled" if self.parent_view.cfg["ping"] else "disabled"
            await btn_interaction.response.send_message(f"-# role ping {status}", ephemeral=True)
            await self.parent_view.refresh_panel()

        ping_toggle_btn.callback = ping_toggle_cb
        self.add_item(ping_toggle_btn)

        clear_btn = ui.Button(label="clear role", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            self.parent_view.cfg = await self.parent_view.cog._update_guild_cfg(
                self.parent_view.guild.id, {"role_id": None, "ping": False}
            )
            await btn_interaction.response.send_message("-# ping role cleared", ephemeral=True)
            await self.parent_view.refresh_panel()

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class BumpConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "Bumps", guild: discord.Guild, cfg: dict[str, Any]):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.cfg = cfg
        self._preview_select: ui.Select | None = None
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

        # 1. Master toggle
        on = bool(self.cfg.get("enabled", False))
        master_btn = toggle_button(on, self._on_master_toggle, text="on" if on else "off")
        top_row = title_row("**bump reminder**", accessory=master_btn)

        # 2. Channel row
        cid = self.cfg.get("channel_id")
        channel = self.guild.get_channel(int(cid)) if cid else None
        ch_label = f"<#{cid}>" if cid else "none"

        now = time.time()
        next_bump = self.cfg.get("next_bump_at")
        me = getattr(self.guild, "me", None)

        if channel and me and self.cfg.get("auto_clean") and not channel.permissions_for(me).manage_messages:
            ch_sub = "missing manage messages"
        elif channel and me and self.cfg.get("auto_lock") and not channel.permissions_for(me).manage_channels:
            ch_sub = "missing manage channels"
        elif next_bump and next_bump > now:
            mins = max(1, int((next_bump - now) // 60))
            ch_sub = f"ready in {mins}m"
        else:
            ch_sub = "ready to bump" if cid else "no channel set"

        ch_btn = edit_button(self._on_edit_channel)
        ch_row = setting_row(f"**channel**: {ch_label}", ch_sub, accessory=ch_btn)

        # 3. Reminder row
        remind_val = "custom" if self.cfg.get("remind_text") else "default"
        rid = self.cfg.get("role_id")
        ping = self.cfg.get("ping", False)
        ping_sub = f"pings <@&{rid}>" if (ping and rid) else "pings off"
        remind_btn = edit_button(self._on_edit_reminder)
        remind_row = setting_row(f"**reminder**: {remind_val}", ping_sub, accessory=remind_btn)

        # 4. Thank you row
        thanks_val = "custom" if self.cfg.get("thanks_text") else "default (reaction)"
        thanks_btn = edit_button(self._on_edit_thanks)
        thanks_row = setting_row(f"**thank you**: {thanks_val}", None, accessory=thanks_btn)

        # 5. Ping role row
        role_label = f"<@&{rid}>" if rid else "none"
        role_btn = edit_button(self._on_edit_role)
        role_row = setting_row(f"**ping role**: {role_label}", None, accessory=role_btn)

        # 6. Auto-clean row
        ac_on = bool(self.cfg.get("auto_clean", False))
        ac_btn = toggle_button(ac_on, self._on_toggle_auto_clean, text=False)
        if channel and me and not channel.permissions_for(me).manage_messages:
            ac_sub = "missing manage messages"
        else:
            ac_sub = "deletes non-/bump msgs"
        ac_row = setting_row("**auto-clean**", ac_sub, accessory=ac_btn)

        # 7. Auto-lock row
        al_on = bool(self.cfg.get("auto_lock", False))
        al_btn = toggle_button(al_on, self._on_toggle_auto_lock, text=False)
        if channel and me and not channel.permissions_for(me).manage_channels:
            al_sub = "missing manage channels"
        else:
            al_sub = "locks until bump ready"
        al_row = setting_row("**auto-lock**", al_sub, accessory=al_btn)

        # 8. Preview dropdown
        self._preview_select = ui.Select(
            placeholder="preview a message",
            options=[
                discord.SelectOption(label="reminder", value="reminder", description="preview bump reminder message"),
                discord.SelectOption(label="thank you", value="thank you", description="preview bump thank-you message"),
            ],
        )
        self._preview_select.callback = self._on_select_preview
        preview_row = ui.ActionRow(self._preview_select)

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ch_row,
            remind_row,
            thanks_row,
            role_row,
            sep(),
            ac_row,
            al_row,
            sep(),
            preview_row,
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        new_val = not self.cfg.get("enabled", False)
        self.cfg = await self.cog._update_guild_cfg(self.guild.id, {"enabled": new_val})
        if not new_val:
            self.cog._cancel_reminder(self.guild.id)
        else:
            now = time.time()
            next_bump = self.cfg.get("next_bump_at")
            if next_bump and next_bump > now:
                self.cog._arm_reminder(self.guild.id, self.cfg.get("channel_id"), next_bump - now)
        self.rebuild()
        await refresh(interaction, self)

    async def _on_toggle_auto_clean(self, interaction: discord.Interaction) -> None:
        new_val = not self.cfg.get("auto_clean", False)
        self.cfg = await self.cog._update_guild_cfg(self.guild.id, {"auto_clean": new_val})
        self.rebuild()
        await refresh(interaction, self)

    async def _on_toggle_auto_lock(self, interaction: discord.Interaction) -> None:
        new_val = not self.cfg.get("auto_lock", False)
        self.cfg = await self.cog._update_guild_cfg(self.guild.id, {"auto_lock": new_val})
        self.rebuild()
        await refresh(interaction, self)

    async def _on_edit_channel(self, interaction: discord.Interaction) -> None:
        view = ChannelPickerView(self)
        await interaction.response.send_message("-# select a channel for bump reminders:", view=view, ephemeral=True)

    async def _on_edit_role(self, interaction: discord.Interaction) -> None:
        view = RolePickerView(self)
        await interaction.response.send_message("-# select a role to ping for bump reminders:", view=view, ephemeral=True)

    async def _on_edit_reminder(self, interaction: discord.Interaction) -> None:
        modal = ReminderModal(self)
        await interaction.response.send_modal(modal)

    async def _on_edit_thanks(self, interaction: discord.Interaction) -> None:
        modal = ThanksModal(self)
        await interaction.response.send_modal(modal)

    async def _on_select_preview(self, interaction: discord.Interaction) -> None:
        choice = self._preview_select.values[0] if (self._preview_select and self._preview_select.values) else None
        if choice == "reminder":
            rid = self.cfg.get("role_id")
            ping = self.cfg.get("ping", False)
            role_str = f"<@&{rid}>" if (rid and ping) else ""
            content = render_remind_text(self.cfg.get("remind_text"), role_str)
            await interaction.response.send_message(
                f"**[preview: reminder]**\n{content}",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        elif choice == "thank you":
            if self.cfg.get("thanks_text"):
                content = render_thanks_text(self.cfg["thanks_text"], f"<@{interaction.user.id}>", 42, 3)
                await interaction.response.send_message(
                    f"**[preview: thank you]**\n{content}",
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await interaction.response.send_message(
                    "-# default: reacts <:pinklotus:1263556545686405170> to the bump message",
                    ephemeral=True,
                )


# ── Cog Definition ─────────────────────────────────────────────────

class Bumps(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._lock = asyncio.Lock()
        self._cfg_cache: dict[str, Any] | None = None
        self._last_bump: dict[tuple[int, int], float] = {}
        self._reminders: dict[int, asyncio.Task] = {}
        self._recovery_task: asyncio.Task | None = None

    async def _get_all_cfg(self) -> dict[str, Any]:
        if self._cfg_cache is None:
            data = await asyncio.to_thread(load_json_strict, BUMPS_CONFIG_FILE)
            self._cfg_cache = data if isinstance(data, dict) else {}
        return self._cfg_cache

    async def _save_all_cfg(self, data: dict[str, Any]) -> None:
        self._cfg_cache = data
        await asyncio.to_thread(save_json_strict, BUMPS_CONFIG_FILE, data)

    async def _get_guild_cfg(self, guild_id: int | str) -> dict[str, Any]:
        if self._cfg_cache is None:
            async with self._lock:
                data = await self._get_all_cfg()
        else:
            data = self._cfg_cache
        return format_guild_config(data.get(str(guild_id)))

    async def _save_guild_cfg(self, guild_id: int | str, cfg: dict[str, Any]) -> None:
        async with self._lock:
            data = await self._get_all_cfg()
            if not isinstance(data, dict):
                data = {}
            data[str(guild_id)] = cfg
            await self._save_all_cfg(data)

    async def _update_guild_cfg(self, guild_id: int | str, updates: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            data = await self._get_all_cfg()
            if not isinstance(data, dict):
                data = {}
            gid = str(guild_id)
            cur = format_guild_config(data.get(gid))
            cur.update(updates)
            data[gid] = cur
            await self._save_all_cfg(data)
            return cur

    def _arm_reminder(self, guild_id: int, channel_id: int | None, delay: float) -> None:
        old = self._reminders.get(guild_id)
        if old and not old.done():
            old.cancel()
        self._reminders[guild_id] = asyncio.create_task(
            self._schedule_reminder(guild_id, channel_id, delay=max(0.0, delay))
        )

    def _cancel_reminder(self, guild_id: int) -> None:
        old = self._reminders.get(guild_id)
        if old and not old.done():
            old.cancel()
        self._reminders.pop(guild_id, None)

    async def _schedule_reminder(self, guild_id: int, channel_id: int | None = None, delay: float = 7200.0) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)

            cfg = await self._get_guild_cfg(guild_id)
            if not cfg.get("enabled"):
                return

            guild = self.bot.get_guild(guild_id)
            if not guild:
                return

            target_channel_id = cfg.get("channel_id") or channel_id
            if not target_channel_id:
                return

            channel = guild.get_channel(int(target_channel_id))
            if channel is None:
                try:
                    channel = await guild.fetch_channel(int(target_channel_id))
                except Exception:
                    channel = None
            if not channel:
                return

            # Unlock channel if auto_lock was active
            if cfg.get("auto_lock"):
                try:
                    me = getattr(guild, "me", None) or guild.get_member(self.bot.user.id)
                    if me and channel.permissions_for(me).manage_channels:
                        ow = channel.overwrites_for(guild.default_role)
                        ow.send_messages = cfg.get("prev_send_messages", None)
                        await channel.set_permissions(guild.default_role, overwrite=ow)
                except (discord.Forbidden, discord.HTTPException) as e:
                    log.debug("auto-lock unlock failed for %s: %s", guild_id, e)

            # Clear next_bump_at and prev_send_messages
            await self._update_guild_cfg(guild_id, {"next_bump_at": None, "prev_send_messages": None})

            # Send reminder message
            role_id = cfg.get("role_id")
            ping = bool(cfg.get("ping", False))
            role = guild.get_role(int(role_id)) if role_id else None
            role_mention = f"<@&{role_id}>" if (role and ping) else ""

            text = render_remind_text(cfg.get("remind_text"), role_mention)
            allowed = discord.AllowedMentions(roles=[role]) if (role and ping) else discord.AllowedMentions.none()
            await channel.send(text, allowed_mentions=allowed)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.debug("bump reminder failed for %s: %s", guild_id, e)

    async def _recover_reminders(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except Exception:
            pass

        try:
            data = await self._get_all_cfg()
        except Exception as e:
            log.debug("failed loading bumps_config.json on recovery: %s", e)
            return

        if not isinstance(data, dict):
            return

        now = time.time()
        for gid_str, raw_cfg in list(data.items()):
            if not isinstance(raw_cfg, dict) or not raw_cfg.get("enabled"):
                continue
            next_bump = raw_cfg.get("next_bump_at")
            if next_bump is None:
                continue
            try:
                gid = int(gid_str)
            except ValueError:
                continue
            delay = compute_recovery_delay(next_bump, now)
            if delay is not None:
                self._arm_reminder(gid, raw_cfg.get("channel_id"), delay=delay)

    async def cog_load(self) -> None:
        await asyncio.to_thread(_get_conn)
        self._recovery_task = asyncio.create_task(self._recover_reminders())

    async def cog_unload(self) -> None:
        if self._recovery_task and not self._recovery_task.done():
            self._recovery_task.cancel()
        for task in self._reminders.values():
            if not task.done():
                task.cancel()
        self._reminders.clear()
        global _bump_conn
        if _bump_conn is not None:
            try:
                _bump_conn.close()
            except Exception:
                pass
            _bump_conn = None

    async def _handle_auto_clean(self, message: discord.Message) -> None:
        """Silently deletes non-bump messages in the designated bump channel when auto_clean is enabled."""
        if message.guild is None:
            return
        cfg = await self._get_guild_cfg(message.guild.id)
        if not cfg.get("auto_clean"):
            return
        channel_id = cfg.get("channel_id")
        if not channel_id or message.channel.id != int(channel_id):
            return

        # Exempt bot itself
        if self.bot.user and message.author.id == self.bot.user.id:
            return

        # Exempt Disboard bot
        if message.author.id == DISBOARD_ID:
            return

        # Exempt staff with manage_messages or administrator
        try:
            perms = message.channel.permissions_for(message.author)
            if perms.manage_messages or perms.administrator:
                return
        except Exception:
            pass

        # Exempt .bumpreminder and .bumps commands
        content = (message.content or "").strip().lower()
        if content.startswith((".bumpreminder", ".bumps")):
            return

        # Exempt slash command interactions
        if getattr(message, "interaction", None) or getattr(message, "interaction_metadata", None):
            return

        # Silently skip if bot lacks manage_messages permission
        try:
            me = getattr(message.guild, "me", None) or message.guild.get_member(self.bot.user.id)
            if not me or not message.channel.permissions_for(me).manage_messages:
                return
            await message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None:
            return

        embed_texts = []
        for e in message.embeds:
            if e.description:
                embed_texts.append(e.description)
            if e.title:
                embed_texts.append(e.title)
        full_text = f"{message.content or ''} {' '.join(embed_texts)}".lower()

        # Disboard ONLY trigger
        if message.author.id == DISBOARD_ID and DISBOARD_SIGNAL in full_text:
            bumper_id = _extract_bumper(message, full_text)
        else:
            await self._handle_auto_clean(message)
            return

        if bumper_id is None:
            return

        key = (message.guild.id, message.channel.id)
        now = time.time()
        if now - self._last_bump.get(key, 0.0) < BUMP_WINDOW_SECONDS:
            return
        self._last_bump[key] = now
        for k in [k for k, ts in self._last_bump.items() if now - ts >= BUMP_WINDOW_SECONDS]:
            del self._last_bump[k]

        async with self._lock:
            gid, uid = str(message.guild.id), str(bumper_id)
            now_iso = datetime.now(timezone.utc).isoformat()

            def _record_bump() -> tuple[int, int]:
                conn = _get_conn()
                prev = conn.execute(
                    "SELECT user_id, current_streak FROM bump_counts "
                    "WHERE guild_id = ? ORDER BY streak_updated DESC LIMIT 1",
                    (gid,),
                ).fetchone()
                streak = (prev[1] + 1) if (prev and prev[0] == uid) else 1
                row = conn.execute(
                    "SELECT count, best_streak FROM bump_counts "
                    "WHERE guild_id = ? AND user_id = ?",
                    (gid, uid),
                ).fetchone()
                if row:
                    new_count = row[0] + 1
                    conn.execute(
                        "UPDATE bump_counts SET count = ?, last_bump = ?, "
                        "current_streak = ?, best_streak = ?, streak_updated = ? "
                        "WHERE guild_id = ? AND user_id = ?",
                        (new_count, now_iso, streak, max(row[1], streak), now_iso, gid, uid),
                    )
                else:
                    new_count = 1
                    conn.execute(
                        "INSERT INTO bump_counts (guild_id, user_id, count, last_bump, "
                        "current_streak, best_streak, streak_updated) "
                        "VALUES (?, ?, 1, ?, 1, 1, ?)",
                        (gid, uid, now_iso, now_iso),
                    )
                conn.commit()
                return new_count, streak

            new_count, streak = await asyncio.to_thread(_record_bump)

        # Silent confirmation reaction
        try:
            await message.add_reaction("<:pinklotus:1263556545686405170>")
        except (discord.HTTPException, discord.Forbidden):
            pass

        cfg = await self._get_guild_cfg(message.guild.id)
        cfg_updates: dict[str, Any] = {}

        # Thank-you message
        if cfg.get("thanks_text"):
            try:
                thanks_msg = render_thanks_text(cfg["thanks_text"], f"<@{bumper_id}>", new_count, streak)
                bumper_obj = message.guild.get_member(bumper_id) or discord.Object(id=bumper_id)
                await message.channel.send(
                    thanks_msg,
                    allowed_mentions=discord.AllowedMentions(users=[bumper_obj]),
                )
            except Exception as e:
                log.debug("failed sending bump thank-you for %s: %s", message.guild.id, e)

        # Auto-lock channel
        if cfg.get("auto_lock") and cfg.get("channel_id") and message.channel.id == int(cfg["channel_id"]):
            try:
                me = getattr(message.guild, "me", None) or message.guild.get_member(self.bot.user.id)
                if me and message.channel.permissions_for(me).manage_channels:
                    ow = message.channel.overwrites_for(message.guild.default_role)
                    prev_send = ow.send_messages
                    ow.send_messages = False
                    await message.channel.set_permissions(message.guild.default_role, overwrite=ow)
                    cfg_updates["prev_send_messages"] = prev_send
            except (discord.Forbidden, discord.HTTPException) as e:
                log.debug("auto-lock lock failed for %s: %s", message.guild.id, e)

        # Arm reminder if enabled
        if cfg.get("enabled"):
            next_bump_at = now + BUMP_WINDOW_SECONDS
            cfg_updates["next_bump_at"] = next_bump_at
            self._arm_reminder(message.guild.id, message.channel.id, delay=BUMP_WINDOW_SECONDS)

        if cfg_updates:
            await self._update_guild_cfg(message.guild.id, cfg_updates)

    async def _top(self, gid: str, limit: int):
        async with self._lock:
            rows = await asyncio.to_thread(
                lambda: _get_conn().execute(
                    "SELECT user_id, count FROM bump_counts "
                    "WHERE guild_id = ? ORDER BY count DESC, last_bump ASC LIMIT ?",
                    (gid, limit),
                ).fetchall()
            )
        return [(int(uid), count) for uid, count in rows]

    async def _user_stats(self, gid: str, uid: int):
        async with self._lock:
            def _query():
                conn = _get_conn()
                row = conn.execute(
                    "SELECT count, current_streak, best_streak "
                    "FROM bump_counts WHERE guild_id = ? AND user_id = ?",
                    (gid, str(uid)),
                ).fetchone()
                if not row:
                    return None, None
                rank = conn.execute(
                    "SELECT COUNT(*) FROM bump_counts WHERE guild_id = ? AND count > ?",
                    (gid, row[0]),
                ).fetchone()[0] + 1
                return row, rank
            return await asyncio.to_thread(_query)

    # ── Command Group: .bumpreminder ───────────────────────────────

    @commands.group(name="bumpreminder", invoke_without_command=True)
    @commands.has_permissions(manage_guild=True)
    @commands.cooldown(1, 3, commands.BucketType.guild)
    @help_meta(
        usage="`.bumpreminder`",
        desc="manage disboard bump reminder settings and configuration panel",
        section="Utility",
        perm_tier="admin",
        examples=[".bumpreminder", ".bumpreminder config", ".bumpreminder on"],
        params=[],
        note="requires manage server permission.",
    )
    async def bumpreminder(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        return await ctx.send("-# use .bumpreminder config, on, or off")

    @bumpreminder.command(name="on")
    @commands.has_permissions(manage_guild=True)
    @commands.cooldown(1, 3, commands.BucketType.guild)
    @help_meta(
        usage="`.bumpreminder on`",
        desc="enables disboard bump reminders for this server",
        section="Utility",
        perm_tier="admin",
        examples=[".bumpreminder on"],
        params=[],
        note="requires manage server permission.",
    )
    async def bumpreminder_on(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        cfg = await self._update_guild_cfg(ctx.guild.id, {"enabled": True})
        next_bump = cfg.get("next_bump_at")
        if next_bump and next_bump > time.time():
            self._arm_reminder(ctx.guild.id, cfg.get("channel_id"), next_bump - time.time())
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except (discord.HTTPException, discord.Forbidden):
            pass

    @bumpreminder.command(name="off")
    @commands.has_permissions(manage_guild=True)
    @commands.cooldown(1, 3, commands.BucketType.guild)
    @help_meta(
        usage="`.bumpreminder off`",
        desc="disables disboard bump reminders and cancels active reminders",
        section="Utility",
        perm_tier="admin",
        examples=[".bumpreminder off"],
        params=[],
        note="requires manage server permission.",
    )
    async def bumpreminder_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        self._cancel_reminder(ctx.guild.id)
        cfg = await self._update_guild_cfg(ctx.guild.id, {"enabled": False})
        if cfg.get("auto_lock") and cfg.get("channel_id"):
            try:
                ch = ctx.guild.get_channel(int(cfg["channel_id"]))
                if ch and ch.permissions_for(ctx.guild.me).manage_channels:
                    ow = ch.overwrites_for(ctx.guild.default_role)
                    ow.send_messages = cfg.get("prev_send_messages", None)
                    await ch.set_permissions(ctx.guild.default_role, overwrite=ow)
            except Exception:
                pass
        try:
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
        except (discord.HTTPException, discord.Forbidden):
            pass

    @bumpreminder.command(name="config")
    @commands.has_permissions(manage_guild=True)
    @commands.cooldown(1, 3, commands.BucketType.guild)
    @help_meta(
        usage="`.bumpreminder config`",
        desc="opens the interactive bump reminder components v2 configuration panel",
        section="Utility",
        perm_tier="admin",
        examples=[".bumpreminder config"],
        params=[],
        note="requires manage server permission.",
    )
    async def bumpreminder_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        cfg = await self._get_guild_cfg(ctx.guild.id)
        view = BumpConfigView(ctx.author.id, self, ctx.guild, cfg)
        await send_panel(ctx, view)

    # ── Command: .bumps (Leaderboard) ──────────────────────────────

    @commands.command(name="bumps", aliases=["bump"])
    @help_meta(
        usage="`.bumps [@user]`",
        desc="Shows the server Disboard bump leaderboard or a specific member's bump count and streak.",
        section="Utility",
        perm_tier="public",
        examples=[".bumps", ".bumps @someone"],
        params=[
            {
                "name": "user",
                "type": "user",
                "required": False,
                "desc": "Member to inspect bump count and streak for. Omit to view server leaderboard.",
            },
        ],
        note="Tracks Disboard `/bump` commands with a 2-hour anti-double-count window.",
    )
    async def bumps(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        gid = str(ctx.guild.id)

        if user:
            row, rank = await self._user_stats(gid, user.id)
            if not row:
                return await ctx.send(
                    f"-# {user.display_name} hasn't bumped yet. get to it."
                )
            count, cur_streak, best_streak = row
            embed = discord.Embed(
                title="bumps",
                description=(
                    f"**{user.display_name}** — {count} bump"
                    f"{'s' if count != 1 else ''} (rank #{rank})\n"
                    f"streak: {cur_streak} · best: {best_streak}"
                ),
                color=get_embed_color(ctx.guild.id),
            )
            return await ctx.send(embed=embed)

        rows = await self._top(gid, 200)
        if not rows:
            return await ctx.send(
                "-# no bumps tracked yet. run /bump on disboard and i'll count it."
            )

        author_row, _ = await self._user_stats(gid, ctx.author.id)
        author_streak = author_row[1] if author_row else 0

        from cogs.serverstats import LBPageView

        class BumpsView(LBPageView):
            def _user_rank_text(self):
                rank = next(
                    (i + 1 for i, (uid, _) in enumerate(self.rows) if uid == self.ctx.author.id),
                    None,
                )
                if rank is None:
                    return "unranked"
                count = self.rows[rank - 1][1]
                return f"#{rank} \u00b7 {count} bumps \u00b7 streak {author_streak}"

        view = BumpsView(
            self.bot,
            ctx,
            rows,
            title="Bump Leaderboard",
            subtitle=f"most disboard bumps in /{ctx.guild.name}",
            unit=" bumps",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Bumps(bot))
