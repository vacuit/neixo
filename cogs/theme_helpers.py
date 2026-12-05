from __future__ import annotations

import ipaddress
import logging
from urllib.parse import urljoin, urlparse

import aiohttp
import discord
from discord.ext import commands

from neixoconfig import Neixocolor, Neixoemojis
from utils import get_embed_color, is_owner_or_creator

log = logging.getLogger(__name__)

_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
_BLOCKED_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    check_ip = getattr(ip, "ipv4_mapped", None) or ip
    if any(check_ip in net for net in _BLOCKED_NETWORKS):
        return True
    return not check_ip.is_global


def _is_safe_url(url: str) -> bool:
    """Sync SSRF safety check: fails closed on invalid schemes, blocked/non-global IPs, or DNS errors."""
    import socket

    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        hostname = parsed.hostname
        if not hostname:
            return False
        # Fast path: if hostname is literal IP, check directly without DNS
        # Supports hex like 0x7f.0.0.1 and octal via manual parse
        def _parse_ip_literal(host: str):
            # Try standard ip_address first
            try:
                return ipaddress.ip_address(host)
            except ValueError:
                pass
            # Handle mixed hex/octal dotted quad like 0x7f.0.0.1 or 0177.0.0.1
            parts = host.split(".")
            if 1 <= len(parts) <= 4:
                try:
                    nums = []
                    for p in parts:
                        p = p.strip().lower()
                        if p.startswith("0x"):
                            nums.append(int(p, 16))
                        elif p.startswith("0") and len(p) > 1 and p.isdigit():
                            nums.append(int(p, 8))
                        elif p.isdigit():
                            nums.append(int(p, 10))
                        else:
                            return None
                    # Reconstruct as dotted if 4 parts, or as int if fewer
                    if len(nums) == 4 and all(0 <= n <= 255 for n in nums):
                        return ipaddress.ip_address(".".join(str(n) for n in nums))
                    if len(nums) == 1 and 0 <= nums[0] <= 0xFFFFFFFF:
                        return ipaddress.ip_address(nums[0])
                except Exception:
                    return None
            return None

        literal = _parse_ip_literal(hostname)
        if literal is not None:
            return not _is_blocked_ip(literal)
        try:
            addr_infos = socket.getaddrinfo(hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
        except socket.gaierror as e:
            log.debug(f"_is_safe_url DNS failure for {hostname}: {e} — blocking")
            return False
        if not addr_infos:
            return False
        resolved_any = False
        for _, _, _, _, sockaddr in addr_infos:
            try:
                ip = ipaddress.ip_address(sockaddr[0])
            except ValueError:
                continue
            resolved_any = True
            if _is_blocked_ip(ip):
                return False
        return resolved_any
    except Exception as e:
        log.debug(f"_is_safe_url check failed for {url}: {e} — blocking")
        return False


async def _is_safe_url_async(url: str) -> bool:
    """Async wrapper that offloads DNS to thread to avoid blocking event loop."""
    import asyncio
    return await asyncio.to_thread(_is_safe_url, url)

# ── Shared aiohttp session ───────────────────────────────────────

_http_session: aiohttp.ClientSession | None = None

async def _get_http_session() -> aiohttp.ClientSession:
    global _http_session
    if _http_session is None:
        timeout = aiohttp.ClientTimeout(total=15, connect=10, sock_read=10)
        connector = aiohttp.TCPConnector(limit=20, limit_per_host=5, ttl_dns_cache=300)
        _http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)
    return _http_session

async def _close_http_session():
    global _http_session
    if _http_session is not None:
        await _http_session.close()
        _http_session = None

# ── Smart Slot Resolver ──────────────────────────────────────────

