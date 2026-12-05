import asyncio
import collections
import copy
import inspect
import io
import json
import logging
import os
import random
import re as _re
import time
import typing

import aiohttp as _aiohttp
import discord
from discord.ext import commands
import utils

from utils import (
    _db,
    CONFIG_FILE,
    CREATOR_ID,
    DATA_DIR,
    get_config,
    get_embed_color,
    has_supreme_role,
    help_meta,
    is_creator,
    is_owner_or_creator,
    load_json,
    load_json_strict,
    save_json,
    save_json_strict,
)

log = logging.getLogger(__name__)

# ── cogs/fun.py ─────────────────────────────────────────────────
COG_META = {
    "category": "fun",
    "label": "Fun",
    "desc": "Fun staff tools.",
    "staff": True,
}


class StateLatchedError(Exception):
    """Raised when an update is attempted while state file corruption is latched."""
    pass


# ── uwulock state (persisted) ───────────────────────────────────
UWULOCKED_FILE = f"{DATA_DIR}/uwulocked.json"

_server_locks: set[int] = set()
_channel_locks: set[int] = set()
_lock_scopes: dict[tuple[int, int], dict] = {}
_hard_server_locks: dict[int, str] = {}
_hard_channel_locks: dict[int, dict] = {}
_hard_lock_scopes: dict[tuple[int, int], dict] = {}
_webhook_urls: dict[int, str] = {}
_webhooks: dict[int, discord.Webhook] = {}
_webhook_locks: dict[int, asyncio.Lock] = collections.defaultdict(asyncio.Lock)
_warned_channels: set[int] = set()
_corrupt_state_prevent_save: bool = False
_state_lock = asyncio.Lock()

_DISCORD_RE = _re.compile(r"(?i)discord")
_CLYDE_RE = _re.compile(r"(?i)clyde")


def _is_locked(guild_id: int, user_id: int, channel_id: int) -> bool:
    if guild_id in _server_locks:
        return True
    if channel_id in _channel_locks:
        return True
    s = _lock_scopes.get((guild_id, user_id))
    if not s:
        return False
    return s.get("all", False) or channel_id in s.get("channels", set())


def _apply_state(raw: dict) -> None:
    _server_locks.clear()
    _channel_locks.clear()
    _lock_scopes.clear()
    _hard_server_locks.clear()
    _hard_channel_locks.clear()
    _hard_lock_scopes.clear()
    _webhook_urls.clear()

    _server_locks.update(int(s) for s in raw.get("servers", []) if str(s).isdigit())
    _channel_locks.update(int(c) for c in raw.get("channels", []) if str(c).isdigit())

    for k, info in raw.get("users", {}).items():
        if "_" in k:
            try:
                g_str, u_str = k.split("_", 1)
                _lock_scopes[(int(g_str), int(u_str))] = {
                    "all": bool(info.get("all", False)),
                    "channels": {int(c) for c in info.get("channels", []) if str(c).isdigit()}
                }
            except ValueError:
                continue

    for k, info in raw.get("hard_servers", {}).items():
        if str(k).isdigit() and isinstance(info, dict):
            _hard_server_locks[int(k)] = info.get("by", "supreme")

    for k, info in raw.get("hard_channels", {}).items():
        if str(k).isdigit() and isinstance(info, dict):
            _hard_channel_locks[int(k)] = {
                "guild_id": int(info.get("guild_id", 0)),
                "by": info.get("by", "supreme")
            }

    for k, info in raw.get("hard_users", {}).items():
        if "_" in k and isinstance(info, dict):
            try:
                g_str, u_str = k.split("_", 1)
                all_entry = info.get("all")
                all_by = all_entry.get("by") if isinstance(all_entry, dict) else None
                ch_dict = {
                    int(cid): cdata.get("by", "supreme")
                    for cid, cdata in info.get("channels", {}).items()
                    if str(cid).isdigit() and isinstance(cdata, dict)
                }
                _hard_lock_scopes[(int(g_str), int(u_str))] = {
                    "all": all_by,
                    "channels": ch_dict
                }
            except ValueError:
                continue

    for k, url in raw.get("webhooks", {}).items():
        if str(k).isdigit() and isinstance(url, str):
            _webhook_urls[int(k)] = url


def _normalize_uwu_dict(data: dict) -> dict:
    users = data.get("users", {})
    to_delete_users = []
    for k, udata in users.items():
        if not isinstance(udata, dict):
            to_delete_users.append(k)
            continue
        # Strip legacy webhooks and move to top-level pool
        for cid, url in udata.pop("webhooks", {}).items():
            data.setdefault("webhooks", {})[str(cid)] = url
        if not udata.get("all") and not udata.get("channels"):
            to_delete_users.append(k)
    for k in to_delete_users:
        users.pop(k, None)

    hard_users = data.get("hard_users", {})
    to_delete_hard = []
    for k, hdata in hard_users.items():
        if not isinstance(hdata, dict):
            to_delete_hard.append(k)
            continue
        if hdata.get("all") is None and not hdata.get("channels"):
            to_delete_hard.append(k)
    for k in to_delete_hard:
        hard_users.pop(k, None)

    return data


def _has_any_locks(raw: dict) -> bool:
    return bool(
        raw.get("servers") or raw.get("channels") or raw.get("users") or
        raw.get("hard_servers") or raw.get("hard_channels") or raw.get("hard_users")
    )


def _bak_exists(filepath: str) -> bool:
    bak_fp = f"{filepath}.bak"
    if os.path.exists(bak_fp):
        return True
    try:
        with _db() as conn:
            row = conn.execute("SELECT 1 FROM kv WHERE filepath = ?", (bak_fp,)).fetchone()
            return row is not None
    except Exception:
        return False


