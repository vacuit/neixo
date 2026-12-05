import asyncio
from collections import OrderedDict
import copy
import logging
import re
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta, load_json_strict, save_json_strict
from v2ui import OwnedLayoutView, action_button, panel, refresh, send_panel, sep, title_row, truncate_text

log = logging.getLogger(__name__)

REMINDERS_FILE = f"{DATA_DIR}/reminders.json"
BIRTHDAYS_FILE = f"{DATA_DIR}/birthdays.json"

# ── cogs/reminders.py ───────────────────────────────────────────
COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Personal and server reminder scheduler.",
}

# ── time parsing ────────────────────────────────────────────────

_REL_RE = re.compile(r"^(\d+)([smhdw])$", re.IGNORECASE)
_REL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

# absolute datetime formats for `.remind`
_DT_FMTS = [
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d",
    "%Y-%m-%d",
]
# birthday formats for `.bday` — date only, year optional
_BDAY_FMTS = ["%Y/%m/%d", "%Y-%m-%d", "%m/%d", "%m-%d"]

# date-only formats (no time component)
_DATE_ONLY_FMTS = {"%d/%m/%Y", "%Y/%m/%d", "%Y-%m-%d", "%m/%d", "%m-%d"}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_when(s: str) -> datetime | None:
    """Parse `5m`, `2h`, `2026/11/08`, `2026/11/08 14:30` etc → UTC datetime."""
    s = s.strip()
    m = _REL_RE.match(s)
    if m:
        n = int(m.group(1))
        u = m.group(2).lower()
        return _now_utc() + timedelta(seconds=n * _REL_UNITS[u])
    for fmt in _DT_FMTS:
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            # If date-only and time is 00:00 and it's today but already past, interpret as tomorrow 00:00
            # This handles past-midnight input where user typed today's date expecting future.
            if fmt in _DATE_ONLY_FMTS:
                now = _now_utc()
                if dt.date() == now.date() and dt <= now:
                    dt += timedelta(days=1)
            return dt
        except ValueError:
            continue
    return None


def parse_interval(s: str) -> int | None:
    """Parse a repeat interval like `5m`, `2h`, `1d`, `1w` → seconds."""
    s = s.strip().lower()
    m = _REL_RE.match(s)
    if not m:
        return None
    n = int(m.group(1))
    if n <= 0:
        return None
    secs = n * _REL_UNITS[m.group(2)]
    # prevent spam: minimum 60s
    if secs < 60:
        return None
    return secs


def parse_bday(s: str) -> str | None:
    """Parse a date → 'MM-DD' string. Year is ignored (yearly recurring)."""
    s = s.strip()
    for fmt in _BDAY_FMTS:
        try:
            return datetime.strptime(s, fmt).strftime("%m-%d")
        except ValueError:
            continue
    # special handling for Feb 29 without year (1900 is not leap) - allow leap day
    if s in ("02-29", "02/29", "2/29", "2-29"):
        return "02-29"
    # try with leap year prefix for month-day formats
    for sep in ("/", "-"):
        if sep in s:
            parts = s.split(sep)
            if len(parts) == 2:
                try:
                    m, d = int(parts[0]), int(parts[1])
                    if m == 2 and d == 29:
                        return "02-29"
                except ValueError:
                    pass
    return None


def _format_delta(d: timedelta) -> str:
    secs = int(d.total_seconds())
    if secs < 0:
        secs = 0
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        m, s = divmod(secs, 60)
        return f"{m}m {s}s" if s else f"{m}m"
    if secs < 86400:
        h, rem = divmod(secs, 3600)
        m = rem // 60
        return f"{h}h {m}m" if m else f"{h}h"
    d_, rem = divmod(secs, 86400)
    h = rem // 3600
    return f"{d_}d {h}h" if h else f"{d_}d"


# ── persistence ────────────────────────────────────────────────