def _resolve_role_slot(
    guild: discord.Guild | None,
    role_map: dict[str, int | str],
    raw_args: str | None
) -> tuple[str | None, discord.Role | None, str]:
    """
    Intelligently resolves slot from user input.
    Supports:
      1. 1-based numeric index: '1', '1 true dragon', '#1 true dragon'
      2. Role mention or ID: '<@&12345> true dragon', '123456789'
      3. Multi-word slot names: 'co owner true dragon', 'head of security Chief'
      4. Case-insensitive & normalized names: 'owner', 'Owner', 'OWNER'
    Returns:
      (slot_name, role_object, remaining_arguments)
    """
    import re
    if not raw_args or not role_map:
        return None, None, ""

    raw = raw_args.strip()
    slots = list(role_map.keys())

    # Pre-check exact slot name before numeric — prevents "2 factor" being misread as index 2
    low_raw = raw.lower()
    for s_name in sorted(slots, key=lambda s: len(s), reverse=True):
        s_low = s_name.lower()
        if low_raw == s_low or low_raw.startswith(s_low + " ") or low_raw.startswith(s_low + ":") or low_raw.startswith(s_low + "-"):
            role = guild.get_role(int(role_map[s_name])) if guild else None
            rest = raw[len(s_name):].lstrip(" :-").strip()
            return s_name, role, rest

    # 1. 1-based index (e.g. "1", "1 true dragon", "#1 true dragon", "1. true dragon")
    # Guard: require delimiter after digits or standalone number — avoids "2 factor" where 2 is part of slot name
    match_num = re.match(r"^#?(\d+)(?:[.:\-]\s*|\s+)(.*)$", raw) or re.match(r"^#?(\d+)$", raw)
    if match_num:
        idx = int(match_num.group(1))
        if 1 <= idx <= len(slots):
            slot_name = slots[idx - 1]
            rid = int(role_map[slot_name])
            role = guild.get_role(rid) if guild else None
            rest = match_num.group(2).strip() if match_num.lastindex and match_num.lastindex >= 2 else ""
            # Additional guard: if raw could be a slot starting with digits, ensure the supposed slot's name isn't prefix of raw
            # Since we already checked exact slot prefix above, this is now safe
            return slot_name, role, rest

    # 2. Role mention or ID (e.g. "<@&12345> true dragon")
    match_mention = re.match(r"^<@&?(\d+)>\s*(.*)$", raw)
    if match_mention:
        rid = int(match_mention.group(1))
        rest = match_mention.group(2).strip()
        for s_name, s_rid in role_map.items():
            if int(s_rid) == rid:
                role = guild.get_role(rid) if guild else None
                return s_name, role, rest

    # 3. Multi-word and exact name matching (longest match first)
    low_raw = raw.lower()
    for s_name in sorted(slots, key=lambda s: len(s), reverse=True):
        s_low = s_name.lower()
        if low_raw == s_low:
            role = guild.get_role(int(role_map[s_name])) if guild else None
            return s_name, role, ""
        elif low_raw.startswith(s_low + " ") or low_raw.startswith(s_low + ":") or low_raw.startswith(s_low + "-"):
            role = guild.get_role(int(role_map[s_name])) if guild else None
            rest = raw[len(s_name):].lstrip(" :-").strip()
            return s_name, role, rest

    # 4. Normalized matching (ignoring punctuation/spaces, e.g. "coowner" -> "co owner")
    first_token = raw.split()[0] if raw.split() else ""
    norm_first = re.sub(r"[^a-zA-Z0-9]", "", first_token).lower()
    for s_name in slots:
        norm_slot = re.sub(r"[^a-zA-Z0-9]", "", s_name).lower()
        if norm_slot and norm_slot == norm_first:
            role = guild.get_role(int(role_map[s_name])) if guild else None
            rest = " ".join(raw.split()[1:]).strip()
            return s_name, role, rest

    return None, None, raw

# ── Permission check ──────────────────────────────────────────────

def _is_theme_admin():
    async def predicate(ctx: commands.Context) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        await _safe_react(ctx, "<:redlotus:1263556248310386800>")
        return False
    return commands.check(predicate)

async def _safe_react(msg_or_ctx, emoji: str = "<:pinklotus:1263556545686405170>"):
    """Safely adds a reaction; logs permission errors instead of silently swallowing."""
    try:
        msg = msg_or_ctx.message if hasattr(msg_or_ctx, "message") else msg_or_ctx
        if msg:
            await msg.add_reaction(emoji)
    except discord.Forbidden as e:
        log.warning(f"_safe_react forbidden (missing Add Reactions): {e}")
    except discord.HTTPException as e:
        log.debug(f"_safe_react HTTP error: {e}")
    except Exception as e:
        log.debug(f"_safe_react unexpected error: {e}")

# ── Embed helpers ────────────────────────────────────────────────

