# dashboard/data_access.py
import asyncio

from cogs.giveaways import GIVEAWAYS_FILE
from cogs.reminders import REMINDERS_FILE

from utils import _db, load_json


def leaderboard(limit: int = 50) -> list[dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT user_id, guild_id, xp, level, messages FROM user_xp "
            "ORDER BY xp DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        dict(zip(("user_id", "guild_id", "xp", "level", "messages"), r)) for r in rows
    ]


def set_xp(user_id: str, guild_id: str, xp: int, level: int | None = None) -> bool:
    uid_str = str(user_id).strip()
    gid_str = str(guild_id).strip()
    with _db() as conn:
        if level is None:
            row = conn.execute(
                "SELECT level FROM user_xp WHERE user_id = ? AND guild_id = ?",
                (uid_str, gid_str),
            ).fetchone()
            resolved_level = int(row[0]) if row and row[0] is not None else 0
        else:
            resolved_level = int(level)
        cur = conn.execute(
            "INSERT INTO user_xp (user_id, guild_id, xp, level) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, guild_id) DO UPDATE SET xp = excluded.xp, "
            "level = excluded.level",
            (uid_str, gid_str, int(xp), resolved_level),
        )
        return cur.rowcount > 0


def giveaways_view() -> list[dict]:
    state = load_json(GIVEAWAYS_FILE) or {}
    if not isinstance(state, dict):
        return []
    out = []
    for gid, gs in state.items():
        if not isinstance(gs, dict):
            continue
        for mid, g in gs.items():
            if not isinstance(g, dict):
                continue
            out.append(
                {
                    "guild_id": gid,
                    "message_id": mid,
                    "prize": g.get("prize", "?"),
                    "ended": bool(g.get("ended")),
                    "end_iso": str(g.get("end_iso", "?")),
                }
            )
    return out


def reminders_view() -> list[dict]:
    state = load_json(REMINDERS_FILE) or {}
    if not isinstance(state, dict):
        return []
    items = state.get("items", [])
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "user_id": str(item.get("user_id", "?")),
                "text": str(item.get("text") or ""),
                "trigger_iso": str(item.get("trigger_iso") or "?"),
                "guild_id": item.get("guild_id"),
            }
        )
    return out


async def async_leaderboard(limit: int = 50) -> list[dict]:
    return await asyncio.to_thread(leaderboard, limit)


async def async_set_xp(
    user_id: str, guild_id: str, xp: int, level: int | None = None
) -> bool:
    return await asyncio.to_thread(set_xp, user_id, guild_id, xp, level)


async def async_giveaways_view() -> list[dict]:
    return await asyncio.to_thread(giveaways_view)


async def async_reminders_view() -> list[dict]:
    return await asyncio.to_thread(reminders_view)