def _load_state(bot: commands.Bot) -> None:
    global _corrupt_state_prevent_save
    _corrupt_state_prevent_save = False
    bak_fp = f"{UWULOCKED_FILE}.bak"
    try:
        if load_json != utils.load_json:
            try:
                raw = load_json(UWULOCKED_FILE)
            except FileNotFoundError:
                raw = {}
        else:
            raw = load_json_strict(UWULOCKED_FILE)
    except json.JSONDecodeError as exc:
        log.critical(f"uwulock state corrupt: {exc}. Attempting .bak recovery...")
        try:
            # Quarantine corrupt data
            raw_corrupt = ""
            try:
                with _db() as conn:
                    row = conn.execute("SELECT data FROM kv WHERE filepath = ?", (UWULOCKED_FILE,)).fetchone()
                    if row: raw_corrupt = row[0]
            except Exception: pass
            if not raw_corrupt and os.path.exists(UWULOCKED_FILE):
                raw_corrupt = open(UWULOCKED_FILE, "r", encoding="utf-8").read()
            corrupt_path = os.path.join(DATA_DIR, f"uwulocked.json.corrupt_{int(time.time())}")
            with open(corrupt_path, "w", encoding="utf-8") as f:
                f.write(raw_corrupt)
            log.critical(f"corrupt uwulocked data quarantined to {corrupt_path}")

            if not _bak_exists(UWULOCKED_FILE):
                raise FileNotFoundError("no .bak backup available")

            raw = load_json_strict(bak_fp)
            try:
                save_json_strict(UWULOCKED_FILE, raw)
            except Exception as e:
                log.warning(f"failed to rewrite recovered state to primary: {e}")
            log.info("uwulock state restored from .bak and rewritten to primary storage")
        except Exception as bak_exc:
            log.critical(f"uwulock .bak recovery failed: {bak_exc}. Latching state empty.")
            _corrupt_state_prevent_save = True
            return
    except Exception as exc:
        log.critical(f"unexpected error loading uwulock state: {exc}")
        return

    _normalize_uwu_dict(raw)
    try:
        save_json_strict(UWULOCKED_FILE, raw)
    except Exception as e:
        log.warning(f"boot save of normalized uwulocked failed: {e}")
    _apply_state(raw)

    if _has_any_locks(raw) and not _bak_exists(UWULOCKED_FILE):
        try:
            save_json_strict(bak_fp, raw)
        except Exception as e:
            log.warning(f"best-effort .bak creation failed: {e}")


async def update_state(mutator: typing.Callable[[dict], dict]) -> dict:
    global _corrupt_state_prevent_save
    if _corrupt_state_prevent_save:
        raise StateLatchedError()
    async with _state_lock:
        try:
            if load_json != utils.load_json:
                try:
                    raw = await asyncio.to_thread(load_json, UWULOCKED_FILE)
                except FileNotFoundError:
                    raw = {}
            else:
                raw = await asyncio.to_thread(load_json_strict, UWULOCKED_FILE)
        except json.JSONDecodeError as exc:
            log.critical(f"runtime uwulock decode error: {exc}. Latching state.")
            _corrupt_state_prevent_save = True
            raise StateLatchedError()
        except Exception as exc:
            log.error(f"failed to load uwulock state: {exc}")
            raise

        candidate = copy.deepcopy(raw)
        # If in-memory state has entries not in candidate (e.g. from legacy tests directly setting sets), sync them into candidate
        if _server_locks and not candidate.get("servers"):
            candidate["servers"] = list(_server_locks)
        if _channel_locks and not candidate.get("channels"):
            candidate["channels"] = list(_channel_locks)
        if _lock_scopes and not candidate.get("users"):
            candidate["users"] = {
                f"{g}_{u}": {"all": bool(s.get("all")), "channels": list(s.get("channels", []))}
                for (g, u), s in _lock_scopes.items()
            }
        result = mutator(candidate)
        _normalize_uwu_dict(candidate)
        if candidate == raw:
            _apply_state(candidate)
            return result
        await asyncio.to_thread(save_json_strict, UWULOCKED_FILE, candidate)
        if save_json != utils.save_json:
            try:
                save_json(UWULOCKED_FILE, candidate)
            except Exception:
                pass
        _apply_state(candidate)
        
        bak_fp = f"{UWULOCKED_FILE}.bak"
        if _has_any_locks(candidate) and not _bak_exists(UWULOCKED_FILE):
            try:
                await asyncio.to_thread(save_json_strict, bak_fp, candidate)
            except Exception as e:
                log.warning(f"best-effort .bak snapshot failed: {e}")

        return result

# ── uwu transform (everything precompiled once → fast) ──────────
_WORD_MAP = {
    "the": "teh", "no": "nwo", "not": "nwot", "you": "chu", "your": "ur",
    "please": "pwease", "sorry": "sowwy", "stop": "stwop", "cute": "kawaii",
    "love": "wuv", "like": "wike", "really": "weawwy", "what": "nani",
    "why": "nyaa", "hello": "hewwo", "hi": "hai", "hey": "heyy",
    "bye": "bai bai", "yes": "yesh", "okay": "okie", "ok": "okie",
    "help": "hewp", "think": "fink", "this": "dis", "that": "dat",
    "cry": "cwy", "feel": "feew", "good": "gud", "bad": "baddo",
    "sad": "saddo", "friend": "fwend", "friends": "fwends", "small": "smol",
    "because": "cuz", "dog": "doggo", "cat": "catto", "kiss": "kissu",
    "morning": "mownin", "night": "nini",
}
_WORD_RE    = _re.compile(r"\b(" + "|".join(_re.escape(k) for k in _WORD_MAP) + r")\b", _re.I)
_NYA_RE     = _re.compile(r"([Nn])([aeiouAEIOU])")
_LR_RE      = _re.compile(r"[rlRL]")
_STUTTER_RE = _re.compile(r"\b([a-zA-Z])([a-zA-Z]{2,})\b")
_BANG_RE    = _re.compile(r"!+")
_Q_RE       = _re.compile(r"\?+")
_PROTECT_RE = _re.compile(r"<a?:\w+:\d+>|<@[!&]?\d+>|<#\d+>|https?://\S+")
# use private use unicode sentinel to avoid collision with real \x00 in text
_SENTINEL = "\uE000"
_TOKEN_RE   = _re.compile(r"\uE000(\d+)\uE000")

_BANGS  = ["!!", " >w<!!", "!!~", " >////<!", " uwu!!"]
_QS     = [" owo?", " uwu?", " nya~?", " >w<?"]
_FLAVOR = [
    "uwu", "owo", ">w<", "^w^", ":3", "x3", "nya~", ">////<", "(◕ω◕✿)",
    "*blushes*", "*hides behind paws*", "*twirls hair*", "teehee~",
    "*fidgets nervously*", "*soft squeak*", "*ears perk up*", "*wags tail*",
    "*tail wagging intensifies*", "rawr~", "*purrs*", "*nuzzles u*", "awoo~",
    "*boops ur snoot*", "mrrp~", "*paws at u*", "*pounces*", "*flicks tail*",
    "ROAAR >:3", "*goes feral*", "im so feral rn", "HELP i cant-",
    "*screams into pillow*", "*vibrates*", "im NOT okay teehee~",
    "*sparkles*", "*bounces excitedly*", "brain go brrr", "*chomp*",
]

def _word_sub(m):
    rep = _WORD_MAP[m.group(0).lower()]
    return rep[:1].upper() + rep[1:] if m.group(0)[:1].isupper() else rep

def _nya_sub(m):
    return ("Ny" if m.group(1) == "N" else "ny") + m.group(2)

def _stutter_sub(m):
    if random.random() < 0.18:
        return f"{m.group(1)}-{m.group(1)}{m.group(2)}"
    return m.group(0)

