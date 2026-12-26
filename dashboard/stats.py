# dashboard/stats.py
import asyncio
import logging
import resource
import sys
from datetime import datetime, timezone
from urllib.parse import urlparse

from utils import load_json

log = logging.getLogger(__name__)


def rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def _safe_artwork_url(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    if parsed.scheme not in ("https", "http"):
        return None
    return url


def lavalink_nodes() -> list[dict]:
    """Best-effort snapshot of wavelink nodes; never raises."""
    try:
        wavelink_mod = sys.modules.get("wavelink")
        if wavelink_mod is None:
            return []

        out = []
        for node in dict(getattr(wavelink_mod.Pool, "nodes", {})).values():
            available = bool(
                getattr(node, "_available", False)
                or getattr(node, "status", False)
            )
            out.append(
                {
                    "name": getattr(node, "identifier", None) or "lavalink",
                    "available": available,
                    "players": len(getattr(node, "players", {}) or {}),
                }
            )
        return out
    except Exception:
        log.debug("lavalink snapshot failed", exc_info=True)
        return []


def active_music_players(bot) -> list[dict]:
    """Snapshots currently playing music across all connected voice clients."""
    out = []
    if not bot:
        return out
    try:
        for g in bot.guilds:
            vc = getattr(g, "voice_client", None)
            if vc and hasattr(vc, "current") and vc.current:
                cur = vc.current
                title = getattr(cur, "title", "Unknown Track")
                author = getattr(cur, "author", "Unknown Artist")
                uri = getattr(cur, "uri", "")
                artwork = _safe_artwork_url(
                    getattr(cur, "artwork", None) or getattr(cur, "thumbnail", None)
                )
                pos_s = int(getattr(vc, "position", 0) / 1000) if hasattr(vc, "position") else 0
                dur_s = int(getattr(cur, "length", 0) / 1000) if hasattr(cur, "length") else 0
                paused = bool(getattr(vc, "paused", False))
                channel_name = getattr(vc.channel, "name", "Voice") if getattr(vc, "channel", None) else "Voice"
                out.append({
                    "guild_id": g.id,
                    "guild_name": g.name,
                    "channel_name": channel_name,
                    "title": title,
                    "author": author,
                    "uri": uri,
                    "artwork": artwork,
                    "position_s": pos_s,
                    "duration_s": dur_s,
                    "paused": paused,
                })
    except Exception:
        log.debug("active music player snapshot failed", exc_info=True)
    return out


def _bot_snapshot(bot) -> dict:
    now = datetime.now(timezone.utc)
    start_time = getattr(bot, "start_time", None) or now
    uptime_s = max(0.0, (now - start_time).total_seconds())
    loaded_exts = set(bot.extensions.keys()) if bot else set()
    cogs = [
        {"name": name, "loaded": type(cog).__module__ in loaded_exts}
        for name, cog in sorted((bot.cogs.items() if bot else []))
    ]
    return {
        "uptime_h": round(uptime_s / 3600, 1),
        "uptime_s": int(uptime_s),
        "latency_ms": round((bot.latency or 0) * 1000) if bot else 0,
        "rss_mb": rss_mb(),
        "guild_count": len(bot.guilds) if bot else 0,
        "member_total": sum(g.member_count or 0 for g in bot.guilds) if bot else 0,
        "voice_count": sum(1 for g in bot.guilds if getattr(g, "voice_client", None)) if bot else 0,
        "cogs": cogs,
        "lavalink": lavalink_nodes(),
        "active_music": active_music_players(bot),
    }


def _db_overview_stats() -> dict:
    from utils import get_command_stats, get_maintenance_mode

    return {
        "command_usage": load_json("data/command_usage.json") or {},
        "command_stats": get_command_stats(),
        "maintenance_mode": get_maintenance_mode(),
    }


def overview_stats(bot) -> dict:
    snapshot = _bot_snapshot(bot)
    snapshot.update(_db_overview_stats())
    return snapshot


async def async_overview_stats(bot) -> dict:
    """Gather overview stats without blocking the Discord gateway loop on SQLite."""
    snapshot = _bot_snapshot(bot)
    db_stats = await asyncio.to_thread(_db_overview_stats)
    snapshot.update(db_stats)
    return snapshot
