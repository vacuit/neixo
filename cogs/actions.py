"""
cogs/actions.py  —  anime action gif commands (.hug, .pat, .kiss, ...)
gifs via nekos.best (proper User-Agent required) with gifukai.com fallback.
"""

import asyncio
import logging
import random
import re
import time

import os
import aiohttp
import aiosqlite
import discord
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta

DB_PATH = os.path.join(DATA_DIR, "actions.db")

log = logging.getLogger(__name__)

COG_META = {
    "category": "fun",
    "label": "Fun",
    "desc": "Anime action gifs.",
}

_UA = "Neixo (https://github.com/vacuit/neixo)"
NEKOS_API = "https://nekos.best/api/v2/{}"
GIFUKAI_API = "https://api.gifukai.com/v1/{}"

# (action -> (list_of_urls, fetched_at)) pool cache so repeated commands pick varied GIFs
_gif_pool: dict[str, tuple[list[str], float]] = {}
_last_picked: dict[str, str] = {}
_gif_cache = _gif_pool  # backward-compat alias
_gif_cache_lock = asyncio.Lock()
_CACHE_TTL = 600

# shared session for reuse
_shared_session: aiohttp.ClientSession | None = None

from urllib.parse import urlparse

_VALID_IMAGE_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_VALID_EXTS = (".gif", ".png", ".jpg", ".jpeg", ".webp", ".mp4")
_TRUSTED_GIF_DOMAINS = (
    "tenor.com", "giphy.com", "cdn.discordapp.com", "media.discordapp.net",
    "nekos.best", "gifukai.com"
)

def _is_valid_gif_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    if not _VALID_IMAGE_RE.match(url):
        return False
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return False
    return any(hostname == d or hostname.endswith("." + d) for d in _TRUSTED_GIF_DOMAINS)

async def _get_shared_session() -> aiohttp.ClientSession:
    global _shared_session
    if _shared_session is None or _shared_session.closed:
        _shared_session = aiohttp.ClientSession()
    return _shared_session

# name -> verb used in the embed line (nekos.best first, gifukai fallback)
_ACTIONS = [
    ("hug", "hugs"),
    ("kiss", "kisses"),
    ("pat", "pats"),
    ("slap", "slaps"),
    ("cuddle", "cuddles"),
    ("poke", "pokes"),
    ("highfive", "high-fives"),
    ("dance", "dances with"),
    ("wave", "waves at"),
    ("cry", "cries with"),
    ("smug", "smugs at"),
    ("blush", "blushes at"),
    ("bite", "bites"),
    ("bonk", "bonks"),
    ("akick", "kicks"),
    ("yeet", "yeets"),
    ("handhold", "holds hands with"),
    ("nom", "noms on"),
    ("smile", "smiles at"),
    ("wink", "winks at"),
    ("stare", "stares at"),
    ("laugh", "laughs with"),
    ("tickle", "tickles"),
    ("pout", "pouts at"),
    ("shrug", "shrugs at"),
    ("sleep", "sleeps with"),
    ("peck", "pecks"),
    ("nya", "nyas at"),
    ("happy", "is happy with"),
    ("feed", "feeds"),
    ("punch", "punches"),
    ("kill", "kills"),
    ("hi", "says hi to"),
    ("bye", "says bye to"),
    ("eat", "eats with"),
    ("shy", "is shy with"),
    ("sip", "sips with"),
    ("nod", "nods at"),
    ("run", "runs with"),
    ("carry", "carries"),
    ("clap", "claps for"),
    ("think", "thinks about"),
    ("thumbsup", "gives a thumbs up to"),
    ("handshake", "shakes hands with"),
    ("nope", "nopes at"),
    ("shocked", "is shocked at"),
    ("spin", "spins with"),
    ("wag", "wags at"),
    ("taunt", "taunts"),
    ("bored", "is bored with"),
    ("facepalm", "facepalms at"),
    ("bleh", "blehs at"),
]