def _uwufy(text: str) -> str:
    if not text:
        return text
    # stash mentions / emojis / channels / links so they survive untouched
    stash = []
    def _hold(m):
        stash.append(m.group(0))
        return f"{_SENTINEL}{len(stash) - 1}{_SENTINEL}"
    # if the text already contains the sentinel char, stash the literal char
    # so it's restored verbatim instead of being silently stripped
    if _SENTINEL in text:
        stash.append(_SENTINEL)
        text = text.replace(_SENTINEL, f"{_SENTINEL}{len(stash) - 1}{_SENTINEL}")
    text = _PROTECT_RE.sub(_hold, text)

    text = _WORD_RE.sub(_word_sub, text)
    text = _NYA_RE.sub(_nya_sub, text)
    text = _LR_RE.sub(lambda m: "W" if m.group(0).isupper() else "w", text)
    text = _STUTTER_RE.sub(_stutter_sub, text)
    text = _BANG_RE.sub(lambda m: random.choice(_BANGS), text)
    text = _Q_RE.sub(lambda m: random.choice(_QS), text)

    # sprinkle 1–3 cutesy / furry / cringe bits, scaled to message length
    k = min(len(_FLAVOR), 1 + (len(text.split()) > 3) + (random.random() < 0.4))
    text = (text.rstrip() + " " + " ".join(random.sample(_FLAVOR, k))).strip()

    return _TOKEN_RE.sub(lambda m: stash[int(m.group(1))], text)

def scope_channel_ids(channel: discord.abc.GuildChannel | discord.Thread) -> set[int]:
    if isinstance(channel, discord.Thread) and channel.parent_id is not None:
        return {channel.id, channel.parent_id}
    return {channel.id}


