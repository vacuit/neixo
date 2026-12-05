import asyncio
from collections import OrderedDict
import io
import logging
import re
import sqlite3 as _sql
import threading
import os

import aiohttp
import discord
from discord import ui
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from utils import DATA_DIR, get_embed_color, help_meta, is_owner_or_creator
from v2ui import ConfirmLayoutView, OwnedLayoutView, panel, send_panel

log = logging.getLogger(__name__)

# ── cogs/reactions.py ───────────────────────────────────────────
COG_META = {
    "category": "reactions",
    "label": "Reactions",
    "desc": "Core utility and reaction commands.",
}


REACTIONS_DB = f"{DATA_DIR}/reactions.db"
_react_conn: _sql.Connection | None = None
_react_db_path: str | None = None
_react_lock = threading.RLock()

def _get_react_conn() -> _sql.Connection:
    global _react_conn, _react_db_path
    with _react_lock:
        if _react_conn is None or _react_db_path != REACTIONS_DB:
            if _react_conn is not None:
                try:
                    _react_conn.close()
                except Exception:
                    pass
            os.makedirs(os.path.dirname(REACTIONS_DB) or ".", exist_ok=True)
            _react_conn = _sql.connect(REACTIONS_DB, timeout=10.0, check_same_thread=False)
            _react_conn.execute("PRAGMA journal_mode=WAL")
            _react_conn.execute("PRAGMA synchronous=NORMAL")
            _react_conn.execute("PRAGMA busy_timeout=5000")
            _react_conn.execute("""
                CREATE TABLE IF NOT EXISTS reaction_stats (
                    guild_id INTEGER NOT NULL,
                    user_id  INTEGER NOT NULL,
                    emoji    TEXT    NOT NULL,
                    count    INTEGER DEFAULT 1,
                    PRIMARY KEY (guild_id, user_id, emoji)
                )
            """)
            _react_conn.execute("CREATE INDEX IF NOT EXISTS idx_react_guild ON reaction_stats(guild_id)")
            _react_conn.execute("CREATE INDEX IF NOT EXISTS idx_react_guild_user ON reaction_stats(guild_id, user_id)")
            _react_conn.commit()
            _react_db_path = REACTIONS_DB
    return _react_conn

_get_conn = _get_react_conn

# lazy init only - not at import time; will be initialized on first use or cog_load

def _rc_upsert(guild_id, user_id, emoji_str, delta):
    # thread-safe with lock and atomic upsert
    with _react_lock:
        conn = _get_react_conn()
        try:
            # begin immediate to lock for write
            conn.execute("BEGIN IMMEDIATE")
            # atomic upsert: insert or update with MAX(0, count+delta)
            # Use ON CONFLICT to do atomic update; also handle delta negative
            # SQLite 3.24+: INSERT ... ON CONFLICT DO UPDATE
            conn.execute("""
                INSERT INTO reaction_stats (guild_id, user_id, emoji, count)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, emoji) DO UPDATE SET count = MAX(0, count + excluded.count)
            """, (guild_id, user_id, emoji_str, delta))
            # delete zero-count rows to prevent bloat (optional periodic)
            # do it immediately for negative deltas that zero out
            if delta < 0:
                conn.execute("DELETE FROM reaction_stats WHERE guild_id=? AND user_id=? AND emoji=? AND count<=0", (guild_id, user_id, emoji_str))
            conn.commit()
        except _sql.OperationalError as e:
            # busy, rollback
            try:
                conn.rollback()
            except Exception:
                pass
            log.warning(f"rc_upsert busy {e}")
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            log.warning(f"rc_upsert error {e}")

def _emoji_str(emoji):
    emoji_id = getattr(emoji, 'id', None)
    emoji_name = getattr(emoji, 'name', None)
    if emoji_id and emoji_name:
        prefix = 'a' if getattr(emoji, 'animated', False) else ''
        return f"<{prefix}:{emoji_name}:{emoji_id}>"
    return str(emoji)


# ── Leaderboard image renderer (music-card aesthetic) ──────────

# JetBrains Mono preferred, fallback chain for cross-platform compatibility.
_FONT_REG_PATHS = [
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "arial.ttf",
]
_FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "arialbd.ttf",
]