async def _fetch_gif(action: str) -> str | None:
    action = action.lower().strip()
    # Check cached pool
    async with _gif_cache_lock:
        cached = _gif_pool.get(action)
        if cached:
            pool, fetched_at = cached
            if pool and (time.time() - fetched_at < _CACHE_TTL):
                last = _last_picked.get(action)
                candidates = [u for u in pool if u != last] if len(pool) > 1 else pool
                chosen = random.choice(candidates)
                _last_picked[action] = chosen
                return chosen

    headers = {"User-Agent": _UA}
    session = await _get_shared_session()

    # 1. Try nekos.best with amount=20 to fetch a diverse batch of URLs
    try:
        url = f"{NEKOS_API.format(action)}?amount=20"
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status == 200:
                data = await r.json()
                results = data.get("results") or []
                urls = [item.get("url") for item in results if item.get("url") and _is_valid_gif_url(item.get("url"))]
                if urls:
                    async with _gif_cache_lock:
                        _gif_pool[action] = (urls, time.time())
                        last = _last_picked.get(action)
                        candidates = [u for u in urls if u != last] if len(urls) > 1 else urls
                        chosen = random.choice(candidates)
                        _last_picked[action] = chosen
                        return chosen
    except Exception as e:
        log.warning("actions: nekos.best batch fetch failed for %s: %s", action, e)

    # 2. Fallback to gifukai.com or single nekos.best
    for api, pick in (
        (GIFUKAI_API.format(action), lambda d: [d.get("url")] if d.get("url") else []),
        (NEKOS_API.format(action), lambda d: [item.get("url") for item in (d.get("results") or [{}]) if item.get("url")]),
    ):
        try:
            async with session.get(api, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    data = await r.json()
                    candidates = [u for u in pick(data) if u and _is_valid_gif_url(u)]
                    if candidates:
                        async with _gif_cache_lock:
                            _gif_pool[action] = (candidates, time.time())
                            chosen = random.choice(candidates)
                            _last_picked[action] = chosen
                            return chosen
        except Exception as e:
            log.warning("actions: gif fallback fetch failed for %s via %s: %s", action, api, e)
            continue
    return None


async def get_action_gif(action: str) -> str | None:
    """Fetch an anime action/reaction GIF for a given action verb (used by AI tool)."""
    return await _fetch_gif(action)


def get_action_verbs() -> list[str]:
    """Return all supported action verb names."""
    return [name for name, _ in _ACTIONS]


ACTION_VERB_MAP: dict[str, str] = {name: verb for name, verb in _ACTIONS}

def _action_func(name: str, verb: str):
    @commands.cooldown(1, 3, commands.BucketType.user)
    async def cmd(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        target = user or ctx.author
        pair_count = await self.record_action(name, ctx.author.id, target.id)

        if target == ctx.author:
            line = f"**{ctx.author.display_name}** {verb} themself"
            count_suffix = f" · {pair_count} times they {verb} themself" if pair_count > 1 else ""
        elif target.bot:
            line = f"**{ctx.author.display_name}** {verb} {target.display_name} (a bot, bold move)"
            count_suffix = f" · {pair_count} times between them" if pair_count > 1 else ""
        else:
            line = f"**{ctx.author.display_name}** {verb} **{target.display_name}**"
            count_suffix = f" · that's {pair_count} times between them" if pair_count > 1 else ""

        gif = await _fetch_gif(name)
        embed = discord.Embed(
            description=line,
            color=get_embed_color(ctx.guild.id),
        )
        if gif and _is_valid_gif_url(gif):
            embed.set_image(url=gif)
        elif gif:
            log.warning("actions: fetched gif url failed validation for %s: %s", name, gif)
        embed.set_footer(text=f"/{name}{count_suffix}")
        await ctx.send(embed=embed)

    cmd.__name__ = name
    cmd.__qualname__ = f"Actions.{name}"
    return cmd


def _build_command(name: str, verb: str) -> commands.Command:
    func = _action_func(name, verb)
    help_meta(
        usage=f".{name} [@user]",
        desc=f"Anime reaction GIF — {verb} someone or react to a situation.",
        section="Fun",
        perm_tier="public",
        examples=[f".{name}", f".{name} @someone"],
        params=[
            {
                "name": "user",
                "type": "user",
                "required": False,
                "desc": "Member to direct the action towards. Omit to perform on yourself.",
            },
        ],
        note="Anime reaction GIFs via nekos.best with gifukai fallback.",
    )(func)
    return commands.Command(func, name=name)


class Actions(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.conn: aiosqlite.Connection | None = None
        self.db_ready = False
        self._db_lock = asyncio.Lock()

    async def cog_load(self):
        self.conn = await aiosqlite.connect(DB_PATH)
        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS action_stats (
                action TEXT,
                sender_id INTEGER,
                receiver_id INTEGER,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (action, sender_id, receiver_id)
            )
        """)
        await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_action_sender ON action_stats(sender_id)")
        await self.conn.execute("CREATE INDEX IF NOT EXISTS idx_action_receiver ON action_stats(receiver_id)")
        await self.conn.commit()
        self.db_ready = True

    async def cog_unload(self):
        _gif_pool.clear()
        _last_picked.clear()
        global _shared_session
        if _shared_session and not _shared_session.closed:
            try:
                await _shared_session.close()
            except Exception:
                pass
        _shared_session = None
        if self.conn:
            await self.conn.close()
            self.conn = None
        self.db_ready = False

    async def record_action(self, action: str, sender_id: int, receiver_id: int) -> int:
        """Record an action execution and return total pair count."""
        if not self.db_ready or not self.conn:
            return 1
        async with self._db_lock:
            try:
                await self.conn.execute("""
                    INSERT INTO action_stats (action, sender_id, receiver_id, count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(action, sender_id, receiver_id)
                    DO UPDATE SET count = count + 1
                """, (action, sender_id, receiver_id))
                await self.conn.commit()

                if sender_id == receiver_id:
                    async with self.conn.execute(
                        "SELECT count FROM action_stats WHERE action = ? AND sender_id = ? AND receiver_id = ?",
                        (action, sender_id, receiver_id)
                    ) as cursor:
                        row = await cursor.fetchone()
                        return row[0] if row else 1
                else:
                    async with self.conn.execute("""
                        SELECT SUM(count) FROM action_stats
                        WHERE action = ? AND (
                            (sender_id = ? AND receiver_id = ?) OR
                            (sender_id = ? AND receiver_id = ?)
                        )
                    """, (action, sender_id, receiver_id, receiver_id, sender_id)) as cursor:
                        row = await cursor.fetchone()
                        return row[0] if (row and row[0] is not None) else 1
            except Exception as e:
                log.warning("actions: failed to record action: %s", e)
                return 1

    @commands.command(name="actionstats", aliases=["rstats", "astats"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage=".actionstats [@user]",
        desc="Shows total actions sent, received, favorite action, and top interaction partner.",
        section="Fun",
        perm_tier="public",
        examples=[".actionstats", ".actionstats @someone"],
        params=[
            {
                "name": "user",
                "type": "user",
                "required": False,
                "desc": "Member whose action statistics to view. Defaults to yourself.",
            },
        ],
        note="Tracks all anime roleplay interactions across servers.",
    )
    async def actionstats(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        if not self.db_ready or not self.conn:
            return await ctx.send("-# stats database not ready")

        uid = target.id
        async with self._db_lock:
            # Total sent (excluding self)
            async with self.conn.execute(
                "SELECT COALESCE(SUM(count), 0) FROM action_stats WHERE sender_id = ? AND receiver_id != ?",
                (uid, uid),
            ) as cursor:
                sent_row = await cursor.fetchone()
                total_sent = sent_row[0] if sent_row else 0

            # Total received (excluding self)
            async with self.conn.execute(
                "SELECT COALESCE(SUM(count), 0) FROM action_stats WHERE receiver_id = ? AND sender_id != ?",
                (uid, uid),
            ) as cursor:
                recv_row = await cursor.fetchone()
                total_recv = recv_row[0] if recv_row else 0

            # Favorite action sent
            async with self.conn.execute(
                "SELECT action, SUM(count) as c FROM action_stats WHERE sender_id = ? GROUP BY action ORDER BY c DESC LIMIT 1",
                (uid,),
            ) as cursor:
                fav_row = await cursor.fetchone()
                fav_action = f"{fav_row[0]} ({fav_row[1]})" if fav_row else "none"

            # Top partner (most actions between them)
            async with self.conn.execute("""
                SELECT partner_id, SUM(c) as total FROM (
                    SELECT receiver_id AS partner_id, count AS c FROM action_stats WHERE sender_id = ? AND receiver_id != ?
                    UNION ALL
                    SELECT sender_id AS partner_id, count AS c FROM action_stats WHERE receiver_id = ? AND sender_id != ?
                ) GROUP BY partner_id ORDER BY total DESC LIMIT 1
            """, (uid, uid, uid, uid)) as cursor:
                partner_row = await cursor.fetchone()

        partner_str = "none"
        if partner_row:
            partner_user = self.bot.get_user(partner_row[0])
            pname = partner_user.name if partner_user else f"id {partner_row[0]}"
            partner_str = f"**{pname}** ({partner_row[1]} times)"

        embed = discord.Embed(
            title=f"{target.display_name.lower()} \u2014 action stats",
            color=get_embed_color(ctx.guild.id) if ctx.guild else 0x000000,
        )
        embed.description = (
            f"-# actions sent: `{total_sent}`\n"
            f"-# actions received: `{total_recv}`\n"
            f"-# favorite action: `{fav_action}`\n"
            f"-# top partner: {partner_str}"
        )
        if getattr(target, "display_avatar", None):
            embed.set_thumbnail(url=target.display_avatar.url)
        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    cog = Actions(bot)
    # register dynamically: add_cog registers everything in __cog_commands__
    # and _inject binds command.cog — do NOT also call bot.add_command (that
    # double-registers and raises CommandRegistrationError)
    extra = tuple(_build_command(name, verb) for name, verb in _ACTIONS)
    cog.__cog_commands__ = tuple(list(cog.__cog_commands__) + list(extra))
    await bot.add_cog(cog)
