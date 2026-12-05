from __future__ import annotations

import asyncio
import logging
import re

import aiohttp
import discord
from discord.ext import commands

from discord import ui
from v2ui import (
    OwnedLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
)
from utils import (
    DATA_DIR,
    help_meta,
    is_creator,
    is_owner_or_creator,
    load_json,
    safe_fetch_bytes,
    save_json,
)

log = logging.getLogger(__name__)

PRESENCE_FILE = f"{DATA_DIR}/presence.json"

# ── cogs/profile.py ─────────────────────────────────────────────
COG_META = {
    "category": "profile",
    "label": "Profile",
    "desc": "Bot profile customization (creator only).",
    "owner": True,
}


# ── presence persistence ────────────────────────────────────────

_STATUS_MAP = {
    "online":    discord.Status.online,
    "idle":      discord.Status.idle,
    "away":      discord.Status.idle,
    "dnd":       discord.Status.dnd,
    "busy":      discord.Status.dnd,
    "invisible": discord.Status.invisible,
    "offline":   discord.Status.invisible,
}

_ACT_MAP = {
    "playing":    discord.ActivityType.playing,
    "listening":  discord.ActivityType.listening,
    "watching":   discord.ActivityType.watching,
    "competing":  discord.ActivityType.competing,
}

# default values match the original on_ready behavior
_DEFAULT = {
    "status": "dnd",
    "activity": {"type": "listening", "name": ".help"},
}

_EMOJI_RE = re.compile(r"<(a?):(\w+):(\d+)>")
_UNSET = object()  # sentinel for "don't touch"


def _build_activity(act: dict | None) -> discord.BaseActivity | None:
    if not act:
        return None
    t = (act.get("type") or "").lower()
    name = act.get("name") or ""
    if t == "custom":
        emoji = act.get("emoji")
        partial = None
        if emoji:
            m = _EMOJI_RE.fullmatch(emoji)
            if m:
                partial = discord.PartialEmoji(
                    animated=bool(m.group(1)), name=m.group(2), id=int(m.group(3))
                )
            else:
                partial = discord.PartialEmoji(name=emoji)
        return discord.CustomActivity(name=name or None, emoji=partial)
    if t in _ACT_MAP and name:
        return discord.Activity(type=_ACT_MAP[t], name=name)
    return None


async def load_saved_presence() -> tuple[discord.Status, discord.BaseActivity | None]:
    """Used by on_ready to restore persisted presence."""
    raw = load_json(PRESENCE_FILE) or _DEFAULT
    status = _STATUS_MAP.get(str(raw.get("status", "dnd")).lower(), discord.Status.dnd)
    activity = _build_activity(raw.get("activity"))
    # mirror into the in-memory state so subsequent commands can merge
    # against the actual current presence instead of trusting bot.activity
    # (which isn't reliably populated after change_presence calls).
    global _current_status, _current_activity
    async with _presence_lock:
        _current_status = status
        _current_activity = activity
    return status, activity


# ── in-memory current presence (source of truth for merging changes) ──
_current_status: discord.Status = discord.Status.dnd
_current_activity: discord.BaseActivity | None = None
_presence_lock: asyncio.Lock = asyncio.Lock()


async def _apply_presence(
    bot: commands.Bot,
    *,
    status: discord.Status | None = None,
    activity: discord.BaseActivity | None | _UNSET = _UNSET,
) -> None:
    """Apply a presence change preserving the half not being touched.
    `activity=_UNSET` (default) means leave activity alone; `activity=None`
    explicitly clears it."""
    global _current_status, _current_activity
    async with _presence_lock:
        if status is not None:
            _current_status = status
        if activity is not _UNSET:
            _current_activity = activity
        try:
            await bot.change_presence(status=_current_status, activity=_current_activity)
        except Exception as e:
            log.warning(f"failed to apply presence: {e}")


# ── status rotation engine (.rpc) ───────────────────────────────
RPC_FILE = f"{DATA_DIR}/rpc.json"
RPC_MIN_INTERVAL = 5     # discord allows 5 updates per 20s; this is the floor
RPC_DEFAULT_INTERVAL = 5
RPC_MAX_ENTRIES = 5      # one full cycle stays inside the rate-limit window


def _load_rpc() -> dict:
    raw = load_json(RPC_FILE) or {}
    return {
        "entries": list(raw.get("entries", [])),
        "interval": int(raw.get("interval", RPC_DEFAULT_INTERVAL)),
    }