def _load_font(size: int, bold: bool = False):
    from cogs.serverstats import _load_font as _serverstats_load_font

    return _serverstats_load_font(size, bold=bold)


def _emoji_to_url(emoji_str: str) -> str | None:
    """Resolve emoji string → CDN PNG URL.
    - Custom Discord emoji <:name:id> → cdn.discordapp.com
    - Unicode emoji → Twemoji jsdelivr"""
    if not emoji_str:
        return None
    m = re.match(r"<(a?):(\w+):(\d+)>", emoji_str)
    if m:
        ext = "gif" if m.group(1) else "png"
        return f"https://cdn.discordapp.com/emojis/{m.group(3)}.{ext}?size=96"
    # unicode → twemoji codepoints (strip variation selector U+FE0F which twemoji omits)
    parts = []
    for c in emoji_str:
        cp = ord(c)
        if cp == 0xFE0F:
            continue
        parts.append(f"{cp:x}")
    if not parts:
        return None
    return f"https://cdn.jsdelivr.net/gh/twitter/twemoji@latest/assets/72x72/{'-'.join(parts)}.png"


async def _fetch_image_bytes(url: str, session: aiohttp.ClientSession | None = None) -> bytes | None:
    """Download an image (avatar/icon/emoji). Returns None on any failure."""
    own = session is None
    if own:
        session = aiohttp.ClientSession()
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status == 200:
                return await r.read()
    except Exception as e:
        log.warning(f"image fetch failed for {url}: {e}")
    finally:
        if own:
            await session.close()
    return None

def _make_glass_backdrop(
    source_bytes: bytes | None,
    width: int,
    height: int,
    dark_tint: float = 0.55,
    blur_radius: int = 20,
) -> Image.Image:
    """Generate an authentic, recognizable deep dark Black & White frosted glass backdrop."""
    from PIL import ImageOps, ImageEnhance
    if source_bytes:
        try:
            src = Image.open(io.BytesIO(source_bytes)).convert("RGB")
            src_bw = ImageOps.grayscale(src).convert("RGB")
            src_bw = ImageEnhance.Brightness(src_bw).enhance(0.70)
            src_bw = ImageEnhance.Contrast(src_bw).enhance(1.15)
            bg = ImageOps.fit(src_bw, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
            bg = bg.filter(ImageFilter.GaussianBlur(blur_radius))
        except Exception:
            bg = Image.new("RGB", (width, height), (8, 9, 12))
    else:
        bg = Image.new("RGB", (width, height), (8, 9, 12))

    overlay = Image.new("RGB", (width, height), (5, 6, 8))
    bg = Image.blend(bg, overlay, dark_tint)

    grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(height):
        alpha = int(65 * (y / height))
        gd.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
    bg = Image.alpha_composite(bg.convert("RGBA"), grad)
    return bg


def _render_reactor_top(
    user_avatar_bytes: bytes | None,
    title: str,
    subtitle: str,
    rows: list[tuple[int, str, int | str]],
    page_str: str,
    caller_avatar_bytes: bytes | None,
    caller_name: str,
    user_rank_text: str,
    title_emoji_bytes: bytes | None = None,
) -> io.BytesIO:
    """CPU-intensive image render — call via asyncio.to_thread."""
    W = 900
    MAX_ROWS = 10
    H = 1100
    if rows:
        n = min(len(rows), MAX_ROWS)
        H = 320 + n * 60 + 180
        H = max(H, 700)

    bg = _make_glass_backdrop(user_avatar_bytes, W, H, dark_tint=0.55, blur_radius=28)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 45
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=32, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=32, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 30, pad + 1), (W - pad - 30, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    title_font    = _load_font(42, bold=True)
    subtitle_font = _load_font(24, bold=False)
    rank_font     = _load_font(30, bold=True)
    name_font     = _load_font(30, bold=False)
    count_font    = _load_font(30, bold=True)
    footer_font   = _load_font(20, bold=False)
    footer_bold   = _load_font(20, bold=True)

    title_x = 85
    title_y = 75
    if title_emoji_bytes:
        try:
            ei = Image.open(io.BytesIO(title_emoji_bytes)).convert("RGBA").resize((52, 52), Image.Resampling.LANCZOS)
            bg.paste(ei, (title_x, title_y - 4), ei)
            title_x += 64
        except Exception:
            pass
    title_font.draw(draw, (title_x, title_y), title, fill=(255, 255, 255, 255))
    subtitle_font.draw(draw, (85, title_y + 60), subtitle, fill=(180, 185, 195, 200))

    draw.line([(85, 195), (W - 85, 195)], fill=(255, 255, 255, 35), width=1)

    start_y = 225
    row_h   = 60
    rank_x  = 85
    name_x  = 165
    count_x = W - 85

    tints = {
        1: (255, 255, 255, 255),
        2: (200, 205, 215, 255),
        3: (165, 170, 180, 255),
    }

    for i, (rank, name, count) in enumerate(rows[:MAX_ROWS]):
        y = start_y + i * row_h
        rank_str = f"{rank}."
        rank_color = tints.get(rank, (135, 140, 150, 230))
        rank_font.draw(draw, (rank_x, y), rank_str, fill=rank_color)

        max_w = (count_x - 85) - name_x
        name_disp = name
        if name_font.getlength(name_disp) > max_w:
            while name_disp and name_font.getlength(name_disp + "…") > max_w:
                name_disp = name_disp[:-1]
            name_disp = (name_disp + "…") if name_disp else "…"
        name_font.draw(draw, (name_x, y), name_disp, fill=(235, 240, 248, 230))

        if isinstance(count, str):
            count_str = count
        else:
            count_str = f"{count:,}"
        cw = count_font.getlength(count_str)
        count_font.draw(draw, (count_x - cw, y), count_str, fill=rank_color)

    footer_y = H - 125
    draw.line([(85, footer_y), (W - 85, footer_y)], fill=(255, 255, 255, 35), width=1)

    av_size = 40
    av_x, av_y = 85, footer_y + 20
    if caller_avatar_bytes:
        try:
            av = _circle_avatar(caller_avatar_bytes, av_size)
            bg.paste(av, (av_x, av_y), av)
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 55), width=1)
        except Exception:
            pass
    text_x = av_x + av_size + 14
    footer_bold.draw(draw, (text_x, av_y - 2), caller_name, fill=(245, 248, 255, 240))
    footer_font.draw(draw, (text_x, av_y + 22), user_rank_text, fill=(160, 165, 175, 180))

    pw = footer_font.getlength(page_str)
    footer_font.draw(draw, (W - 85 - pw, av_y + 8), page_str, fill=(160, 165, 175, 180))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=92)
    buf.seek(0)
    return buf