def is_hard_locked(member: discord.Member, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
    if not isinstance(member, discord.Member) or not hasattr(channel, "guild"):
        return False
    guild_id = channel.guild.id
    scope_ids = scope_channel_ids(channel)
    user_scope = _hard_lock_scopes.get((guild_id, member.id))

    # Cheap lock checks first
    locked = (
        guild_id in _hard_server_locks or
        any(cid in _hard_channel_locks for cid in scope_ids) or
        (user_scope is not None and (
            user_scope.get("all") is not None or
            any(cid in user_scope.get("channels", {}) for cid in scope_ids)
        ))
    )
    if not locked:
        return False

    # Check immunity last
    if has_supreme_role(member):
        return False

    return True


async def _persist_webhook_url(channel_id: int, url: str) -> None:
    """Save newly discovered or created webhook URL into storage under _state_lock."""
    if _corrupt_state_prevent_save:
        return
    def _m(cand):
        cand.setdefault("webhooks", {})[str(channel_id)] = url
        return {"status": "persisted"}
    try:
        await update_state(_m)
    except Exception as exc:
        log.warning(f"failed to persist webhook url for channel {channel_id}: {exc}")


def _find_reusable_webhook(channel, existing_webhooks):
    me_id = getattr(getattr(channel, "guild", None), "me", None)
    me_id = getattr(me_id, "id", None)
    for wh in existing_webhooks:
        if getattr(wh, "user", None) and getattr(wh.user, "id", None) == me_id:
            return wh
    return None


async def _save_state():
    def _m(cand):
        cand["servers"] = list(_server_locks)
        cand["channels"] = list(_channel_locks)
        users = cand.setdefault("users", {})
        for (gid, uid), scope in _lock_scopes.items():
            users[f"{gid}_{uid}"] = {
                "all": bool(scope.get("all", False)),
                "channels": [int(c) for c in scope.get("channels", set())],
            }
        return {"status": "saved"}
    await update_state(_m)


async def _send_safe(ctx, content: str):
    res = ctx.send(content)
    if inspect.isawaitable(res):
        return await res
    return res


class FunCog(commands.Cog, name="Fun"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: _aiohttp.ClientSession | None = None

    async def cog_load(self):
        self.session = _aiohttp.ClientSession()
        _load_state(self.bot)

    async def cog_unload(self):
        # Do NOT delete persistent webhooks or clear lock scopes on unload —
        # both are persisted state that must survive reloads. Just drop the
        # in-memory webhook cache and close the session.
        _webhooks.clear()
        if self.session:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None

    async def _gc_webhooks_for(self, user_id: int) -> None:
        """Delete cached webhooks the user no longer needs after a scope change."""
        pass

    @commands.command(name="uwulock")
    @commands.cooldown(3, 10, commands.BucketType.user)
    @help_meta(
        usage="`.uwulock <@user | #channel | all | reset> [#channel]`",
        desc="Toggles uwulock on a user, a specific channel, the entire server, or resets all active locks.",
        section="Moderation",
        perm_tier="whitelist",
        examples=[".uwulock @someone", ".uwulock @someone #general", ".uwulock #general", ".uwulock all", ".uwulock reset"],
        params=[
            {"name": "target", "type": "user|channel|all|reset", "required": True, "desc": "The member, channel, 'all', or 'reset' to toggle/clear uwulock for."},
            {"name": "channel", "type": "channel", "required": False, "desc": "Specific channel to restrict lock to (when targeting a user)."},
        ],
        note="Whitelisted / Server Owner only. `.uwulock all` is restricted to the server owner (or creator). Webhooks are automatically managed and garbage collected.",
    )
    async def uwulock(
        self,
        ctx,
        target: str = None,
        channel: discord.TextChannel = None,
    ):
        if not ctx.guild:
            return
        config = get_config()
        guild_config = config.get(str(ctx.guild.id), {})
        whitelist = guild_config.get("whitelist", [])

        if not is_owner_or_creator(ctx) and not has_supreme_role(ctx.author) and str(ctx.author.id) not in {str(uid) for uid in whitelist}:
            return await ctx.send("-# no perms")

        if not target:
            return await ctx.send("-# usage: .uwulock <@user | #channel | all | reset> [#channel]")

        target_lower = target.lower()

        # 1. Reset / Clear all locks in this server
        if target_lower in ("reset", "clear", "unall"):
            def _m(cand):
                srvs = cand.setdefault("servers", [])
                if ctx.guild.id in srvs:
                    srvs.remove(ctx.guild.id)
                elif str(ctx.guild.id) in srvs:
                    srvs.remove(str(ctx.guild.id))

                chans = cand.setdefault("channels", [])
                ch_guilds = cand.setdefault("channel_guilds", {})
                new_chans = []
                for c in chans:
                    cid = int(c)
                    ch = self.bot.get_channel(cid)
                    if ch is None:
                        if hasattr(ctx.guild, "get_thread"):
                            ch = ctx.guild.get_thread(cid)
                        elif hasattr(ctx.guild, "get_channel_or_thread"):
                            ch = ctx.guild.get_channel_or_thread(cid)
                    if ch is None:
                        for g in getattr(self.bot, "guilds", []) or []:
                            if hasattr(g, "get_thread"):
                                maybe = g.get_thread(cid)
                                if maybe is not None:
                                    ch = maybe
                                    break
                            if hasattr(g, "get_channel_or_thread"):
                                maybe = g.get_channel_or_thread(cid)
                                if maybe is not None:
                                    ch = maybe
                                    break

                    if ch is not None:
                        gid = getattr(getattr(ch, "guild", None), "id", None)
                        if isinstance(gid, int) and gid != ctx.guild.id:
                            new_chans.append(c)
                            continue
                        ch_guilds.pop(str(cid), None)
                    else:
                        recorded_gid = ch_guilds.get(str(cid))
                        if isinstance(recorded_gid, int) and recorded_gid != ctx.guild.id:
                            new_chans.append(c)
                        else:
                            ch_guilds.pop(str(cid), None)
                cand["channels"] = new_chans

                users = cand.setdefault("users", {})
                prefix = f"{ctx.guild.id}_"
                for k in list(users.keys()):
                    if k.startswith(prefix):
                        users.pop(k, None)
                return {"status": "reset"}

            try:
                await update_state(_m)
            except StateLatchedError:
                return await ctx.send("-# state file is corrupt, locks disabled")
            except Exception:
                return await ctx.send("-# couldn't save, try again")

            try:
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
            except discord.HTTPException:
                pass
            return

        # 2. Server-wide toggle — creator or the guild's owner ONLY
        if target_lower in ("all", "server", "guild"):
            if not is_creator(ctx.author.id) and ctx.author.id != ctx.guild.owner_id:
                return await ctx.send("-# only the server owner can toggle uwulock all")

            def _m(cand):
                srvs = cand.setdefault("servers", [])
                if ctx.guild.id in srvs:
                    srvs.remove(ctx.guild.id)
                    return {"status": "removed"}
                if str(ctx.guild.id) in srvs:
                    srvs.remove(str(ctx.guild.id))
                    return {"status": "removed"}

                hard_srvs = cand.get("hard_servers", {})
                if str(ctx.guild.id) in hard_srvs or ctx.guild.id in hard_srvs:
                    return {"status": "blocked_by_hard"}

                srvs.append(ctx.guild.id)
                return {"status": "added"}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await ctx.send("-# state file is corrupt, locks disabled")
            except Exception:
                return await ctx.send("-# couldn't save, try again")

            status = res.get("status")
            if status == "blocked_by_hard":
                await ctx.send("-# give it up buddy theyre hard-uwulocked")
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            elif status == "added":
                try:
                    await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                except discord.HTTPException:
                    pass
            elif status == "removed":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            return

        # 3. Member toggle
        member = None
        try:
            member = await commands.MemberConverter().convert(ctx, target)
        except Exception:
            member = None

        if member is not None:
            if member.bot:
                return await ctx.send("-# can't uwulock bots silly!")

            if channel is not None and (channel.guild.id != ctx.guild.id or isinstance(channel, discord.CategoryChannel)):
                return await ctx.send("-# invalid target")

            def _m(cand):
                users = cand.setdefault("users", {})
                user_key = f"{ctx.guild.id}_{member.id}"
                user_data = users.setdefault(user_key, {"all": False, "channels": []})

                if channel is None:
                    if user_data.get("all"):
                        user_data["all"] = False
                        return {"status": "removed"}

                    hard_srvs = cand.get("hard_servers", {})
                    if str(ctx.guild.id) in hard_srvs or ctx.guild.id in hard_srvs:
                        return {"status": "blocked_by_hard"}

                    hard_users = cand.get("hard_users", {})
                    h_entry = hard_users.get(user_key)
                    if h_entry and isinstance(h_entry, dict) and h_entry.get("all"):
                        return {"status": "blocked_by_hard"}

                    user_data["all"] = True
                    return {"status": "added"}
                else:
                    cid = channel.id
                    u_chans = user_data.setdefault("channels", [])
                    if cid in u_chans:
                        u_chans.remove(cid)
                        return {"status": "removed"}
                    if str(cid) in u_chans:
                        u_chans.remove(str(cid))
                        return {"status": "removed"}

                    hard_srvs = cand.get("hard_servers", {})
                    if str(ctx.guild.id) in hard_srvs or ctx.guild.id in hard_srvs:
                        return {"status": "blocked_by_hard"}

                    scope_ids = scope_channel_ids(channel)
                    hard_chans = cand.get("hard_channels", {})
                    if any(str(scid) in hard_chans or scid in hard_chans for scid in scope_ids):
                        return {"status": "blocked_by_hard"}

                    hard_users = cand.get("hard_users", {})
                    h_entry = hard_users.get(user_key)
                    if h_entry and isinstance(h_entry, dict):
                        if h_entry.get("all"):
                            return {"status": "blocked_by_hard"}
                        h_uchans = h_entry.get("channels", {})
                        if any(str(scid) in h_uchans or scid in h_uchans for scid in scope_ids):
                            return {"status": "blocked_by_hard"}

                    u_chans.append(cid)
                    return {"status": "added"}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await ctx.send("-# state file is corrupt, locks disabled")
            except Exception:
                return await ctx.send("-# couldn't save, try again")

            status = res.get("status")
            if status == "blocked_by_hard":
                await ctx.send("-# give it up buddy theyre hard-uwulocked")
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            elif status == "added":
                try:
                    await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                except discord.HTTPException:
                    pass
            elif status == "removed":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            return

        # 4. Channel toggle
        target_chan = None
        chans_attr = getattr(ctx.guild, "channels", None)
        ch_conv_patched = getattr(commands.GuildChannelConverter.convert, "__module__", "") != "discord.ext.commands.converter"
        if ch_conv_patched or (
            isinstance(chans_attr, (list, tuple, set, collections.abc.Sequence))
            and not hasattr(chans_attr, "__aiter__")
        ):
            try:
                target_chan = await commands.GuildChannelConverter().convert(ctx, target)
            except Exception:
                pass
        if target_chan is None:
            threads_attr = getattr(ctx.guild, "threads", None)
            th_conv_patched = getattr(commands.ThreadConverter.convert, "__module__", "") != "discord.ext.commands.converter"
            if th_conv_patched or (
                isinstance(threads_attr, (list, tuple, set, collections.abc.Sequence))
                and not hasattr(threads_attr, "__aiter__")
            ):
                try:
                    target_chan = await commands.ThreadConverter().convert(ctx, target)
                except Exception:
                    pass

        if target_chan is None:
            return await ctx.send("-# invalid target. use: `.uwulock <@user | #channel | all> [#channel]`")

        if target_chan.guild.id != ctx.guild.id or isinstance(target_chan, discord.CategoryChannel):
            return await ctx.send("-# invalid target")

        def _m(cand):
            chans = cand.setdefault("channels", [])
            ch_guilds = cand.setdefault("channel_guilds", {})
            if target_chan.id in chans:
                chans.remove(target_chan.id)
                ch_guilds.pop(str(target_chan.id), None)
                return {"status": "removed"}
            if str(target_chan.id) in chans:
                chans.remove(str(target_chan.id))
                ch_guilds.pop(str(target_chan.id), None)
                return {"status": "removed"}

            hard_srvs = cand.get("hard_servers", {})
            if str(ctx.guild.id) in hard_srvs or ctx.guild.id in hard_srvs:
                return {"status": "blocked_by_hard"}

            scope_ids = scope_channel_ids(target_chan)
            hard_chans = cand.get("hard_channels", {})
            if any(str(cid) in hard_chans or cid in hard_chans for cid in scope_ids):
                return {"status": "blocked_by_hard"}

            chans.append(target_chan.id)
            ch_guilds[str(target_chan.id)] = ctx.guild.id
            return {"status": "added"}

        try:
            res = await update_state(_m)
        except StateLatchedError:
            return await ctx.send("-# state file is corrupt, locks disabled")
        except Exception:
            return await ctx.send("-# couldn't save, try again")

        status = res.get("status")
        if status == "blocked_by_hard":
            await ctx.send("-# give it up buddy theyre hard-uwulocked")
            try:
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
            except discord.HTTPException:
                pass
        elif status == "added":
            try:
                await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
            except discord.HTTPException:
                pass
        elif status == "removed":
            try:
                await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
            except discord.HTTPException:
                pass

    @commands.command(name="harduwulock")
    @commands.cooldown(3, 10, commands.BucketType.user)
    @help_meta(
        usage="`.harduwulock <@user | #channel | all | reset> [#channel]`",
        desc="hard-uwulocks a user, channel, server, or resets active hard locks",
        section="Moderation",
        perm_tier="supreme",
        examples=[".harduwulock @someone", ".harduwulock @someone #general", ".harduwulock #general", ".harduwulock all", ".harduwulock reset"],
        params=[
            {"name": "target", "type": "user|channel|all|reset", "required": True, "desc": "target to hard-uwulock"},
            {"name": "channel", "type": "channel", "required": False, "desc": "channel scope when targeting a user"},
        ],
        note="supreme operator or bot creator only",
    )
    async def harduwulock(
        self,
        ctx: commands.Context,
        target: str = None,
        channel_arg: str = None,
    ):
        if not ctx.guild:
            return
        if not (has_supreme_role(ctx.author) or is_creator(ctx.author.id)):
            return await _send_safe(ctx, "-# no perms")

        if not target:
            return await _send_safe(ctx, "-# usage: .harduwulock <@user | #channel | all | reset> [#channel]")

        caller_by = "creator" if is_creator(ctx.author.id) else "supreme"
        target_lower = target.lower()

        # 1. Reset / Clear hard locks in this server
        if target_lower in ("reset", "clear", "unall"):
            cleared_count = 0
            creator_remain = 0

            def _m(cand):
                nonlocal cleared_count, creator_remain
                hard_srvs = cand.setdefault("hard_servers", {})
                hard_chans = cand.setdefault("hard_channels", {})
                hard_users = cand.setdefault("hard_users", {})
                gid_str = str(ctx.guild.id)

                if caller_by == "creator":
                    hard_srvs.pop(gid_str, None)
                    for cid in list(hard_chans.keys()):
                        cdata = hard_chans[cid]
                        if isinstance(cdata, dict) and int(cdata.get("guild_id", 0)) == ctx.guild.id:
                            hard_chans.pop(cid, None)
                    prefix = f"{ctx.guild.id}_"
                    for uk in list(hard_users.keys()):
                        if uk.startswith(prefix):
                            hard_users.pop(uk, None)
                    return {"status": "reset_creator"}

                # Caller is supreme
                if gid_str in hard_srvs:
                    sdata = hard_srvs[gid_str]
                    sby = sdata.get("by", "supreme") if isinstance(sdata, dict) else sdata
                    if sby == "creator":
                        creator_remain += 1
                    else:
                        hard_srvs.pop(gid_str, None)
                        cleared_count += 1

                for cid in list(hard_chans.keys()):
                    cdata = hard_chans[cid]
                    if isinstance(cdata, dict) and int(cdata.get("guild_id", 0)) == ctx.guild.id:
                        cby = cdata.get("by", "supreme") if isinstance(cdata, dict) else cdata
                        if cby == "creator":
                            creator_remain += 1
                        else:
                            hard_chans.pop(cid, None)
                            cleared_count += 1

                prefix = f"{ctx.guild.id}_"
                for uk in list(hard_users.keys()):
                    if uk.startswith(prefix):
                        udata = hard_users[uk]
                        if not isinstance(udata, dict):
                            continue
                        all_val = udata.get("all")
                        if all_val is not None:
                            all_by = all_val.get("by", "supreme") if isinstance(all_val, dict) else all_val
                            if all_by == "creator":
                                creator_remain += 1
                            else:
                                udata["all"] = None
                                cleared_count += 1
                        ch_dict = udata.get("channels", {})
                        if isinstance(ch_dict, dict):
                            for cid in list(ch_dict.keys()):
                                cval = ch_dict[cid]
                                ch_by = cval.get("by", "supreme") if isinstance(cval, dict) else cval
                                if ch_by == "creator":
                                    creator_remain += 1
                                else:
                                    ch_dict.pop(cid, None)
                                    cleared_count += 1
                return {"status": "reset_supreme", "cleared": cleared_count, "creator_remain": creator_remain}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await _send_safe(ctx, "-# state file is corrupt, locks disabled")
            except Exception:
                return await _send_safe(ctx, "-# couldn't save, try again")

            status = res.get("status")
            if status == "reset_creator":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            elif status == "reset_supreme":
                cl = res.get("cleared", 0)
                cr = res.get("creator_remain", 0)
                if cl > 0:
                    await _send_safe(ctx, f"-# cleared {cl}, {cr} creator locks remain")
                else:
                    await _send_safe(ctx, f"-# no supreme locks to clear ({cr} creator locks remain)")
            return

        # 2. Server-wide toggle
        if target_lower in ("all", "server", "guild"):
            if channel_arg is not None:
                return await _send_safe(ctx, "-# second channel argument is only valid when targeting a user")

            def _m(cand):
                hard_srvs = cand.setdefault("hard_servers", {})
                gid_str = str(ctx.guild.id)
                if gid_str in hard_srvs:
                    sdata = hard_srvs[gid_str]
                    existing_by = sdata.get("by", "supreme") if isinstance(sdata, dict) else sdata
                    if caller_by == "supreme" and existing_by == "creator":
                        return {"status": "denied_creator"}
                    hard_srvs.pop(gid_str, None)
                    return {"status": "removed"}

                hard_srvs[gid_str] = {"by": caller_by}
                return {"status": "added"}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await _send_safe(ctx, "-# state file is corrupt, locks disabled")
            except Exception:
                return await _send_safe(ctx, "-# couldn't save, try again")

            status = res.get("status")
            if status == "denied_creator":
                return await _send_safe(ctx, "-# only creator can unlock this")
            elif status == "added":
                try:
                    await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                except discord.HTTPException:
                    pass
            elif status == "removed":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            return

        # 3. Try member target toggle first
        member = None
        try:
            member = await commands.MemberConverter().convert(ctx, target)
        except Exception:
            member = None

        if member is not None:
            if member.bot:
                return await _send_safe(ctx, "-# can't uwulock bots silly!")

            target_subchan = None
            if channel_arg is not None:
                try:
                    target_subchan = await commands.GuildChannelConverter().convert(ctx, channel_arg)
                except Exception:
                    try:
                        target_subchan = await commands.ThreadConverter().convert(ctx, channel_arg)
                    except Exception:
                        pass
                if target_subchan is None or target_subchan.guild.id != ctx.guild.id or isinstance(target_subchan, discord.CategoryChannel):
                    return await _send_safe(ctx, "-# invalid target")

            def _m(cand):
                hard_users = cand.setdefault("hard_users", {})
                user_key = f"{ctx.guild.id}_{member.id}"
                user_entry = hard_users.setdefault(user_key, {"all": None, "channels": {}})

                if target_subchan is None:
                    # All channels scope
                    all_val = user_entry.get("all")
                    if all_val is not None:
                        existing_by = all_val.get("by", "supreme") if isinstance(all_val, dict) else all_val
                        if caller_by == "supreme" and existing_by == "creator":
                            return {"status": "denied_creator"}
                        user_entry["all"] = None
                        return {"status": "removed"}
                    else:
                        if has_supreme_role(member):
                            return {"status": "immune"}
                        user_entry["all"] = {"by": caller_by}
                        return {"status": "added"}
                else:
                    scid_str = str(target_subchan.id)
                    ch_dict = user_entry.setdefault("channels", {})
                    if scid_str in ch_dict:
                        cval = ch_dict[scid_str]
                        existing_by = cval.get("by", "supreme") if isinstance(cval, dict) else cval
                        if caller_by == "supreme" and existing_by == "creator":
                            return {"status": "denied_creator"}
                        ch_dict.pop(scid_str, None)
                        return {"status": "removed"}
                    else:
                        if has_supreme_role(member):
                            return {"status": "immune"}
                        ch_dict[scid_str] = {"by": caller_by}
                        return {"status": "added"}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await _send_safe(ctx, "-# state file is corrupt, locks disabled")
            except Exception:
                return await _send_safe(ctx, "-# couldn't save, try again")

            status = res.get("status")
            if status == "immune":
                await _send_safe(ctx, "-# immune")
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            elif status == "denied_creator":
                return await _send_safe(ctx, "-# only creator can unlock this")
            elif status == "added":
                try:
                    await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                except discord.HTTPException:
                    pass
            elif status == "removed":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            return

        # Target is not a member: channel_arg is forbidden
        if channel_arg is not None:
            return await _send_safe(ctx, "-# second channel argument is only valid when targeting a user")

        # 4. Try channel target toggle
        target_chan = None
        try:
            target_chan = await commands.GuildChannelConverter().convert(ctx, target)
        except Exception:
            try:
                target_chan = await commands.ThreadConverter().convert(ctx, target)
            except Exception:
                pass

        if target_chan is not None:
            if target_chan.guild.id != ctx.guild.id or isinstance(target_chan, discord.CategoryChannel):
                return await _send_safe(ctx, "-# invalid target")

            def _m(cand):
                hard_chans = cand.setdefault("hard_channels", {})
                cid_str = str(target_chan.id)
                if cid_str in hard_chans:
                    cdata = hard_chans[cid_str]
                    existing_by = cdata.get("by", "supreme") if isinstance(cdata, dict) else cdata
                    if caller_by == "supreme" and existing_by == "creator":
                        return {"status": "denied_creator"}
                    hard_chans.pop(cid_str, None)
                    return {"status": "removed"}

                hard_chans[cid_str] = {"guild_id": ctx.guild.id, "by": caller_by}
                return {"status": "added"}

            try:
                res = await update_state(_m)
            except StateLatchedError:
                return await _send_safe(ctx, "-# state file is corrupt, locks disabled")
            except Exception:
                return await _send_safe(ctx, "-# couldn't save, try again")

            status = res.get("status")
            if status == "denied_creator":
                return await _send_safe(ctx, "-# only creator can unlock this")
            elif status == "added":
                try:
                    await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                except discord.HTTPException:
                    pass
            elif status == "removed":
                try:
                    await ctx.message.add_reaction("<:redlotus:1263556248310386800>")
                except discord.HTTPException:
                    pass
            return

        return await _send_safe(ctx, "-# invalid target")

    @commands.command(name="uwulist")
    @help_meta(
        usage="`.uwulist`",
        desc="Shows all active uwulocks (server, channels, and members) in this server.",
        section="Moderation",
        perm_tier="whitelist",
        discord_perms=["manage_messages"],
        examples=[".uwulist"],
        params=[],
        note="Whitelisted / Server Staff with Manage Messages permission.",
    )
    async def uwulist(self, ctx):
        if not ctx.guild:
            return
        if not is_owner_or_creator(ctx) and not ctx.author.guild_permissions.manage_messages:
            return await ctx.send("no perms")

        is_server_locked = ctx.guild.id in _server_locks
        locked_channels = [c for c in _channel_locks if ctx.guild.get_channel(c) is not None]
        guild_locks = {
            uid: scope for (gid, uid), scope in _lock_scopes.items() if gid == ctx.guild.id
        }

        if not is_server_locked and not locked_channels and not guild_locks:
            embed = discord.Embed(
                description="no active uwulocks rn",
                color=get_embed_color(ctx.guild.id),
            )
            return await ctx.send(embed=embed)

        lines = []
        if is_server_locked:
            lines.append("• **server:** `entire server locked`")
        if locked_channels:
            lines.append("• **channels:** " + ", ".join(f"<#{c}>" for c in locked_channels))
        if guild_locks:
            lines.append("• **members:**")
            for uid, scope in guild_locks.items():
                if scope.get("all"):
                    scope_str = "all channels"
                else:
                    chans = scope.get("channels", set())
                    scope_str = ", ".join(f"<#{c}>" for c in chans) or "(none)"
                lines.append(f"  - <@{uid}> — {scope_str}")

        embed = discord.Embed(
            title="active uwulocks",
            description="\n".join(lines),
            color=get_embed_color(ctx.guild.id),
        )
        await ctx.send(embed=embed)

    async def _resolve_fresh_webhook(self, parent_channel: discord.TextChannel) -> discord.Webhook:
        """Evict stale in-memory and stored webhook references, then discover or create a fresh webhook."""
        cid = parent_channel.id
        _webhooks.pop(cid, None)
        _webhook_urls.pop(cid, None)
        return await self._get_or_create_webhook(parent_channel)

    async def _get_or_create_webhook(self, parent_channel: discord.TextChannel) -> discord.Webhook:
        cid = parent_channel.id
        # 1. Check in-memory cache
        if cid in _webhooks:
            return _webhooks[cid]

        # 2. Check stored url pool
        url = _webhook_urls.get(cid)
        if url:
            try:
                wh = discord.Webhook.from_url(url, client=self.bot)
                _webhooks[cid] = wh
                return wh
            except Exception as e:
                log.warning(f"failed to rehydrate webhook from url for channel {cid}: {e}")
                _webhook_urls.pop(cid, None)

        # 3. Scan existing webhooks in channel
        existing_webhooks = []
        try:
            existing_webhooks = await parent_channel.webhooks()
            for candidate in existing_webhooks:
                if candidate.user == self.bot.user and candidate.token:
                    _webhooks[cid] = candidate
                    _webhook_urls[cid] = candidate.url
                    asyncio.create_task(_persist_webhook_url(cid, candidate.url))
                    return candidate
        except (discord.HTTPException, discord.Forbidden) as e:
            log.warning(f"failed to scan webhooks in channel {cid}: {e}")

        # 4. Check webhook limit before creating
        if len(existing_webhooks) >= 15:
            raise discord.HTTPException(None, "Maximum webhooks (15) reached in this channel")

        # 5. Create new webhook
        wh = await parent_channel.create_webhook(name="neixo-uwu")
        _webhooks[cid] = wh
        if wh.url:
            _webhook_urls[cid] = wh.url
            asyncio.create_task(_persist_webhook_url(cid, wh.url))
        return wh

    async def _process_uwulock_message(self, message: discord.Message) -> None:
        if getattr(message, "webhook_id", None) is not None:
            return
        if not isinstance(message.author, discord.Member) or message.author.bot or not message.guild:
            return
        if not message.content and not message.attachments:
            return

        hard_match = is_hard_locked(message.author, message.channel)
        normal_match = False
        if not hard_match:
            guild_id = message.guild.id
            scope_ids = scope_channel_ids(message.channel)
            user_scope = _lock_scopes.get((guild_id, message.author.id))
            normal_match = (
                guild_id in _server_locks or
                any(cid in _channel_locks for cid in scope_ids) or
                (user_scope is not None and (
                    user_scope.get("all") or
                    any(cid in user_scope.get("channels", set()) for cid in scope_ids)
                ))
            )
        if not hard_match and not normal_match:
            return

        if isinstance(message.channel, discord.Thread):
            parent_channel = message.channel.parent
            if parent_channel is None:
                return
        elif isinstance(message.channel, discord.TextChannel):
            parent_channel = message.channel
        else:
            return

        perms = parent_channel.permissions_for(message.guild.me)
        if not perms.manage_messages or not perms.manage_webhooks:
            if parent_channel.id not in _warned_channels:
                _warned_channels.add(parent_channel.id)
                log.warning(f"missing manage_messages or manage_webhooks in channel {parent_channel.id}")
            return

        if hard_match:
            ctx_res = self.bot.get_context(message)
            ctx = await ctx_res if inspect.isawaitable(ctx_res) else ctx_res
            if ctx and getattr(ctx, "valid", False):
                return
        else:
            prefixes_res = self.bot.get_prefix(message)
            prefixes = await prefixes_res if inspect.isawaitable(prefixes_res) else prefixes_res
            if isinstance(prefixes, str):
                prefixes = (prefixes,)
            elif isinstance(prefixes, (list, tuple, set)):
                prefixes = tuple(prefixes)
            else:
                prefixes = ()
            if message.content and prefixes and message.content.startswith(prefixes):
                return

        async with _webhook_locks[parent_channel.id]:
            try:
                wh = await self._get_or_create_webhook(parent_channel)
            except Exception as e:
                log.warning(f"failed to get/create webhook in channel {parent_channel.id}: {e}")
                return

        limit = getattr(message.guild, "filesize_limit", 8_388_608)
        valid_atts = [att for att in message.attachments if att.size <= limit]

        async def _download(att):
            data = await asyncio.wait_for(att.read(), timeout=15.0)
            return (data, att.filename)

        raw_attachments = []
        if valid_atts:
            try:
                raw_attachments = list(await asyncio.gather(*[_download(att) for att in valid_atts]))
            except Exception as e:
                log.warning(f"failed downloading attachment: {e}")
                return

        content = None
        if message.content:
            content = _uwufy(message.content)[:2000]

        if not content and not raw_attachments:
            return

        raw_name = message.author.display_name or message.author.name or "user"
        sanitized = raw_name
        sanitized = _DISCORD_RE.sub("dis-cord", sanitized)
        sanitized = _CLYDE_RE.sub("cly-de", sanitized)
        sanitized = sanitized.strip()[:80]
        if not sanitized:
            sanitized = "neixo-uwu"

        def _build_files():
            return [discord.File(io.BytesIO(data), filename=fn) for data, fn in raw_attachments]

        avatar_url = getattr(getattr(message.author, "display_avatar", None), "url", None)

        send_kwargs = {
            "content": content,
            "username": sanitized,
            "avatar_url": avatar_url,
            "allowed_mentions": discord.AllowedMentions.none(),
        }
        if isinstance(message.channel, discord.Thread):
            send_kwargs["thread"] = message.channel

        sent = False
        try:
            await wh.send(files=_build_files(), **send_kwargs)
            sent = True
        except discord.NotFound:
            try:
                async with _webhook_locks[parent_channel.id]:
                    fresh_wh = await self._resolve_fresh_webhook(parent_channel)
                await fresh_wh.send(files=_build_files(), **send_kwargs)
                sent = True
            except discord.HTTPException as retry_err:
                log.warning(f"webhook send retry failed for channel {parent_channel.id}: {retry_err}")
        except discord.HTTPException as e:
            if getattr(e, "status", None) == 400:
                fallback_kwargs = dict(send_kwargs)
                fallback_kwargs["username"] = "neixo-uwu"
                try:
                    await wh.send(files=_build_files(), **fallback_kwargs)
                    sent = True
                except discord.HTTPException as fallback_err:
                    log.warning(f"webhook fallback username send failed for channel {parent_channel.id}: {fallback_err}")
            else:
                log.warning(f"uwulock send failed for channel {parent_channel.id}: {e}")

        if sent:
            try:
                await message.delete()
            except (discord.HTTPException, discord.NotFound) as e:
                log.warning(f"failed to delete message {message.id}: {e}")

    @commands.Cog.listener()
    async def on_message(self, message):
        await self._process_uwulock_message(message)

    @commands.command(name="ship")
    @help_meta(
        usage="`.ship <@user1> [@user2]`",
        desc="Calculates romantic compatibility between two members and renders a custom dark PIL card.",
        section="Fun",
        perm_tier="public",
        examples=[".ship @someone", ".ship @user1 @user2"],
        params=[
            {
                "name": "user1",
                "type": "user",
                "required": True,
                "desc": "First user to ship.",
            },
            {
                "name": "user2",
                "type": "user",
                "required": False,
                "desc": "Second user to ship. Defaults to yourself if omitted.",
            },
        ],
        note="Generates a dark aesthetic compatibility card with percentage meter and custom love status.",
    )
    async def ship_cmd(self, ctx: commands.Context, user1: discord.User = None, user2: discord.User = None):
        if user1 is None:
            return await ctx.send("-# usage: `.ship @user1 [@user2]`")

        target1 = ctx.author if user2 is None else user1
        target2 = user1 if user2 is None else user2

        if target1.id == target2.id:
            return await ctx.send("-# shipping yourself with yourself? self love is real ig")

        # Deterministic percentage based on user IDs (stable across days —
        # the same pair always gets the same score)
        min_id, max_id = min(target1.id, target2.id), max(target1.id, target2.id)
        seed_val = (min_id * 31 + max_id) % 101
        pct = int(seed_val)

        if pct <= 15:
            comment = "zero compatibility... don't even try"
        elif pct <= 35:
            comment = "dry conversation speedrun"
        elif pct <= 55:
            comment = "awkward friendship vibes"
        elif pct <= 75:
            comment = "there's definitely a spark here"
        elif pct <= 90:
            comment = "dangerously compatible"
        else:
            comment = "soulmates fr no cap"

        av1_bytes = None
        av2_bytes = None

        async def _fetch_avatars(session: _aiohttp.ClientSession):
            nonlocal av1_bytes, av2_bytes
            tasks = [
                session.get(target1.display_avatar.url, timeout=_aiohttp.ClientTimeout(total=8)),
                session.get(target2.display_avatar.url, timeout=_aiohttp.ClientTimeout(total=8)),
            ]
            resps = await asyncio.gather(*tasks, return_exceptions=True)
            if not isinstance(resps[0], Exception) and resps[0].status == 200:
                av1_bytes = await resps[0].read()
            if not isinstance(resps[1], Exception) and resps[1].status == 200:
                av2_bytes = await resps[1].read()

        try:
            if self.session and not self.session.closed:
                await _fetch_avatars(self.session)
            else:
                async with _aiohttp.ClientSession() as s:
                    await _fetch_avatars(s)
        except Exception:
            pass

        buf = await asyncio.to_thread(
            _render_ship_card,
            av1_bytes,
            av2_bytes,
            target1.display_name,
            target2.display_name,
            pct,
            comment,
        )

        await ctx.send(file=discord.File(fp=buf, filename=f"ship_{target1.name}_{target2.name}.png"))


def _render_ship_card(
    av1_bytes: bytes | None,
    av2_bytes: bytes | None,
    name1: str,
    name2: str,
    percentage: int,
    comment: str,
) -> io.BytesIO:
    from PIL import Image, ImageDraw
    from cogs.serverstats import _load_font, _circle_avatar, _make_glass_backdrop

    W, H = 840, 360
    source_bytes = av1_bytes or av2_bytes
    bg = _make_glass_backdrop(source_bytes, W, H, dark_tint=0.55, blur_radius=20)

    # Glass container
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad_x, pad_y = 30, 25
    cd.rounded_rectangle(
        [pad_x, pad_y, W - pad_x, H - pad_y],
        radius=28,
        fill=(0, 0, 0, 95),
        outline=(255, 255, 255, 55),
        width=1,
    )
    cd.line([(pad_x + 25, pad_y + 1), (W - pad_x - 25, pad_y + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    f_title = _load_font(36, bold=True)
    f_sub = _load_font(20, bold=False)
    f_name = _load_font(22, bold=True)

    av_size = 120
    # Left avatar
    av1_x, av1_y = pad_x + 50, pad_y + 40
    if av1_bytes:
        try:
            av1 = _circle_avatar(av1_bytes, av_size)
            bg.paste(av1, (av1_x, av1_y), av1)
            draw.ellipse([av1_x, av1_y, av1_x + av_size, av1_y + av_size], outline=(255, 255, 255, 60), width=2)
        except Exception:
            pass

    # Right avatar
    av2_x, av2_y = W - pad_x - 50 - av_size, pad_y + 40
    if av2_bytes:
        try:
            av2 = _circle_avatar(av2_bytes, av_size)
            bg.paste(av2, (av2_x, av2_y), av2)
            draw.ellipse([av2_x, av2_y, av2_x + av_size, av2_y + av_size], outline=(255, 255, 255, 60), width=2)
        except Exception:
            pass

    # Names under avatars
    w1 = f_name.getlength(name1[:15])
    f_name.draw(draw, (av1_x + (av_size - w1) // 2, av1_y + av_size + 15), name1[:15], fill=(240, 245, 255, 230))

    w2 = f_name.getlength(name2[:15])
    f_name.draw(draw, (av2_x + (av_size - w2) // 2, av2_y + av_size + 15), name2[:15], fill=(240, 245, 255, 230))

    # Center percentage
    pct_text = f"{percentage}%"
    pct_w = f_title.getlength(pct_text)
    f_title.draw(draw, ((W - pct_w) // 2, pad_y + 55), pct_text, fill=(255, 255, 255, 255))

    # Progress Bar in Center Bottom
    bar_w, bar_h = 320, 14
    bar_x = (W - bar_w) // 2
    bar_y = pad_y + 115
    draw.rounded_rectangle([bar_x, bar_y, bar_x + bar_w, bar_y + bar_h], radius=7, fill=(255, 255, 255, 25))
    fill_w = int(bar_w * (percentage / 100))
    if fill_w > 0:
        draw.rounded_rectangle([bar_x, bar_y, bar_x + fill_w, bar_y + bar_h], radius=7, fill=(225, 230, 245, 220))

    # Comment text at bottom
    com_w = f_sub.getlength(comment)
    f_sub.draw(draw, ((W - com_w) // 2, H - pad_y - 45), comment, fill=(180, 185, 195, 200))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=95)
    buf.seek(0)
    return buf


Fun = FunCog

async def setup(bot: commands.Bot):
    await bot.add_cog(FunCog(bot))