def _save_rpc(state: dict) -> None:
    save_json(RPC_FILE, {
        "entries": list(state.get("entries", [])),
        "interval": int(state.get("interval", RPC_DEFAULT_INTERVAL)),
    })


class _RPCManager:
    """Auto-managed status rotation:
       0 entries → no activity
       1 entry  → that single status, no loop running
       2+       → cycles every `interval` seconds
       The user never starts/stops manually — entry count drives state."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.bot: commands.Bot | None = None
        self.idx: int = 0

    def attach(self, bot: commands.Bot) -> None:
        self.bot = bot
        if self.list_entries():
            self._kick()

    # ── state queries ────────────────────────────────────────
    def list_entries(self) -> list[dict]:
        return _load_rpc()["entries"]

    def get_interval(self) -> int:
        return _load_rpc()["interval"]

    # ── mutations ────────────────────────────────────────────
    def add_entry(self, entry: dict) -> int | None:
        state = _load_rpc()
        if len(state["entries"]) >= RPC_MAX_ENTRIES:
            return None  # at the cap
        state["entries"].append(entry)
        _save_rpc(state)
        self._kick()
        return len(state["entries"])

    def remove_entry(self, index: int) -> dict | None:
        """1-based remove. Returns the popped entry or None if invalid."""
        state = _load_rpc()
        if not (0 < index <= len(state["entries"])):
            return None
        removed = state["entries"].pop(index - 1)
        _save_rpc(state)
        if not state["entries"]:
            self._stop_and_clear()
        else:
            self._kick()
        return removed

    def clear_entries(self) -> int:
        state = _load_rpc()
        n = len(state["entries"])
        state["entries"] = []
        _save_rpc(state)
        self._stop_and_clear()
        return n

    def set_interval(self, seconds: int) -> int:
        state = _load_rpc()
        state["interval"] = max(RPC_MIN_INTERVAL, int(seconds))
        _save_rpc(state)
        # Restart loop so new interval takes effect immediately (avoids one-cycle delay)
        if self.task and not self.task.done():
            self._kick()
        return state["interval"]

    # ── lifecycle ────────────────────────────────────────────
    def _kick(self) -> None:
        """Cancel any running loop and start fresh based on current entries."""
        if not self.bot:
            return
        # Preserve idx across mutations instead of resetting to 0 — avoids restart from 1
        entries = self.list_entries()
        if entries:
            self.idx = self.idx % len(entries)
        else:
            self.idx = 0
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None
        if entries:
            self.task = asyncio.create_task(self._loop())

    def _stop_and_clear(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None
        if self.bot:
            # clear the bot's activity AND the persisted "manual" activity
            # so the bot doesn't snap back to a stale value on next restart.
            # keep a reference so the task isn't garbage-collected mid-flight
            self._clear_task = asyncio.create_task(_apply_presence(self.bot, activity=None))
            _save_presence(activity=None)

    async def _loop(self) -> None:
        try:
            assert self.bot is not None
            await self.bot.wait_until_ready()
            while True:
                state = _load_rpc()
                entries = state["entries"]
                if not entries:
                    return
                idx = self.idx % len(entries)
                entry = entries[idx]
                try:
                    act = _build_activity(entry)
                    await _apply_presence(self.bot, activity=act)
                except Exception as e:
                    log.warning(f"rpc: failed to apply entry {idx}: {e}")
                if len(entries) == 1:
                    # single entry: set once, no further ticks needed
                    return
                self.idx = idx + 1
                await asyncio.sleep(max(RPC_MIN_INTERVAL, state["interval"]))
        except asyncio.CancelledError:
            pass
        except RuntimeError as e:
            if "not been properly initialised" in str(e):
                log.debug(f"rpc loop wait_until_ready skipped (offline): {e}")
            else:
                log.warning(f"rpc loop crashed: {e}")
        except Exception as e:
            log.warning(f"rpc loop crashed: {e}")
        finally:
            # only clear if this is still the current task — _kick() may have
            # replaced us while we were shutting down
            if self.task is asyncio.current_task():
                self.task = None


rpc = _RPCManager()


# ── RPC V2 Views ───────────────────────────────────────────────────
class RPCAddModal(ui.Modal, title="add status entry"):
    status_input = ui.TextInput(label="status text (optional emoji prefix)", placeholder="✦ listening to lofi", max_length=128)

    def __init__(self, view: "RPCConfigView"):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction: discord.Interaction):
        raw = self.status_input.value.strip()
        if not raw:
            return await interaction.response.send_message("-# status text cannot be empty", ephemeral=True)
        emoji_payload = None
        display = raw
        m = re.match(r"^(<a?:\w+:\d+>)\s*(.*)$", display)
        if m:
            emoji_payload = m.group(1)
            display = m.group(2).strip()
        n = rpc.add_entry({"type": "custom", "name": display, "emoji": emoji_payload})
        if n is None:
            return await interaction.response.send_message(f"-# at the cap of {RPC_MAX_ENTRIES} entries", ephemeral=True)
        self.view.rebuild()
        await refresh(interaction, self.view)


class RPCIntervalModal(ui.Modal, title="set rotation interval"):
    interval_input = ui.TextInput(label="interval in seconds (minimum 5)", placeholder="5", max_length=5)

    def __init__(self, view: "RPCConfigView"):
        super().__init__()
        self.view = view
        self.interval_input.default = str(rpc.get_interval())

    async def on_submit(self, interaction: discord.Interaction):
        try:
            sec = int(self.interval_input.value.strip())
        except ValueError:
            return await interaction.response.send_message("-# interval must be an integer", ephemeral=True)
        if sec < 5:
            return await interaction.response.send_message("-# minimum interval is 5 seconds", ephemeral=True)
        rpc.set_interval(sec)
        self.view.rebuild()
        await refresh(interaction, self.view)


class RPCConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=180)
        self.guild_id = guild_id
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        entries = rpc.list_entries()
        interval = rpc.get_interval()
        count = len(entries)

        if count == 0:
            state_text = "inactive · 0/5 entries"
        elif count == 1:
            state_text = f"static · 1/{RPC_MAX_ENTRIES} entries"
        else:
            state_text = f"cycling every {interval}s · {count}/{RPC_MAX_ENTRIES} entries"

        top_row = title_row(f"**status rotation** ({count}/{RPC_MAX_ENTRIES})")
        children: list[ui.Item] = [top_row, sep()]

        if entries:
            lines = []
            options = []
            for i, e in enumerate(entries, start=1):
                n = e.get("name", "")
                em = e.get("emoji")
                label = f"{em} {n}" if em else n
                lines.append(f"`{i}.` {label}")
                options.append(discord.SelectOption(label=f"{i}. {label}"[:100], value=str(i), description="remove this entry"))
            children.append(ui.TextDisplay("\n".join(lines)))
            children.append(ui.TextDisplay(f"-# {state_text}"))
            children.append(sep())

            rm_select = ui.Select(placeholder="remove entry by index...", options=options)
            async def _on_rm(interaction: discord.Interaction):
                chosen_idx = int(rm_select.values[0])
                rpc.remove_entry(chosen_idx)
                self.rebuild()
                await refresh(interaction, self)
            rm_select.callback = _on_rm
            children.append(ui.ActionRow(rm_select))
        else:
            children.append(ui.TextDisplay("-# no status entries configured"))
            children.append(sep())

        add_btn = action_button("add entry", self._on_add, disabled=(count >= RPC_MAX_ENTRIES))
        interval_btn = action_button("interval", self._on_interval)
        clear_btn = action_button("clear all", self._on_clear, disabled=(count == 0))
        children.append(ui.ActionRow(add_btn, interval_btn, clear_btn))

        self.add_item(panel(self.guild_id, *children))

    async def _on_add(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RPCAddModal(self))

    async def _on_interval(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RPCIntervalModal(self))

    async def _on_clear(self, interaction: discord.Interaction):
        rpc.clear_entries()
        self.rebuild()
        await refresh(interaction, self)



def _save_presence(status: str | None = None, activity: dict | None | _UNSET = _UNSET) -> dict:
    """Merge-save the presence file. Pass `activity=None` to clear it."""
    # Note: This sync version is kept for backward compat but is racy.
    # New code should use `_save_presence_async` which holds _presence_lock.
    cur = load_json(PRESENCE_FILE) or dict(_DEFAULT)
    if status is not None:
        cur["status"] = status
    if activity is not _UNSET:
        cur["activity"] = activity
    save_json(PRESENCE_FILE, cur)
    return cur


async def _save_presence_async(status: str | None = None, activity: dict | None | _UNSET = _UNSET) -> dict:
    """Async, lock-protected version to avoid read-modify-write races."""
    async with _presence_lock:
        cur = load_json(PRESENCE_FILE) or dict(_DEFAULT)
        if status is not None:
            cur["status"] = status
        if activity is not _UNSET:
            cur["activity"] = activity
        save_json(PRESENCE_FILE, cur)
        return cur


# ── helpers for image inputs ────────────────────────────────────

_IMAGE_MAX_BYTES = 8 * 1024 * 1024

# Shared session for profile image fetches (reuses TCP, respects limits & SSRF guard)
_profile_http_session: aiohttp.ClientSession | None = None

async def _get_profile_http_session() -> aiohttp.ClientSession:
    global _profile_http_session
    if _profile_http_session is None or _profile_http_session.closed:
        timeout = aiohttp.ClientTimeout(total=15, connect=10, sock_read=10)
        connector = aiohttp.TCPConnector(limit=20, limit_per_host=5, ttl_dns_cache=300)
        _profile_http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)
    return _profile_http_session

async def _close_profile_http_session():
    global _profile_http_session
    if _profile_http_session is not None and not _profile_http_session.closed:
        await _profile_http_session.close()
        _profile_http_session = None

async def _download_image(url: str, max_bytes: int = _IMAGE_MAX_BYTES) -> bytes:
    """Download an image safely with SSRF protection, redirect validation, and strict size limit."""
    return await safe_fetch_bytes(url, max_bytes=max_bytes, timeout=15)

async def _resolve_image_bytes(ctx: commands.Context, source: str | None) -> bytes | None:
    """Get image bytes from an attachment, a URL string, or None if neither."""
    if ctx.message.attachments:
        att = ctx.message.attachments[0]
        if isinstance(getattr(att, "size", None), int) and att.size > _IMAGE_MAX_BYTES:
            raise RuntimeError(f"file too large ({att.size} bytes, max {_IMAGE_MAX_BYTES})")
        data = await att.read()
        if len(data) > _IMAGE_MAX_BYTES:
            raise RuntimeError(f"file too large ({len(data)} bytes, max {_IMAGE_MAX_BYTES})")
        return data
    if not source or not (source.startswith("https://") or source.startswith("http://")):
        return None
    if len(source) > 2000:
        return None
    return await _download_image(source, max_bytes=_IMAGE_MAX_BYTES)


def _creator_only():
    async def predicate(ctx: commands.Context):
        if is_creator(ctx.author.id):
            return True
        await ctx.send("-# creator only")
        return False
    return commands.check(predicate)


# ── the cog ─────────────────────────────────────────────────────

class ProfileCog(commands.Cog, name="Profile"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        await _get_profile_http_session()
        # Re-sync the in-memory presence state from disk on every cog load
        # (initial load and any .reload profile). on_ready also does this
        # the first time the bot logs in.
        await load_saved_presence()
        # Attach RPC manager so it can auto-resume rotation from disk if
        # entries were saved last run.
        rpc.attach(self.bot)

    async def cog_unload(self):
        # Don't leave the RPC task running against a stale bot reference
        # if the cog is unloaded/reloaded — _kick() picks it back up.
        if rpc.task and not rpc.task.done():
            rpc.task.cancel()
        rpc.task = None
        rpc.bot = None
        clear_task = getattr(rpc, "_clear_task", None)
        if clear_task and not clear_task.done():
            clear_task.cancel()
        await _close_profile_http_session()

    @commands.command(name="presence", aliases=["setstatus"])
    @help_meta(
        usage="`.presence <online|idle|dnd|invisible>`",
        desc="Sets the bot's online status.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".presence online", ".presence dnd", ".presence idle"],
        params=[
            {"name": "status", "type": "str", "required": True, "desc": "One of: online, idle, dnd, invisible."},
        ],
        note="Owner only. Your current presence preference is saved and restored on restart.",
    )
    @_creator_only()
    async def presence(self, ctx, value: str = None):
        if not value or value.lower() not in _STATUS_MAP:
            return await ctx.send(
                "-# usage: `.presence <online|idle|dnd|invisible>`"
            )
        key = value.lower()
        await _apply_presence(self.bot, status=_STATUS_MAP[key])
        await _save_presence_async(status=key)
        await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")

    @commands.command(name="activity", aliases=["setactivity"])
    @help_meta(
        usage="`.activity <playing|listening|watching|competing> <text>`  ·  `.activity none`",
        desc="Sets or clears the bot's activity status.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".activity playing with fire", ".activity listening to music", ".activity none"],
        params=[
            {"name": "type", "type": "str", "required": True, "desc": "Activity type: playing, listening, watching, competing, or none (to clear)."},
            {"name": "text", "type": "str", "required": False, "desc": "The activity text to display."},
        ],
        note="Owner only. Use `.activity none` to clear the current activity.",
    )
    @_creator_only()
    async def activity(self, ctx, kind: str = None, *, text: str = ""):
        if not kind:
            return await ctx.send(
                "-# usage: `.activity <playing|listening|watching|competing> <text>` "
                "or `.activity none` to clear"
            )
        if kind.lower() in ("none", "clear", "off"):
            await _apply_presence(self.bot, activity=None)
            await _save_presence_async(activity=None)
            await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
            return
        if kind.lower() not in _ACT_MAP:
            return await ctx.send(
                "-# type must be one of: playing, listening, watching, competing"
            )
        if not text:
            return await ctx.send("-# you need to give me text to display")
        if len(text) > 128:
            return await ctx.send("-# activity text too long (max 128 chars)")
        act = discord.Activity(type=_ACT_MAP[kind.lower()], name=text)
        await _apply_presence(self.bot, activity=act)
        await _save_presence_async(activity={"type": kind.lower(), "name": text})
        await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")

    @commands.command(name="botpfp", aliases=["botavatar", "setpfp_global"])
    @help_meta(
        usage="`.botpfp [url|attachment|reset]`",
        desc="Changes the bot's global avatar.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".botpfp https://i.imgur.com/abc.png", ".botpfp reset"],
        params=[
            {"name": "source", "type": "str", "required": False, "desc": "Image URL, attachment, or `reset` to clear."},
        ],
        note="Owner only. Discord rate-limits avatar changes to ~2 per 10 minutes.",
    )
    @_creator_only()
    @commands.cooldown(2, 600, commands.BucketType.default)
    async def botpfp_cmd(self, ctx, *, source: str = None):
        # discord rate-limits avatar changes to roughly 2 per 10 minutes;
        # the cooldown above mirrors that so we surface a friendly message
        # instead of letting discord 429 us mid-call.
        if source and source.lower() == "reset":
            try:
                await self.bot.user.edit(avatar=None)
                return await ctx.send("-# avatar cleared")
            except discord.HTTPException as e:
                return await ctx.send(f"-# failed: {e}")
        try:
            data = await _resolve_image_bytes(ctx, source)
        except Exception as e:
            return await ctx.send(f"-# couldn't download: {e}")
        if not data:
            return await ctx.send("-# attach an image or pass a URL")
        try:
            await self.bot.user.edit(avatar=data)
            await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
        except discord.HTTPException as e:
            await ctx.send(f"-# discord rejected it: {e}")

    @commands.command(name="botbanner", aliases=["setbanner_global"])
    @help_meta(
        usage="`.botbanner [url|attachment|reset]`",
        desc="Changes the bot's global banner.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".botbanner https://i.imgur.com/abc.png", ".botbanner reset"],
        params=[
            {"name": "source", "type": "str", "required": False, "desc": "Image URL, attachment, or `reset` to clear."},
        ],
        note="Owner only. Same rate-limit as avatar: ~2 per 10 minutes.",
    )
    @_creator_only()
    @commands.cooldown(2, 600, commands.BucketType.default)
    async def botbanner_cmd(self, ctx, *, source: str = None):
        # same rate-limit as avatar: 2 per 10 min.
        if source and source.lower() == "reset":
            try:
                await self.bot.user.edit(banner=None)
                return await ctx.send("-# banner cleared")
            except discord.HTTPException as e:
                return await ctx.send(f"-# failed: {e}")
        try:
            data = await _resolve_image_bytes(ctx, source)
        except Exception as e:
            return await ctx.send(f"-# couldn't download: {e}")
        if not data:
            return await ctx.send("-# attach an image or pass a URL")
        try:
            await self.bot.user.edit(banner=data)
            await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
        except discord.HTTPException as e:
            await ctx.send(f"-# discord rejected it: {e}")

    @commands.command(name="setavatar", aliases=["setpfp"])
    @help_meta(
        usage="`.setavatar [url|attachment|reset]`",
        desc="Changes the bot's server-specific avatar.",
        section="Bot Profile",
        owner=True,
        perm_tier="guild_owner",
        examples=[".setavatar https://i.imgur.com/abc.png", ".setavatar reset"],
        params=[
            {"name": "source", "type": "str", "required": False, "desc": "Image URL, attachment, or `reset` to clear."},
        ],
        note="Server Owner / Bot Creator only. Discord rate-limits apply.",
    )
    @commands.guild_only()
    @commands.check(is_owner_or_creator)
    @commands.cooldown(2, 600, commands.BucketType.guild)
    async def setavatar(self, ctx, *, source: str = None):
        if source and source.lower() == "reset":
            try:
                route = discord.http.Route('PATCH', '/guilds/{guild_id}/members/@me', guild_id=ctx.guild.id)
                await self.bot.http.request(route, json={'avatar': None})
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                return
            except discord.HTTPException as e:
                return await ctx.send(f"-# failed: {e}")
        try:
            data = await _resolve_image_bytes(ctx, source)
        except Exception as e:
            return await ctx.send(f"-# couldn't download: {e}")
        if not data:
            return await ctx.send("-# attach an image or pass a URL")
        try:
            b64 = discord.utils._bytes_to_base64_data(data)
            route = discord.http.Route('PATCH', '/guilds/{guild_id}/members/@me', guild_id=ctx.guild.id)
            await self.bot.http.request(route, json={'avatar': b64})
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except discord.HTTPException as e:
            await ctx.send(f"-# discord rejected it: {e}")

    @help_meta(
        usage="`.removeavatar`",
        desc="Removes the server-specific bot avatar (falls back to the global one).",
        owner=True,
        perm_tier="guild_owner",
        section="Bot Profile",
        examples=[".removeavatar"],
        params=[],
        note="Owner only.",
    )
    @commands.command(name="removeavatar")
    @commands.guild_only()
    @commands.check(is_owner_or_creator)
    async def removeavatar(self, ctx):
        await self.setavatar(ctx, source="reset")

    @commands.command(name="setbanner")
    @help_meta(
        usage="`.setbanner [url|attachment|reset]`",
        desc="Changes the bot's server-specific banner.",
        section="Bot Profile",
        owner=True,
        perm_tier="guild_owner",
        examples=[".setbanner https://i.imgur.com/abc.png", ".setbanner reset"],
        params=[
            {"name": "source", "type": "str", "required": False, "desc": "Image URL, attachment, or `reset` to clear."},
        ],
        note="Server Owner / Bot Creator only. Discord rate-limits apply.",
    )
    @commands.guild_only()
    @commands.check(is_owner_or_creator)
    @commands.cooldown(2, 600, commands.BucketType.guild)
    async def setbanner(self, ctx, *, source: str = None):
        if source and source.lower() == "reset":
            try:
                route = discord.http.Route('PATCH', '/guilds/{guild_id}/members/@me', guild_id=ctx.guild.id)
                await self.bot.http.request(route, json={'banner': None})
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                return
            except discord.HTTPException as e:
                return await ctx.send(f"-# failed: {e}")
        try:
            data = await _resolve_image_bytes(ctx, source)
        except Exception as e:
            return await ctx.send(f"-# couldn't download: {e}")
        if not data:
            return await ctx.send("-# attach an image or pass a URL")
        try:
            b64 = discord.utils._bytes_to_base64_data(data)
            route = discord.http.Route('PATCH', '/guilds/{guild_id}/members/@me', guild_id=ctx.guild.id)
            await self.bot.http.request(route, json={'banner': b64})
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except discord.HTTPException as e:
            await ctx.send(f"-# discord rejected it: {e}")

    @commands.command(name="setnick", aliases=["botnick"])
    @help_meta(
        usage="`.setnick [nickname|reset]`",
        desc="Changes the bot's server-specific nickname.",
        section="Bot Profile",
        owner=True,
        perm_tier="guild_owner",
        examples=[".setnick CoolBot", ".setnick reset"],
        params=[
            {"name": "nick", "type": "str", "required": False, "desc": "New nickname, or `reset` to clear."},
        ],
        note="Server Owner / Bot Creator only.",
    )
    @commands.guild_only()
    @commands.check(is_owner_or_creator)
    async def setnick(self, ctx, *, nick: str = None):
        if nick and nick.lower() == "reset":
            nick = None
        try:
            await ctx.guild.me.edit(nick=nick)
            await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
        except discord.HTTPException as e:
            await ctx.send(f"-# failed: {e}")

    @commands.command(name="setserverbio")
    @help_meta(
        usage="`.setserverbio [bio]`",
        desc="Sets the bot's server-specific bio.",
        section="Bot Profile",
        owner=True,
        perm_tier="guild_owner",
        examples=[".setserverbio Cool bio"],
        params=[
            {"name": "bio", "type": "str", "required": False, "desc": "Server bio text."},
        ],
        note="Server Owner / Bot Creator only.",
    )
    @commands.guild_only()
    @commands.check(is_owner_or_creator)
    async def setserverbio(self, ctx, *, bio: str = None):
        await ctx.send("-# discord api does not support server-specific bios for bot accounts")

    @commands.command(name="setbio", aliases=["setbio_global", "botbio"])
    @help_meta(
        usage="`.setbio [text|reset]`",
        desc="Changes the bot's global application bio / description.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".setbio Hello world", ".setbio reset"],
        params=[
            {"name": "text", "type": "str", "required": False, "desc": "New description or `reset` to clear."},
        ],
        note="Creator only.",
    )
    @_creator_only()
    async def setbio(self, ctx, *, text: str = None):
        if text and text.lower() == "reset":
            text = ""
        try:
            route = discord.http.Route('PATCH', '/applications/@me')
            await self.bot.http.request(route, json={'description': text or ""})
            await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
        except discord.HTTPException as e:
            await ctx.send(f"-# failed: {e}")

    @commands.command(name="username", aliases=["botname", "setname_global"])
    @help_meta(
        usage="`.username <name>`",
        desc="Changes the bot's username.",
        section="Bot Profile",
        owner=True,
        perm_tier="creator",
        examples=[".username MyBot"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "New username (2-32 characters)."},
        ],
        note="Owner only. Discord rate-limits username changes to ~2 per 2 hours.",
    )
    @_creator_only()
    @commands.cooldown(2, 7200, commands.BucketType.default)
    async def username(self, ctx, *, name: str = None):
        # discord rate-limits username changes to ~2 per 2 hours; the
        # cooldown above mirrors that so the bot doesn't 429 itself.
        if not name or not name.strip():
            return await ctx.send("-# usage: `.username <new name>`")
        name = name.strip()
        if not (2 <= len(name) <= 32):
            return await ctx.send("-# username must be 2–32 characters")
        try:
            await self.bot.user.edit(username=name)
            await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
        except discord.HTTPException as e:
            await ctx.send(f"-# discord rejected it: {e}")

    # ── status rotation (.rpc) ───────────────────────────────
    @commands.group(name="rpc", invoke_without_command=True)
    @help_meta(
        usage="`.rpc`  ·  `.rpc add [emoji] <text>`  ·  `.rpc remove <n>`  ·  `.rpc clear`  ·  `.rpc interval <secs>`",
        desc="Auto-managed status rotation. 1 entry = static, 2+ = cycles. Max 5 entries, min 5s interval.",
        section="RPC",
        owner=True,
        perm_tier="creator",
        examples=[".rpc add ✦ playing with fire", ".rpc remove 2", ".rpc interval 30"],
        params=[
            {"name": "action", "type": "str", "required": False, "desc": "add, remove, clear, interval, or omit to show current rotation."},
            {"name": "emoji", "type": "str", "required": False, "desc": "Optional emoji (for add action)."},
            {"name": "text", "type": "str", "required": False, "desc": "Status text (for add action)."},
            {"name": "n", "type": "int", "required": False, "desc": "Index number (for remove action)."},
            {"name": "seconds", "type": "int", "required": False, "desc": "Interval in seconds (for interval action, min 5)."},
        ],
        note="Owner only. Statuses cycle in order. Max 5 entries, minimum 5s interval.",
    )
    @_creator_only()
    async def rpc_group(self, ctx):
        """Default invocation: show the rotation list + state."""
        view = RPCConfigView(ctx.author.id, ctx.guild.id if ctx.guild else None)
        await send_panel(ctx, view)

    @rpc_group.command(name="add")
    @help_meta(
        usage="`.rpc add [emoji] <text>`",
        desc="Adds a custom-status entry for rotation.",
        section="RPC",
        owner=True,
        perm_tier="creator",
        examples=[".rpc add ✦ playing with fire", ".rpc add listening to music"],
        params=[
            {"name": "emoji", "type": "str", "required": False, "desc": "Optional emoji prefix."},
            {"name": "text", "type": "str", "required": True, "desc": "Status text."},
        ],
        note="Owner only. Max 5 entries.",
    )
    @_creator_only()
    async def rpc_add(self, ctx, *, text: str = ""):
        """`.rpc add [emoji] <text>` — adds a custom-status entry.
        Emoji can be unicode (rendered) or custom guild emoji (often won't render)."""
        if not text.strip():
            return await ctx.send("-# usage: `.rpc add [emoji] <text>`")

        text = text.strip()
        emoji_payload = None
        display = text

        # custom guild emoji at the start? parse + warn that it likely won't render
        m = re.match(r"^(<a?:\w+:\d+>)\s*(.*)$", display)
        if m:
            emoji_payload = m.group(1)
            display = m.group(2).strip()
            await ctx.send(
                "-# fyi: discord rarely renders custom guild emoji in a bot's "
                "status. unicode emoji shows reliably."
            )
        # unicode emoji stays inside `display` (the name field) where it
        # always renders for bot custom statuses.

        n = rpc.add_entry({"type": "custom", "name": display, "emoji": emoji_payload})
        if n is None:
            return await ctx.send(
                f"-# at the cap of {RPC_MAX_ENTRIES} entries — remove one first"
            )
        await ctx.send(f"-# added entry `{n}` ({n}/{RPC_MAX_ENTRIES})")

    @rpc_group.command(name="remove", aliases=["rm", "del", "delete"])
    @help_meta(
        usage="`.rpc remove <n>`",
        desc="Removes a custom-status entry by its index number.",
        section="RPC",
        owner=True,
        perm_tier="creator",
        examples=[".rpc remove 2"],
        params=[
            {"name": "index", "type": "int", "required": True, "desc": "Index number of the entry to remove."},
        ],
        note="Owner only. Use `.rpc` without arguments to see the list with indices.",
    )
    @_creator_only()
    async def rpc_remove(self, ctx, index: int = None):
        if index is None:
            return await ctx.send("-# `.rpc remove <n>` — see `.rpc` for indices")
        removed = rpc.remove_entry(index)
        if not removed:
            return await ctx.send(f"-# no entry at index `{index}`")
        await ctx.message.add_reaction("<:redlotus:1263556248310386800>")

    @rpc_group.command(name="clear")
    @help_meta(
        usage="`.rpc clear`",
        desc="Removes all RPC entries and stops rotation.",
        section="RPC",
        owner=True,
        perm_tier="creator",
        examples=[".rpc clear"],
        params=[],
        note="Owner only. This cannot be undone.",
    )
    @_creator_only()
    async def rpc_clear(self, ctx):
        n = rpc.clear_entries()
        await ctx.send(f"-# cleared {n} entries · status reset")

    @rpc_group.command(name="interval")
    @help_meta(
        usage="`.rpc interval [seconds]`",
        desc="Sets or checks the interval for status rotation cycling.",
        section="RPC",
        owner=True,
        perm_tier="creator",
        examples=[".rpc interval 30", ".rpc interval 120"],
        params=[
            {"name": "seconds", "type": "int", "required": False, "desc": "Interval in seconds (min 5). Omit to check current interval."},
        ],
        note="Owner only.",
    )
    @_creator_only()
    async def rpc_interval(self, ctx, seconds: int = None):
        if seconds is None:
            return await ctx.send(
                f"-# current interval: `{rpc.get_interval()}s` "
                f"(min `{RPC_MIN_INTERVAL}s` — discord allows 5 status updates per 20s)"
            )
        if seconds < RPC_MIN_INTERVAL:
            return await ctx.send(
                f"-# minimum is `{RPC_MIN_INTERVAL}s` "
                "(discord rate limit: 5 updates per 20s)"
            )
        actual = rpc.set_interval(seconds)
        await ctx.send(f"-# interval set to `{actual}s`")


async def setup(bot: commands.Bot):
    await bot.add_cog(ProfileCog(bot))