def _circle_avatar(img_bytes: bytes, size: int) -> Image.Image:
    """Crop image to a circle of given size."""
    im = Image.open(io.BytesIO(img_bytes)).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


class RCImageView(discord.ui.View):
    """Paginated leaderboard rendered as an image with silver glassmorphic styling."""

    def __init__(self, bot, ctx, rows, title, subtitle, accent, per_page=10,
                 emoji_str: str | None = None):
        super().__init__(timeout=120)
        self.bot = bot
        self.ctx = ctx
        self.rows = rows
        self.title = title
        self.subtitle = subtitle
        self.accent = accent
        self.per_page = per_page
        self.emoji_str = emoji_str
        self.page = 0
        self.total = max(1, (len(rows) - 1) // per_page + 1)
        self.user_avatar_bytes: bytes | None = None
        self.title_emoji_bytes: bytes | None = None
        self.message: discord.Message | None = None

    async def fetch_assets(self):
        async with aiohttp.ClientSession() as s:
            user_av_task   = _fetch_image_bytes(self.ctx.author.display_avatar.url, s)
            emoji_url      = _emoji_to_url(self.emoji_str) if self.emoji_str else None
            emoji_task     = _fetch_image_bytes(emoji_url, s) if emoji_url else None

            results = await asyncio.gather(
                user_av_task,
                emoji_task if emoji_task else asyncio.sleep(0, result=None),
            )
            self.user_avatar_bytes = results[0]
            self.title_emoji_bytes = results[1]

    def _resolve_name(self, user_id: int) -> str:
        if self.ctx.guild:
            m = self.ctx.guild.get_member(user_id)
            if m:
                return m.display_name
            # try bot cache
            u = self.bot.get_user(user_id)
            if u:
                return getattr(u, "display_name", getattr(u, "name", f"user-{user_id}"))
            # could fetch but keep sync; return placeholder and rely on caller to maybe fetch async elsewhere
        else:
            u = self.bot.get_user(user_id)
            if u:
                return getattr(u, "name", f"user-{user_id}")
        return f"user-{user_id}"

    def _user_rank_text(self) -> str:
        rank = next(
            (i + 1 for i, (uid, _) in enumerate(self.rows) if uid == self.ctx.author.id),
            None,
        )
        if rank is None:
            return "unranked"
        count = self.rows[rank - 1][1]
        return f"#{rank} · {count:,} reactions"

    async def render_file(self) -> discord.File:
        start = self.page * self.per_page
        chunk = self.rows[start:start + self.per_page]
        named = [(rank, self._resolve_name(uid), count)
                 for rank, (uid, count) in enumerate(chunk, start=start + 1)]
        page_str = f"page {self.page + 1}/{self.total}  ·  {len(self.rows)} ranked"
        buf = await asyncio.to_thread(
            _render_reactor_top,
            self.user_avatar_bytes,
            self.title,
            self.subtitle,
            named,
            page_str,
            self.user_avatar_bytes,
            self.ctx.author.display_name,
            self._user_rank_text(),
            self.title_emoji_bytes,
        )
        return discord.File(fp=buf, filename="leaderboard.png")

    async def _refresh_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            file = await self.render_file()
            await interaction.message.edit(attachments=[file], view=self)
        except Exception as e:
            log.warning(f"leaderboard refresh failed: {e}")

    @discord.ui.button(label="‹", style=discord.ButtonStyle.grey)
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page > 0:
            self.page -= 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    @discord.ui.button(label="›", style=discord.ButtonStyle.grey)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page < self.total - 1:
            self.page += 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            try:
                await interaction.response.send_message("only the command author can use this.", ephemeral=True)
            except Exception:
                pass
            return False
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


class RCPageView(discord.ui.View):
    def __init__(self, rows, title, color, per_page=10, *,
                 author_id: int | None = None, header_subtitle: str = "",
                 footer_icon: str | None = None, guild: discord.Guild | None = None, bot: discord.ext.commands.Bot | None = None):
        super().__init__(timeout=60)
        self.rows = rows
        self.title = title
        self.color = color
        self.per_page = per_page
        self.page = 0
        self.total = max(1, (len(rows) - 1) // per_page + 1)
        self.author_id = author_id
        self.header_subtitle = header_subtitle
        self.footer_icon = footer_icon
        self.guild = guild
        self.bot = bot

    def _resolve_name(self, user_id: int) -> str:
        if self.guild:
            m = self.guild.get_member(user_id)
            if m:
                return m.display_name
            if self.bot:
                u = self.bot.get_user(user_id)
                if u:
                    return getattr(u, "display_name", getattr(u, "name", f"user-{user_id}"))
        else:
            if self.bot:
                u = self.bot.get_user(user_id)
                if u:
                    return getattr(u, "name", f"user-{user_id}")
        return f"user-{user_id}"

    def build_embed(self):
        start = self.page * self.per_page
        chunk = self.rows[start:start + self.per_page]

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        # Figure out column widths from the FULL list so pagination doesn't
        # cause widths to jump between pages.
        max_count = max((c for _, c in self.rows), default=0)
        count_w = len(f"{max_count:,}")
        name_w = 18  # truncate longer names with an ellipsis

        lines = []
        for rank, (user_id, count) in enumerate(chunk, start=start + 1):
            name = self._resolve_name(user_id)
            if len(name) > name_w:
                name = name[: name_w - 1] + "…"
            # 3-char prefix slot — medal+space for top 3, " N." for the rest
            prefix = f"{medals[rank]} " if rank in medals else f"{rank:>2}."
            lines.append(f"{prefix} {name:<{name_w}} {count:>{count_w},}")

        body = "```\n" + "\n".join(lines) + "\n```" if lines else "*no data*"

        # show the caller their own rank if they're not in the visible page
        you_line = ""
        if self.author_id is not None:
            you_rank = next(
                (i + 1 for i, (uid, _) in enumerate(self.rows) if uid == self.author_id),
                None,
            )
            if you_rank is not None and not (start < you_rank <= start + len(chunk)):
                you_count = self.rows[you_rank - 1][1]
                you_line = f"\n-# you · `#{you_rank}` · `{you_count:,}` reactions"

        embed = discord.Embed(
            title=self.title,
            description=(
                (f"-# {self.header_subtitle}\n" if self.header_subtitle else "")
                + body
                + you_line
            ),
            color=self.color,
        )
        if self.footer_icon:
            embed.set_footer(
                text=f"page {self.page + 1}/{self.total} · {len(self.rows)} ranked",
                icon_url=self.footer_icon,
            )
        else:
            embed.set_footer(
                text=f"page {self.page + 1}/{self.total} · {len(self.rows)} ranked",
            )
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is not None and interaction.user.id != self.author_id:
            try:
                await interaction.response.send_message("only the command author can use this.", ephemeral=True)
            except Exception:
                pass
            return False
        if self.author_id is None:
            return True
        return True

    @discord.ui.button(label="‹", style=discord.ButtonStyle.grey)
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page > 0:
            self.page -= 1
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="›", style=discord.ButtonStyle.grey)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page < self.total - 1:
            self.page += 1
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

class ReactionsCog(commands.Cog, name="Reactions"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._react_buffer: dict[tuple[int, int, str], int] = {}
        self._react_flush_task: asyncio.Task | None = None
        self._bot_cache: OrderedDict[int, bool] = OrderedDict()

    async def cog_load(self):
        # lazy init conn here, ensure DATA_DIR exists, create indexes
        await asyncio.to_thread(_get_react_conn)
        self._react_flush_task = asyncio.create_task(self._react_flush_loop())

    async def cog_unload(self):
        if self._react_flush_task and not self._react_flush_task.done():
            self._react_flush_task.cancel()
        await self.flush_react_buffer()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        for k in [key for key in self._react_buffer if key[0] == guild.id]:
            self._react_buffer.pop(k, None)

    async def _react_flush_loop(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await asyncio.sleep(12)
                await self.flush_react_buffer()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning(f"reactions flush loop error: {e}")

    @staticmethod
    def _flush_react_sync(items: list[tuple[int, int, str, int]]) -> None:
        with _react_lock:
            conn = _get_react_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany("""
                    INSERT INTO reaction_stats (guild_id, user_id, emoji, count)
                    VALUES (?, ?, ?, MAX(0, ?))
                    ON CONFLICT(guild_id, user_id, emoji) DO UPDATE SET count = MAX(0, count + ?)
                """, [(gid, uid, em, delta, delta) for gid, uid, em, delta in items])
                neg_keys = [(gid, uid, em) for gid, uid, em, delta in items if delta < 0]
                if neg_keys:
                    conn.executemany(
                        "DELETE FROM reaction_stats WHERE guild_id=? AND user_id=? AND emoji=? AND count<=0",
                        neg_keys,
                    )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

    async def flush_react_buffer(self) -> None:
        if not self._react_buffer:
            return
        pending = self._react_buffer
        self._react_buffer = {}
        items = [(gid, uid, em, delta) for (gid, uid, em), delta in pending.items() if delta != 0]
        if not items:
            return
        try:
            await asyncio.to_thread(self._flush_react_sync, items)
        except Exception as e:
            for key, delta in pending.items():
                self._react_buffer[key] = self._react_buffer.get(key, 0) + delta
            log.warning(f"flush_react_buffer failed, restored {len(items)} items: {e}")

    def _cache_bot_flag(self, user_id: int, is_bot: bool) -> None:
        self._bot_cache[user_id] = is_bot
        self._bot_cache.move_to_end(user_id)
        while len(self._bot_cache) > 4096:
            self._bot_cache.popitem(last=False)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        member = payload.member or self.bot.get_user(payload.user_id)
        if member is not None:
            is_bot = bool(getattr(member, "bot", False))
            self._cache_bot_flag(payload.user_id, is_bot)
            if is_bot:
                return
        key = (payload.guild_id, payload.user_id, _emoji_str(payload.emoji))
        self._react_buffer[key] = self._react_buffer.get(key, 0) + 1

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        user = None
        guild = self.bot.get_guild(payload.guild_id)
        if guild:
            user = guild.get_member(payload.user_id)
        if user is None:
            user = self.bot.get_user(payload.user_id)
        if user is not None:
            is_bot = bool(getattr(user, "bot", False))
            self._cache_bot_flag(payload.user_id, is_bot)
            if is_bot:
                return
        else:
            cached = self._bot_cache.get(payload.user_id)
            if cached is None:
                is_bot = False
                try:
                    fetched = await self.bot.fetch_user(payload.user_id)
                    is_bot = bool(getattr(fetched, "bot", False))
                except Exception:
                    is_bot = False
                self._cache_bot_flag(payload.user_id, is_bot)
                cached = is_bot
            else:
                self._bot_cache.move_to_end(payload.user_id)
            if cached:
                return
        key = (payload.guild_id, payload.user_id, _emoji_str(payload.emoji))
        self._react_buffer[key] = self._react_buffer.get(key, 0) - 1

    @commands.command(name="rc", aliases=["reactioncount"])
    @commands.cooldown(2, 6, commands.BucketType.user)
    @help_meta(
        usage="`.rc [@user] [emoji]`",
        desc="Shows reaction count for a user, optionally filtered by emoji.",
        section="Reactions",
        examples=[".rc", ".rc @user", ".rc @user 😂"],
        params=[
            {"name": "user", "type": "discord.Member", "required": False, "desc": "The member to check. Defaults to yourself."},
            {"name": "emoji", "type": "str", "required": False, "desc": "Optional emoji filter."},
        ],
        note="Shows total reaction count, server rank, and per-emoji breakdown. 2 uses per 6s per user.",
    )
    async def reaction_count(self, ctx, member: discord.Member = None, emoji: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        await self.flush_react_buffer()
        member = member or ctx.author
        # run DB off thread? but sqlite is fast; we use to_thread for consistency
        def _fetch():
            with _react_lock:
                conn = _get_react_conn()
                cx = conn.cursor()
                # Only count rows where count>0 and total>0 to avoid bloat zeros
                cx.execute("""
                    SELECT user_id, SUM(count) as total FROM reaction_stats
                    WHERE guild_id = ? GROUP BY user_id HAVING total > 0 ORDER BY total DESC LIMIT 1000
                """, (ctx.guild.id,))
                rows = cx.fetchall()
                if emoji:
                    cx.execute("""
                        SELECT SUM(count) FROM reaction_stats
                        WHERE guild_id = ? AND user_id = ? AND emoji = ?
                    """, (ctx.guild.id, member.id, emoji.strip()))
                else:
                    cx.execute("""
                        SELECT SUM(count) FROM reaction_stats
                        WHERE guild_id = ? AND user_id = ?
                    """, (ctx.guild.id, member.id))
                result = cx.fetchone()
                return rows, result
        rows, result = await asyncio.to_thread(_fetch)

        total_for_member = result[0] or 0
        # rank by overall reaction count (independent of per-emoji filter)
        rank = next(
            (i + 1 for i, (uid, _) in enumerate(rows) if uid == member.id), None
        )
        ranked_count = len(rows)

        embed = discord.Embed(color=get_embed_color(ctx.guild.id))
        embed.set_author(
            name=f"{member.display_name} · reaction stats",
            icon_url=member.display_avatar.url,
        )
        embed.set_thumbnail(url=member.display_avatar.url)

        if emoji:
            embed.add_field(name=f"{emoji} used", value=f"**{total_for_member:,}**", inline=True)
        else:
            embed.add_field(name="total reactions", value=f"**{total_for_member:,}**", inline=True)

        if rank is not None:
            embed.add_field(
                name="server rank",
                value=f"**#{rank}** of {ranked_count}",
                inline=True,
            )
        else:
            embed.add_field(name="server rank", value="*unranked*", inline=True)

        embed.set_footer(
            text=f"{ctx.guild.name}",
            icon_url=ctx.guild.icon.url if ctx.guild.icon else (self.bot.user.display_avatar.url if self.bot.user else None),
        )
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="rtop", aliases=["reactiontop"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.rtop`",
        desc="Shows the reaction leaderboard for the whole server.",
        section="Reactions",
        examples=[".rtop"],
        params=[],
        note="Displays the top users ranked by total reactions received. 10s cooldown between uses.",
    )
    async def reaction_top(self, ctx):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        await self.flush_react_buffer()
        def _fetch():
            with _react_lock:
                conn = _get_react_conn()
                cx = conn.cursor()
                cx.execute("""
                    SELECT user_id, SUM(count) as total FROM reaction_stats
                    WHERE guild_id = ? GROUP BY user_id HAVING total > 0 ORDER BY total DESC LIMIT 1000
                """, (ctx.guild.id,))
                return cx.fetchall()
        rows = await asyncio.to_thread(_fetch)
        if not rows:
            return await ctx.send("no reaction data yet", allowed_mentions=discord.AllowedMentions.none())
        view = RCImageView(
            self.bot, ctx, rows,
            title="Reaction Leaderboard",
            subtitle=f"top reacted users in /{ctx.guild.name}",
            accent=get_embed_color(ctx.guild.id),
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="rctop", aliases=["reactiontopemoji"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.rctop <emoji>`",
        desc="Shows the leaderboard filtered to one specific emoji.",
        section="Reactions",
        examples=[".rctop 😂", ".rctop :sob:", ".rctop fire"],
        params=[
            {"name": "emoji", "type": "str", "required": True, "desc": "The emoji to filter by (actual emoji, emoji name, or `:name:` format)."},
        ],
        note="Supports emoji names like `sob`, `joy`, `fire`, etc. 10s cooldown between uses.",
    )
    async def reaction_top_emoji(self, ctx, emoji: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not emoji:
            return await ctx.send("give me an emoji. `.rctop 😄` or `.rctop sob` or `.rctop :sob:`", allowed_mentions=discord.AllowedMentions.none())

        emoji = emoji.strip()
        emoji_name = None
        if emoji.startswith(':') and emoji.endswith(':'):
            emoji_name = emoji[1:-1]
        elif len(emoji) <= 20 and (emoji.isalnum() or '_' in emoji):
            emoji_name = emoji

        if emoji_name:
            emoji_map = {
                'sob': '😭', 'joy': '😂', 'heart': '❤️', 'thumbsup': '👍', 'thumbs_up': '👍',
                'thumbsdown': '👎', 'thumbs_down': '👎', 'fire': '🔥', '100': '💯', 'ok': '👌',
                'clap': '👏', 'pray': '🙏', 'muscle': '💪', 'eyes': '👀',
                'thinking': '🤔', 'shrug': '🤷', 'facepalm': '🤦', 'sweat': '😅', 'cry': '😢',
                'laugh': '😆', 'smile': '😊', 'grin': '😁', 'wink': '😉', 'blush': '😊',
                'heart_eyes': '😍', 'kiss': '😘', 'tongue': '😛', 'angry': '😠', 'rage': '😡',
                'confused': '😕', 'worried': '😟', 'sad': '😢', 'happy': '😄', 'excited': '🤩',
                'cool': '😎', 'nerd': '🤓', 'sunglasses': '😎', 'sleepy': '😴', 'tired': '😫',
                'sick': '🤢', 'vomit': '🤮', 'poop': '💩', 'shit': '💩',
                'middle_finger': '🖕', 'fuck_you': '🖕', 'peace': '✌️', 'v': '✌️', 'wave': '👋',
                'point_right': '👉', 'point_left': '👈', 'point_up': '👆', 'point_down': '👇',
                'raised_hands': '🙌', 'fist': '✊', 'punch': '👊', 'open_hands': '👐'
            }
            if emoji_name.lower() in emoji_map:
                emoji = emoji_map[emoji_name.lower()]
            else:
                return await ctx.send(f"unknown emoji name `{emoji_name}`. try the actual emoji or a common name like `sob`, `joy`, `heart`.", allowed_mentions=discord.AllowedMentions.none())

        await self.flush_react_buffer()
        def _fetch():
            with _react_lock:
                conn = _get_react_conn()
                cx = conn.cursor()
                cx.execute("""
                    SELECT user_id, count FROM reaction_stats
                    WHERE guild_id = ? AND emoji = ? AND count > 0 ORDER BY count DESC LIMIT 1000
                """, (ctx.guild.id, emoji))
                return cx.fetchall()
        rows = await asyncio.to_thread(_fetch)
        if not rows:
            return await ctx.send(f"no data for emoji `{emoji}` yet", allowed_mentions=discord.AllowedMentions.none())
        view = RCImageView(
            self.bot, ctx, rows,
            title="Reaction Leaderboard",
            subtitle=f"top users of this emoji in /{ctx.guild.name}",
            accent=get_embed_color(ctx.guild.id),
            emoji_str=emoji,
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="rur", aliases=["resetusereaction"])
    @help_meta(
        usage="`.rur @user`",
        desc="Resets all reaction data for a specific user.",
        section="Reactions",
        owner=True,
        examples=[".rur @user"],
        params=[
            {"name": "user", "type": "discord.Member", "required": True, "desc": "The member whose reaction data to wipe."},
        ],
        note="Owner only. This cannot be undone.",
    )
    async def reset_user_reactions(self, ctx, member: discord.Member):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not is_owner_or_creator(ctx):
            return await ctx.send("owner only", allowed_mentions=discord.AllowedMentions.none())
        for k in [key for key in self._react_buffer if key[0] == ctx.guild.id and key[1] == member.id]:
            self._react_buffer.pop(k, None)
        def _del():
            with _react_lock:
                conn = _get_react_conn()
                conn.execute("DELETE FROM reaction_stats WHERE guild_id = ? AND user_id = ?",
                             (ctx.guild.id, member.id))
                conn.commit()
        await asyncio.to_thread(_del)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except (discord.Forbidden, discord.HTTPException):
            await ctx.send("cleared.", allowed_mentions=discord.AllowedMentions.none())

    def _status_view(self, *args, **kwargs) -> OwnedLayoutView:
        guild_id = kwargs.get("guild_id")
        text = ""
        if len(args) == 1:
            text = args[0]
        elif len(args) >= 2:
            if args[0] is None and isinstance(args[1], str):
                text = args[1]
                if len(args) >= 3 and guild_id is None:
                    guild_id = args[2]
            else:
                text = args[0]
                if guild_id is None:
                    guild_id = args[1]
        v = OwnedLayoutView()
        item = text if isinstance(text, ui.Item) else ui.TextDisplay(str(text))
        v.add_item(panel(guild_id, item))
        return v

    @commands.command(name="rsr", aliases=["resetservereactions"])
    @help_meta(
        usage="`.rsr`",
        desc="resets all reaction data for this server",
        section="Reactions",
        owner=True,
        examples=[".rsr"],
        params=[],
        note="owner only. requires button confirmation before executing",
    )
    async def reset_server_reactions(self, ctx):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not is_owner_or_creator(ctx):
            return await ctx.send("-# owner only", allowed_mentions=discord.AllowedMentions.none())
        view = ConfirmLayoutView(
            ctx.author.id,
            prompt="-# wipe all reaction data for this server?",
            guild_id=ctx.guild.id,
            timeout=30.0,
        )
        confirm_msg = await send_panel(ctx, view)
        await view.wait()
        if not view.value:
            text = "-# cancelled." if view.value is False else "-# timed out..."
            try:
                if view.interaction and not view.interaction.response.is_done():
                    await view.interaction.response.edit_message(view=self._status_view(text, ctx.guild.id))
                else:
                    await confirm_msg.edit(view=self._status_view(text, ctx.guild.id))
            except Exception:
                pass
            return

        try:
            if view.interaction and not view.interaction.response.is_done():
                await view.interaction.response.edit_message(view=self._status_view("-# resetting reactions...", ctx.guild.id))
            else:
                await confirm_msg.edit(view=self._status_view("-# resetting reactions...", ctx.guild.id))
        except Exception:
            pass

        for k in [key for key in self._react_buffer if key[0] == ctx.guild.id]:
            self._react_buffer.pop(k, None)
        def _del():
            with _react_lock:
                conn = _get_react_conn()
                conn.execute("DELETE FROM reaction_stats WHERE guild_id = ?", (ctx.guild.id,))
                conn.commit()
        await asyncio.to_thread(_del)
        status_view = self._status_view(f"-# cleared reactions for {ctx.guild.name.lower()}.", ctx.guild.id)
        try:
            if view.interaction and not view.interaction.response.is_done():
                await view.interaction.response.edit_message(view=status_view)
            else:
                await confirm_msg.edit(view=status_view)
        except Exception:
            try:
                await confirm_msg.edit(view=status_view)
            except Exception:
                pass
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except (discord.Forbidden, discord.HTTPException):
            pass

async def setup(bot: commands.Bot):
    await bot.add_cog(ReactionsCog(bot))