def _load_reminders() -> dict:
    try:
        raw = load_json_strict(REMINDERS_FILE)
    except FileNotFoundError:
        raw = {}
    except Exception:
        log.exception("failed to load reminders")
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    # schema validation: ensure items have required fields
    items = raw.get("items", [])
    valid_items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        # require user_id, trigger_iso, text
        if "user_id" not in it or "trigger_iso" not in it or "text" not in it:
            log.warning(f"quarantining corrupt reminder missing fields: {it}")
            continue
        valid_items.append(it)
    return {
        "next_id": int(raw.get("next_id", 1)),
        "items": valid_items,
        "dead_letter": list(raw.get("dead_letter", [])),
    }


def _save_reminders(state: dict) -> None:
    save_json_strict(REMINDERS_FILE, {
        "next_id": int(state.get("next_id", 1)),
        "items": list(state.get("items", [])),
        "dead_letter": list(state.get("dead_letter", []))[-500:],
    })


def _load_birthdays() -> dict:
    try:
        raw = load_json_strict(BIRTHDAYS_FILE)
    except FileNotFoundError:
        raw = {}
    except Exception:
        log.exception("failed to load birthdays")
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {"items": list(raw.get("items", []))}


def _save_birthdays(state: dict) -> None:
    save_json_strict(BIRTHDAYS_FILE, {"items": list(state.get("items", []))})


# ── target resolution for .bday ────────────────────────────────

_MENTION_RE = re.compile(r"<@!?(\d+)>")
_ROLE_MENTION_RE = re.compile(r"<@&(\d+)>")

def _resolve_target(bot: commands.Bot, raw: str | None, fallback: discord.User) -> tuple[int, str]:
    """Returns (target_id, target_name). `target_id` is 0 if it's a free-text
    label (so plain names work even without a resolvable user)."""
    if not raw:
        return fallback.id, fallback.display_name if hasattr(fallback, "display_name") else fallback.name
    raw = raw.strip()
    m = _MENTION_RE.match(raw)
    if m:
        uid = int(m.group(1))
        u = bot.get_user(uid)
        return uid, (u.display_name if (u and hasattr(u, "display_name")) else (u.name if u else f"User {uid}"))
    # role mention - treat as free-text label, not user ID
    if _ROLE_MENTION_RE.match(raw):
        return 0, raw
    # Only treat pure digits as user ID if it looks like a Discord snowflake (long, 15+ chars, typical)
    # Avoid misidentifying free-text numeric names like "123" as user IDs
    if raw.isdigit():
        # Discord IDs are typically 17-19 digits; allow 15+ to be safe, but not short numeric names
        if len(raw) >= 15:
            try:
                uid = int(raw)
                u = bot.get_user(uid)
                return uid, (u.display_name if (u and hasattr(u, "display_name")) else (u.name if u else f"User {uid}"))
            except (ValueError, OverflowError):
                pass
        # short numeric string is free-text label
        return 0, raw
    # free-text label
    return 0, raw


# ────────────────────────────────────────────────────────────────