def _embed(ctx, title: str, description: str = "", color=None) -> discord.Embed:
    c = color or (get_embed_color(ctx.guild.id) if (ctx and getattr(ctx, "guild", None)) else 0x000000)
    return discord.Embed(title=title, description=description, color=c)

def _ok_embed(desc: str, guild_id: int | None = None) -> discord.Embed:
    c = get_embed_color(guild_id) if guild_id is not None else 0x000000
    return discord.Embed(
        description=f"-# {Neixoemojis.get('check')} | {desc}",
        color=c,
    )

def _err_embed(desc: str, guild_id: int | None = None) -> discord.Embed:
    c = get_embed_color(guild_id) if guild_id is not None else 0x000000
    return discord.Embed(
        description=f"-# {Neixoemojis.get('error')} | {desc}",
        color=c,
    )

# ── Icon resolver ────────────────────────────────────────────────

async def safe_fetch_bytes(url: str, *, max_bytes: int = _MAX_DOWNLOAD_BYTES, max_redirects: int = 5) -> bytes:
    """Download HTTPS resource with per-hop SSRF validation and bounded streaming."""
    current_url = url
    s = await _get_http_session()
    timeout = aiohttp.ClientTimeout(total=15, connect=10, sock_read=10)
    for _ in range(max_redirects + 1):
        parsed = urlparse(current_url)
        if parsed.scheme != "https":
            raise RuntimeError("blocked: only https URLs are allowed")
        if not await _is_safe_url_async(current_url):
            raise RuntimeError("blocked: URL resolves to a private/reserved network")
        async with s.get(current_url, timeout=timeout, allow_redirects=False) as r:
            if r.status in (301, 302, 303, 307, 308):
                loc = r.headers.get("Location")
                if not loc:
                    raise RuntimeError(f"download failed: redirect HTTP {r.status} missing Location")
                current_url = urljoin(current_url, loc)
                continue
            if r.status != 200:
                raise RuntimeError(f"download failed: HTTP {r.status}")
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > max_bytes:
                raise RuntimeError(f"file too large ({cl} bytes, max {max_bytes})")
            buf = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise RuntimeError(f"file too large ({len(buf)} bytes, max {max_bytes})")
            return bytes(buf)
    raise RuntimeError("download failed: too many redirects")


async def _resolve_icon_bytes(ctx: commands.Context, source: str | None) -> bytes | None:
    # Handle reply reference attachment first
    if ctx.message.reference and ctx.message.reference.resolved:
        ref = ctx.message.reference.resolved
        if hasattr(ref, "attachments") and ref.attachments:
            att = ref.attachments[0]
            if att.size and att.size > _MAX_DOWNLOAD_BYTES:
                raise RuntimeError(f"file too large ({att.size} bytes, max {_MAX_DOWNLOAD_BYTES})")
            data = await att.read()
            if len(data) > _MAX_DOWNLOAD_BYTES:
                raise RuntimeError(f"file too large ({len(data)} bytes, max {_MAX_DOWNLOAD_BYTES})")
            return data
    if ctx.message.attachments:
        att = ctx.message.attachments[0]
        if att.size and att.size > _MAX_DOWNLOAD_BYTES:
            raise RuntimeError(f"file too large ({att.size} bytes, max {_MAX_DOWNLOAD_BYTES})")
        data = await att.read()
        if len(data) > _MAX_DOWNLOAD_BYTES:
            raise RuntimeError(f"file too large ({len(data)} bytes, max {_MAX_DOWNLOAD_BYTES})")
        return data
    if source and source.startswith(("http://", "https://")):
        return await safe_fetch_bytes(source, max_bytes=_MAX_DOWNLOAD_BYTES)
    return None

# ── Progress helpers ─────────────────────────────────────────────

def _progress_bar(done: int, total: int, width: int = 10) -> str:
    filled = int(width * done / max(total, 1))
    return "█" * filled + "░" * (width - filled)

async def _edit_progress(
    msg: discord.Message,
    done: int,
    total: int,
    label: str,
    freq: int = 10,
) -> None:
    if done != total and (done % freq) != 0:
        return
    bar = _progress_bar(done, total)
    try:
        await msg.edit(content=f"-# `{bar}` {done}/{total} — {label}")
    except discord.HTTPException:
        log.debug(
            "progress edit failed (done=%s total=%s label=%r)",
            done,
            total,
            label,
            exc_info=True,
        )