class RemindListView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "RemindersCog", guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=120.0)
        self.cog = cog
        self.guild_id = guild_id
        self._cancel_select: discord.ui.Select | None = None
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        state = _load_reminders()
        my = sorted(
            (it for it in state.get("items", []) if it["user_id"] == self.author_id),
            key=lambda x: x["trigger_iso"],
        )
        top_row = title_row(f"**your reminders** ({len(my)})")
        children: list[discord.ui.Item] = [top_row, sep()]

        if not my:
            children.append(discord.ui.TextDisplay("-# no reminders set"))
        else:
            lines = []
            options = []
            now = _now_utc()
            for it in my:
                try:
                    trig = datetime.fromisoformat(it["trigger_iso"])
                    if trig.tzinfo is None:
                        trig = trig.replace(tzinfo=timezone.utc)
                    in_str = _format_delta(trig - now) if trig > now else "any sec"
                    if trig <= now and trig < now - timedelta(seconds=10):
                        in_str = "overdue"
                except Exception:
                    in_str = "?"
                text_preview = it["text"][:60] + ("…" if len(it["text"]) > 60 else "")
                if it.get("recurring") and it.get("interval_seconds"):
                    interval_str = _format_delta(timedelta(seconds=it["interval_seconds"]))
                    lines.append(f"`#{it['id']}` every **{interval_str}** (in **{in_str}**) — {text_preview}")
                else:
                    lines.append(f"`#{it['id']}` in **{in_str}** — {text_preview}")

                if len(options) < 25:
                    options.append(
                        discord.SelectOption(
                            label=f"#{it['id']} — {text_preview}"[:100],
                            value=str(it["id"]),
                            description=f"in {in_str}"[:100],
                        )
                    )

            display_text = "\n".join(lines[:15])
            if len(lines) > 15:
                display_text += f"\n-# ...and {len(lines) - 15} more"
            children.append(discord.ui.TextDisplay(truncate_text(display_text, 3500)))
            children.append(sep())
            if options:
                self._cancel_select = discord.ui.Select(
                    placeholder="cancel a reminder...",
                    options=options,
                )
                self._cancel_select.callback = self._on_cancel_select
                children.append(discord.ui.ActionRow(self._cancel_select))

            clear_btn = action_button("clear all", self._on_clear_all)
            children.append(discord.ui.ActionRow(clear_btn))

        self.add_item(panel(self.guild_id, *children))

    async def _on_cancel_select(self, interaction: discord.Interaction):
        if not self._cancel_select or not self._cancel_select.values:
            return
        await interaction.response.defer()
        rid = int(self._cancel_select.values[0])
        async with self.cog._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            state["items"] = [
                it for it in state.get("items", [])
                if not (it["id"] == rid and it["user_id"] == self.author_id)
            ]
            self.cog._mark_deleted(rid)
            await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
        await asyncio.to_thread(self.rebuild)
        await refresh(interaction, self)

    async def _on_clear_all(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with self.cog._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            deleted = [it["id"] for it in state.get("items", []) if it["user_id"] == self.author_id]
            for rid in deleted:
                self.cog._mark_deleted(rid)
            state["items"] = [it for it in state.get("items", []) if it["user_id"] != self.author_id]
            await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
        await asyncio.to_thread(self.rebuild)
        await refresh(interaction, self)


class BdayListView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "RemindersCog", guild_id: int | None = None):
        super().__init__(author_id=author_id, timeout=120.0)
        self.cog = cog
        self.guild_id = guild_id
        self._remove_select: discord.ui.Select | None = None
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        bs = _load_birthdays()
        my = sorted(
            (it for it in bs.get("items", []) if it["creator_id"] == self.author_id),
            key=lambda x: x["month_day"],
        )
        top_row = title_row(f"**your saved birthdays** ({len(my)})")
        children: list[discord.ui.Item] = [top_row, sep()]

        if not my:
            children.append(discord.ui.TextDisplay("-# no birthdays saved"))
        else:
            lines = [f"`{it['month_day']}` — **{it['target_name']}**" for it in my]
            options = []
            for it in my[:25]:
                options.append(
                    discord.SelectOption(
                        label=f"{it['month_day']} — {it['target_name']}"[:100],
                        value=f"{it['target_id']}:{it.get('target_name', '')}",
                    )
                )

            bday_text = "\n".join(lines[:20])
            if len(lines) > 20:
                bday_text += f"\n-# ...and {len(lines) - 20} more"
            children.append(discord.ui.TextDisplay(truncate_text(bday_text, 3500)))
            if options:
                children.append(sep())
                self._remove_select = discord.ui.Select(
                    placeholder="remove a birthday...",
                    options=options,
                )
                self._remove_select.callback = self._on_remove_select
                children.append(discord.ui.ActionRow(self._remove_select))

        self.add_item(panel(self.guild_id, *children))

    async def _on_remove_select(self, interaction: discord.Interaction):
        if not self._remove_select or not self._remove_select.values:
            return
        await interaction.response.defer()
        val = self._remove_select.values[0]
        tid_str, tname = val.split(":", 1)
        tid = int(tid_str)
        async with self.cog._birthdays_lock:
            bs = await asyncio.to_thread(_load_birthdays)
            bs["items"] = [
                it for it in bs.get("items", [])
                if not (it["creator_id"] == self.author_id
                        and it["target_id"] == tid
                        and (tid != 0 or it.get("target_name") == tname))
            ]
            await asyncio.to_thread(_save_birthdays, copy.deepcopy(bs))
        await asyncio.to_thread(self.rebuild)
        await refresh(interaction, self)


class RemindersCog(commands.Cog, name="Reminders"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._last_scan: dict[int, dict[int, str]] = {}  # guild_id → {1: "∞・", 2: "🔥"}
        self.task: asyncio.Task | None = None
        self._reminders_lock = asyncio.Lock()
        self._birthdays_lock = asyncio.Lock()
        self._deleted_ids: OrderedDict[int, None] = OrderedDict()

    def _mark_deleted(self, rid: int) -> None:
        self._deleted_ids[rid] = None
        self._deleted_ids.move_to_end(rid)
        while len(self._deleted_ids) > 1000:
            self._deleted_ids.popitem(last=False)

    async def cog_load(self):
        self.task = asyncio.create_task(self._scheduler())

    async def cog_unload(self):
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None

    # ── scheduler ─────────────────────────────────────────────
    async def _scheduler(self):
        try:
            await self.bot.wait_until_ready()
        except RuntimeError as e:
            if "not been properly initialised" in str(e):
                log.debug("reminder scheduler wait_until_ready skipped (offline): %s", e)
            else:
                log.warning("reminder scheduler wait_until_ready failed: %s", e)
            return
        except Exception as e:
            log.warning("reminder scheduler wait_until_ready failed: %s", e)
            return
        try:
            INTERVAL = 30
            while not self.bot.is_closed():
                tick_start = _now_utc()
                try:
                    await self._tick()
                except Exception as e:
                    log.warning("reminder scheduler tick error: %s", e)
                elapsed = (_now_utc() - tick_start).total_seconds()
                await asyncio.sleep(max(0, INTERVAL - elapsed))
        except asyncio.CancelledError:
            pass

    async def _tick(self):
        now = _now_utc()
        # ── reminders ────
        async with self._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            due, kept = [], []
            quarantined = []
            for it in state["items"]:
                if it.get("id") in self._deleted_ids:
                    continue
                try:
                    trig = datetime.fromisoformat(it["trigger_iso"])
                    # ensure tz aware; fromisoformat may produce naive if stored without tz
                    if trig.tzinfo is None:
                        trig = trig.replace(tzinfo=timezone.utc)
                except Exception as e:
                    log.warning(f"quarantining corrupt reminder {it.get('id')} trigger_iso parse error: {e}")
                    # keep but not due -> quarantine to avoid silent data loss
                    kept.append(it)
                    quarantined.append(it)
                    continue
                (due if trig <= now else kept).append(it)
            if due or len(kept) != len(state["items"]):
                state["items"] = kept
                await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
            # log quarantined if any
            if quarantined:
                log.warning(f"quarantined {len(quarantined)} corrupt reminders")
        failed = []
        reschedule = []
        dead_letter = []
        if due:
            for it in due:
                if it.get("id") in self._deleted_ids:
                    continue
                if it.get("retries", 0) >= 3 or it.get("attempts", 0) >= 3:
                    log.warning("reminder %s for user %s reached max retries, archiving to dead_letter", it.get("id"), it.get("user_id"))
                    dead_letter.append(it)
                    continue
                u = self.bot.get_user(it["user_id"])
                if u is None:
                    try:
                        u = await self.bot.fetch_user(it["user_id"])
                    except (discord.NotFound, discord.Forbidden):
                        dead_letter.append(it)
                        continue
                    except Exception:
                        it["retries"] = it.get("retries", 0) + 1
                        it["attempts"] = it.get("attempts", 0) + 1
                        if it["retries"] >= 3:
                            dead_letter.append(it)
                        else:
                            failed.append(it)
                        continue
                embed_color = get_embed_color(it.get("guild_id")) if it.get("guild_id") else get_embed_color(0)
                dm_sent = False
                try:
                    await u.send(
                        embed=discord.Embed(
                            title="reminder",
                            description=it["text"],
                            color=embed_color,
                        )
                    )
                    dm_sent = True
                except (discord.NotFound, discord.Forbidden):
                    channel_id = it.get("channel_id")
                    if channel_id:
                        ch = self.bot.get_channel(channel_id)
                        if ch is None:
                            try:
                                ch = await self.bot.fetch_channel(channel_id)
                            except Exception:
                                ch = None
                        if ch:
                            try:
                                await ch.send(
                                    content=u.mention,
                                    embed=discord.Embed(
                                        title="reminder",
                                        description=it["text"],
                                        color=embed_color,
                                    ),
                                    allowed_mentions=discord.AllowedMentions(users=[u]),
                                )
                                dm_sent = True
                            except (discord.NotFound, discord.Forbidden):
                                pass
                            except Exception as e:
                                log.warning(f"fallback reminder channel send failed for {it.get('id')}: {e}")
                    if not dm_sent:
                        dead_letter.append(it)
                        continue
                except discord.HTTPException:
                    it["retries"] = it.get("retries", 0) + 1
                    it["attempts"] = it.get("attempts", 0) + 1
                    if it["retries"] >= 3:
                        dead_letter.append(it)
                    else:
                        failed.append(it)
                    continue
                except Exception as e:
                    log.warning(f"reminder send failed for {it.get('id')}: {e}")
                    it["retries"] = it.get("retries", 0) + 1
                    it["attempts"] = it.get("attempts", 0) + 1
                    if it["retries"] >= 3:
                        dead_letter.append(it)
                    else:
                        failed.append(it)
                    continue

                if it.get("recurring") and it.get("interval_seconds"):
                    try:
                        trig = datetime.fromisoformat(it["trigger_iso"])
                        if trig.tzinfo is None:
                            trig = trig.replace(tzinfo=timezone.utc)
                    except Exception:
                        trig = now
                    nxt = it.copy()
                    nxt["trigger_iso"] = (trig + timedelta(seconds=it["interval_seconds"])).isoformat()
                    nxt["attempts"] = 0
                    nxt["retries"] = 0
                    nxt["_needs_new_id"] = True
                    reschedule.append(nxt)

            if failed or reschedule or dead_letter:
                async with self._reminders_lock:
                    state = await asyncio.to_thread(_load_reminders)
                    to_keep_failed = [r for r in failed if r.get("id") not in self._deleted_ids]
                    # Filter against _deleted_ids BEFORE assigning next_id so cancelled recurring items stay cancelled.
                    to_keep_reschedule = [r for r in reschedule if r.get("id") not in self._deleted_ids]
                    for nxt in to_keep_reschedule:
                        if nxt.pop("_needs_new_id", False):
                            nxt["id"] = state["next_id"]
                            state["next_id"] += 1
                    state["items"].extend(to_keep_failed)
                    state["items"].extend(to_keep_reschedule)
                    if dead_letter:
                        state.setdefault("dead_letter", []).extend(dead_letter)
                    await asyncio.to_thread(_save_reminders, copy.deepcopy(state))

        # ── birthdays ────
        # snapshot under lock, do I/O outside, then re-acquire to mutate
        async with self._birthdays_lock:
            bs = await asyncio.to_thread(_load_birthdays)
            # snapshot items to process outside lock
            items_snapshot = list(bs["items"])
            today_md = now.strftime("%m-%d")
            tomorrow_md = (now + timedelta(days=1)).strftime("%m-%d")
            cur_year = now.year
            # need to know leap handling: if Feb 29 birthday, notify Feb 28 on non-leap
            is_leap = (cur_year % 4 == 0 and (cur_year % 100 != 0 or cur_year % 400 == 0))
            # For non-leap years, treat 02-29 as 02-28
            effective_today = today_md
            effective_tomorrow = tomorrow_md
            # we handle per-item below

        # collect changes to apply after I/O
        to_update = []  # list of (index, field, value)
        # map month_day to index for updates
        for idx, it in enumerate(items_snapshot):
            md = it.get("month_day")
            # leap fallback
            check_today = today_md
            check_tomorrow = tomorrow_md
            if md == "02-29" and not is_leap:
                # on non-leap year, treat birthday as Feb 28
                check_today = "02-28" if today_md == "02-28" else today_md
                check_tomorrow = "02-28" if tomorrow_md == "02-28" else tomorrow_md
                # we need to compare md==02-29 against effective dates
                # if today is 02-28 in non-leap, then md==02-29 should match today
                # similarly tomorrow
                match_today = (today_md == "02-28" and md == "02-29")
                match_tomorrow = (tomorrow_md == "02-28" and md == "02-29")
            else:
                match_today = (md == today_md)
                match_tomorrow = (md == tomorrow_md)

            # ── day-before reminder ────
            if match_tomorrow and it.get("last_pre_notified_year") != cur_year:
                creator = self.bot.get_user(it["creator_id"])
                if creator is None:
                    try:
                        creator = await self.bot.fetch_user(it["creator_id"])
                    except Exception:
                        creator = None
                if creator is not None:
                    target_name = it.get("target_name", "someone")
                    try:
                        await creator.send(
                            embed=discord.Embed(
                                title="birthday tomorrow",
                                description=f"heads up — **{target_name}**'s birthday is tomorrow",
                                color=get_embed_color(it.get("guild_id")),
                            )
                        )
                    except discord.HTTPException:
                        pass
                    except Exception:
                        pass
                    to_update.append((idx, "last_pre_notified_year", cur_year))

            # ── day-of reminder ────
            if match_today and it.get("last_notified_year") != cur_year:
                # need creator again if not already fetched for tomorrow? fetch anew
                creator = self.bot.get_user(it["creator_id"])
                if creator is None:
                    try:
                        creator = await self.bot.fetch_user(it["creator_id"])
                    except Exception:
                        creator = None
                if creator is not None:
                    target_name = it.get("target_name", "someone")
                    try:
                        await creator.send(
                            embed=discord.Embed(
                                title="birthday today",
                                description=f"today is **{target_name}**'s birthday — go wish them",
                                color=get_embed_color(it.get("guild_id")),
                            )
                        )
                    except discord.HTTPException:
                        pass
                    except Exception:
                        pass
                    # avoid duplicate entry if already queued
                    # check if this idx already has last_notified pending
                    found = False
                    for ui, field, _ in to_update:
                        if ui == idx and field == "last_notified_year":
                            found = True
                    if not found:
                        to_update.append((idx, "last_notified_year", cur_year))

        if to_update:
            async with self._birthdays_lock:
                bs = await asyncio.to_thread(_load_birthdays)
                # apply updates by matching creator/target identity (safer than idx if list changed)
                # we use snapshot index but re-map via position if length same; fallback to search
                for idx, field, val in to_update:
                    if 0 <= idx < len(bs["items"]):
                        # verify same item or find by creator/target
                        orig = items_snapshot[idx]
                        # try direct idx if same creator/target
                        if bs["items"][idx].get("creator_id") == orig.get("creator_id") and bs["items"][idx].get("target_id") == orig.get("target_id") and bs["items"][idx].get("month_day") == orig.get("month_day"):
                            bs["items"][idx][field] = val
                        else:
                            # search
                            for it2 in bs["items"]:
                                if it2.get("creator_id") == orig.get("creator_id") and it2.get("target_id") == orig.get("target_id") and it2.get("month_day") == orig.get("month_day"):
                                    it2[field] = val
                                    break
                await asyncio.to_thread(_save_birthdays, copy.deepcopy(bs))

    # ── color helper that survives DMs ────────────────────────
    def _color(self, ctx) -> int:
        return get_embed_color(ctx.guild.id) if ctx.guild else get_embed_color(0)

    # ── .remind ────────────────────────────────────────────
    @commands.group(name="remind", aliases=["reminder"], invoke_without_command=True)
    @commands.cooldown(3, 10, commands.BucketType.user)
    @help_meta(
        usage="`.remind <when> <text>`",
        desc="dm-yourself a one-off or recurring reminder with relative or absolute time",
        section="Reminders",
        examples=[".remind 5m take out pizza rolls", ".remind every 1d water the plants", ".remind list"],
        params=[
            {"name": "when", "type": "str", "required": True, "desc": "Relative (`5m`, `2h`, `1d`, `1w`), absolute (`2026/12/25 14:30` UTC), or `every` for recurring."},
            {"name": "text", "type": "str", "required": True, "desc": "Reminder message (max 500 chars)."},
        ],
        note="subcommands: .remind list, .remind cancel <id>",
    )
    async def remind(self, ctx, when: str = None, *, text: str = None):
        if not when or not text:
            return await ctx.send(
                "-# usage: `.remind <when> <text>`\n"
                "-# • relative: `5s`, `5m`, `2h`, `2d`, `1w`\n"
                "-# • absolute: `2026/11/08` or `2026/11/08 14:30` (UTC)\n"
                "-# • recurring: `.remind every 1d <text>`\n"
                "-# • `.remind list` · `.remind cancel <id>`"
            )

        entry = {
            "user_id": ctx.author.id,
            "channel_id": ctx.channel.id if ctx.channel else None,
            "text": text.strip()[:500],
            "created_iso": _now_utc().isoformat(),
        }

        if when == "every":
            iv_text, sep, rest = (text.strip() + " ").partition(" ")
            interval = parse_interval(iv_text)
            if not interval or not rest.strip():
                return await ctx.send(
                    "-# usage: `.remind every <interval> <text>` — e.g. `.remind every 1d water the plants`"
                )
            entry["interval_seconds"] = interval
            entry["recurring"] = True
            entry["text"] = rest.strip()[:500]
            trig = _now_utc() + timedelta(seconds=interval)
        else:
            trig = parse_when(when)
            if not trig:
                return await ctx.send("-# couldn't parse that time. try `5m`, `2h`, or `2026/11/08`")
            if trig <= _now_utc():
                return await ctx.send("-# that time is in the past")

        async with self._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            # quota: max 25 per user
            user_count = sum(1 for it in state["items"] if it["user_id"] == ctx.author.id)
            if user_count >= 25:
                return await ctx.send("-# you have too many reminders (max 25). cancel some with `.remind cancel <id>`")
            rid = state["next_id"]
            state["next_id"] = rid + 1
            entry["id"] = rid
            entry["trigger_iso"] = trig.isoformat()
            state["items"].append(entry)
            await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
        delta = trig - _now_utc()
        if entry.get("recurring"):
            await ctx.send(
                f"-# got u — DMing every **{_format_delta(timedelta(seconds=entry['interval_seconds']))}**, first in **{_format_delta(delta)}** (`#{rid}`)"
            )
        else:
            await ctx.send(f"-# got u — DMing in **{_format_delta(delta)}** (`#{rid}`)")

    @remind.command(name="list")
    @help_meta(
        usage="`.remind list`",
        desc="lists all your active reminders",
        section="Reminders",
        examples=[".remind list"],
        params=[],
        note="shows reminder ids, time remaining, and preview of the message.",
    )
    async def remind_list(self, ctx):
        view = await asyncio.to_thread(RemindListView, ctx.author.id, self, ctx.guild.id if ctx.guild else None)
        await send_panel(ctx, view)

    @remind.command(name="cancel", aliases=["rm", "del", "delete"])
    @help_meta(
        usage="`.remind cancel <id>`",
        desc="cancels a reminder by its id",
        section="Reminders",
        examples=[".remind cancel 3"],
        params=[
            {"name": "id", "type": "int", "required": True, "desc": "The reminder ID (shown in `.remind list`)."},
        ],
        note="you can only cancel your own reminders.",
    )
    async def remind_cancel(self, ctx, rid: int):
        async with self._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            before = len(state.get("items", []))
            state["items"] = [
                it for it in state.get("items", [])
                if not (it["id"] == rid and it["user_id"] == ctx.author.id)
            ]
            if len(state["items"]) == before:
                return await ctx.send(f"-# no reminder `#{rid}` of urs")
            self._mark_deleted(rid)
            await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
        await ctx.send(f"-# cancelled `#{rid}`")

    @remind.command(name="clear")
    @help_meta(
        usage="`.remind clear`",
        desc="cancels all your reminders",
        section="Reminders",
        examples=[".remind clear"],
        params=[],
    )
    async def remind_clear(self, ctx):
        async with self._reminders_lock:
            state = await asyncio.to_thread(_load_reminders)
            deleted = [it["id"] for it in state.get("items", []) if it["user_id"] == ctx.author.id]
            for rid in deleted:
                self._mark_deleted(rid)
            state["items"] = [it for it in state.get("items", []) if it["user_id"] != ctx.author.id]
            await asyncio.to_thread(_save_reminders, copy.deepcopy(state))
        await ctx.send(f"-# cleared {len(deleted)} reminders")

    # ── .bday ──────────────────────────────────────────────
    @commands.group(name="bday", aliases=["birthday"], invoke_without_command=True)
    @commands.cooldown(3, 10, commands.BucketType.user)
    @help_meta(
        usage="`.bday <date> [@user|name]`  ·  `.bday list`  ·  `.bday remove [@user]`",
        desc="saves a birthday and dms you every year on that date",
        section="Reminders",
        examples=[".bday 11/08", ".bday 2002/11/08 @user", ".bday list"],
        params=[
            {"name": "date", "type": "str", "required": True, "desc": "Birthday date: `MM/DD` or `YYYY/MM/DD`."},
            {"name": "target", "type": "str", "required": False, "desc": "Optional @user or name. Defaults to yourself."},
        ],
        note="the bot will dm you a birthday greeting every year on the saved date.",
    )
    async def bday(self, ctx, date: str = None, *, target: str = None):
        if not date:
            return await ctx.send(
                "-# usage: `.bday <date> [@user or name]`\n"
                "-# • date: `2002/11/08` or just `11/08` (year optional)\n"
                "-# • `.bday list` · `.bday remove [@user]`"
            )
        md = parse_bday(date)
        if not md:
            return await ctx.send("-# couldn't parse the date. try `11/08` or `2002/11/08`")

        target_id, target_name = _resolve_target(self.bot, target, ctx.author)

        async with self._birthdays_lock:
            bs = await asyncio.to_thread(_load_birthdays)
            # quota: max 20 per creator
            user_bdays = [it for it in bs["items"] if it["creator_id"] == ctx.author.id]
            if len(user_bdays) >= 20 and not any(it["target_id"] == target_id and (target_id != 0 or it.get("target_name") == target_name) for it in user_bdays):
                return await ctx.send("-# you have too many birthdays (max 20). remove some first.")
            # remove any existing entry for this (creator, target) so re-setting
            # overwrites instead of duplicating
            bs["items"] = [
                it for it in bs["items"]
                if not (it["creator_id"] == ctx.author.id
                        and it["target_id"] == target_id
                        and (target_id != 0 or it.get("target_name") == target_name))
            ]
            bs["items"].append({
                "creator_id": ctx.author.id,
                "target_id": target_id,
                "target_name": target_name,
                "month_day": md,
                "last_notified_year": 0,
                "last_pre_notified_year": 0,
                "guild_id": ctx.guild.id if ctx.guild else None,
            })
            await asyncio.to_thread(_save_birthdays, copy.deepcopy(bs))
        await ctx.send(
            f"-# saved — i'll DM u every year on `{md}` for **{target_name}**",
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bday.command(name="list")
    @help_meta(
        usage="`.bday list`",
        desc="lists all your saved birthdays",
        section="Reminders",
        examples=[".bday list"],
        params=[],
        note="shows the saved dates and names.",
    )
    async def bday_list(self, ctx):
        view = await asyncio.to_thread(BdayListView, ctx.author.id, self, ctx.guild.id if ctx.guild else None)
        await send_panel(ctx, view)

    @bday.command(name="remove", aliases=["rm", "del", "delete"])
    @help_meta(
        usage="`.bday remove [@user]`",
        desc="removes a saved birthday",
        section="Reminders",
        examples=[".bday remove @user"],
        params=[
            {"name": "target", "type": "str", "required": False, "desc": "The user or name whose birthday to remove. Defaults to yourself."},
        ],
        note="this cannot be undone.",
    )
    async def bday_remove(self, ctx, *, target: str = None):
        target_id, target_name = _resolve_target(self.bot, target, ctx.author)
        async with self._birthdays_lock:
            bs = await asyncio.to_thread(_load_birthdays)
            before = len(bs["items"])
            bs["items"] = [
                it for it in bs["items"]
                if not (it["creator_id"] == ctx.author.id
                        and it["target_id"] == target_id
                        and (target_id != 0 or it.get("target_name") == target_name))
            ]
            if len(bs["items"]) == before:
                return await ctx.send(f"-# no birthday saved for **{target_name}**", allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(_save_birthdays, copy.deepcopy(bs))
        await ctx.send(f"-# removed birthday for **{target_name}**", allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(RemindersCog(bot))
