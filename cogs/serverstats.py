"""
cogs/serverstats.py  —  Server statistics, leaderboards, and .serverinfo card
"""

import asyncio
import functools
import io
import logging
import os
import re
import sqlite3 as _sql
import threading
import time

import aiohttp
import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from discord import ui
from utils import DATA_DIR, get_embed_color, help_meta
from v2ui import (
    OwnedLayoutView,
    action_button,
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

SERVERSTATS_DB = f"{DATA_DIR}/serverstats.db"
os.makedirs(DATA_DIR, exist_ok=True)

# ── Font paths (JetBrains Mono preferred, fallback chain) ───────────
_FONT_REG_PATHS = [
    "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "arial.ttf",
]
_FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "arialbd.ttf",
]

# Wide-coverage fallback fonts for glyphs the main chain lacks (stylized
# unicode names, symbols, dingbats). Used per-glyph via _FontSet.
_FALLBACK_FONT_PATHS = [
    "/usr/share/fonts/truetype/unifont/unifont.ttf",
    "/usr/share/fonts/truetype/unifont/unifont_upper.ttf",
    "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf",
    "/usr/share/fonts/truetype/symbola/Symbola.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols-Medium.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]

# fontTools cmap lookup for reliable glyph coverage
try:
    from fontTools.ttLib import TTFont
    _FONTTOOLS_OK = True
except Exception:
    _FONTTOOLS_OK = False

_cmap_cache: dict[str, set[int]] = {}


def _font_cmap(path: str) -> set[int]:
    cm = _cmap_cache.get(path)
    if cm is None:
        cm = set()
        if _FONTTOOLS_OK:
            try:
                cm = set(TTFont(path, lazy=True).getBestCmap().keys())
            except Exception:
                cm = set()
        _cmap_cache[path] = cm
    return cm


class _FontSet:
    """Primary font + fallbacks. draw() picks a font per glyph so stylized
    unicode names render instead of tofu boxes."""

    def __init__(self, primary: ImageFont.ImageFont, primary_path: str, fallback_paths: list[str]):
        self.primary = primary
        self._primary_path = primary_path if os.path.isfile(primary_path) else ""
        self._paths = [pth for pth in fallback_paths if os.path.isfile(pth)]

    _ft_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

    def _fallback_font(self, pth: str) -> ImageFont.FreeTypeFont:
        key = (pth, self.primary.size)
        f = self._ft_cache.get(key)
        if f is None:
            try:
                f = ImageFont.truetype(pth, self.primary.size)
            except Exception:
                f = self.primary
            self._ft_cache[key] = f
        return f

    def pick(self, ch: str) -> ImageFont.ImageFont:
        cp = ord(ch)
        if cp < 128:
            return self.primary
        if _FONTTOOLS_OK and isinstance(self.primary, ImageFont.FreeTypeFont):
            # primary font wins unless it lacks the glyph
            if self._primary_path and cp not in _font_cmap(self._primary_path):
                for pth in self._paths:
                    if cp in _font_cmap(pth):
                        return self._fallback_font(pth)
        return self.primary

    def getlength(self, text: str) -> int:
        if not text:
            return 0
        if text.isascii() or not self._paths:
            return int(self.primary.getlength(text))
        return int(sum(self.pick(ch).getlength(ch) for ch in text))

    def getbbox(self, text: str) -> tuple[int, int, int, int]:
        if isinstance(self.primary, ImageFont.FreeTypeFont):
            asc, desc = self.primary.getmetrics()
        else:
            asc, desc = 20, 5
        return (0, -asc, self.getlength(text), desc)

    def getmetrics(self) -> tuple[int, int]:
        if isinstance(self.primary, ImageFont.FreeTypeFont):
            return self.primary.getmetrics()
        return (20, 5)

    def draw(self, draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, fill, anchor: str = None):
        x, y = xy
        if anchor in ("mm", "ms"):
            w = self.getlength(text)
            if anchor == "mm":
                x -= w / 2
                asc, desc = self.getmetrics()
                y -= (asc + desc) / 2
        elif anchor == "lm":
            asc, desc = self.getmetrics()
            y -= (asc + desc) / 2
        if text.isascii() or not isinstance(self.primary, ImageFont.FreeTypeFont) or not self._paths:
            draw.text((x, y), text, font=self.primary, fill=fill)
            return
        for ch in text:
            f = self.pick(ch)
            draw.text((x, y), ch, font=f, fill=fill)
            x += f.getlength(ch)


@functools.lru_cache(maxsize=128)
def _load_font(size: int, bold: bool = False) -> _FontSet:
    for p in (_FONT_BOLD_PATHS if bold else _FONT_REG_PATHS):
        if p.startswith("/") and not os.path.isfile(p):
            continue
        try:
            f = ImageFont.truetype(p, size)
            # PIL can resolve missing paths via fontconfig — use the REAL
            # resolved file (font.path) for cmap glyph checks
            real = getattr(f, "path", "") or p
            return _FontSet(f, real, list(_FALLBACK_FONT_PATHS))
        except Exception:
            continue
    for fp in _FALLBACK_FONT_PATHS:
        if fp.startswith("/") and not os.path.isfile(fp):
            continue
        try:
            return _FontSet(ImageFont.truetype(fp, size), fp, [])
        except Exception:
            continue
    return _FontSet(ImageFont.load_default(), "", [])


# ── Database ────────────────────────────────────────────────────────
_stats_conn: _sql.Connection | None = None
_react_conn_ro: _sql.Connection | None = None
_react_ro_lock = threading.Lock()
_stats_write_lock = asyncio.Lock()


def _matching_reaction_count(reactions, star_emoji: str) -> int:
    # handle custom emoji: star_emoji may be '<:name:id>' or unicode
    # for custom, compare emoji.id and name
    def _match(emoji):
        # custom emoji object has id
        if hasattr(emoji, 'id') and emoji.id:
            full = f"<{'a' if getattr(emoji, 'animated', False) else ''}:{emoji.name}:{emoji.id}>"
            if full == star_emoji or str(emoji) == star_emoji:
                return True
            # also match by name if config used name only
            if getattr(emoji, 'name', None) == star_emoji.strip('<>:'):
                return True
        # unicode: str and name are same char
        return str(emoji) == star_emoji or getattr(emoji, 'name', None) == star_emoji
    return sum(getattr(r, 'count', 0) or 0 for r in reactions if _match(getattr(r, 'emoji', '')))

def _get_conn() -> _sql.Connection:
    global _stats_conn
    if _stats_conn is None:
        _stats_conn = _sql.connect(SERVERSTATS_DB, check_same_thread=False, timeout=5.0)
        _stats_conn.execute("PRAGMA journal_mode=WAL")
        _stats_conn.execute("PRAGMA synchronous=NORMAL")
        _stats_conn.execute("PRAGMA busy_timeout=5000")
        _stats_conn.executescript("""
            CREATE TABLE IF NOT EXISTS message_counts (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                count    INTEGER DEFAULT 1,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS vc_time (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                total_seconds INTEGER DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS starboard_config (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                emoji TEXT NOT NULL DEFAULT '\u2b50',
                threshold INTEGER NOT NULL DEFAULT 1,
                protect INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS starboard_entries (
                guild_id    INTEGER NOT NULL,
                message_id  INTEGER NOT NULL,
                board_message_id INTEGER,
                PRIMARY KEY (guild_id, message_id)
            )
        """)
        # migrate old starboard_config rows lacking newer columns
        try:
            _stats_conn.executescript(
                "ALTER TABLE starboard_config ADD COLUMN emoji TEXT NOT NULL DEFAULT '\u2b50';"
            )
        except Exception:
            pass
        try:
            _stats_conn.executescript(
                "ALTER TABLE starboard_config ADD COLUMN threshold INTEGER NOT NULL DEFAULT 1;"
            )
        except Exception:
            pass
        try:
            _stats_conn.executescript(
                "ALTER TABLE starboard_config ADD COLUMN protect INTEGER NOT NULL DEFAULT 1;"
            )
        except Exception:
            pass
        try:
            _stats_conn.executescript(
                "ALTER TABLE starboard_entries ADD COLUMN board_message_id INTEGER;"
            )
        except Exception:
            pass
        _stats_conn.commit()
    return _stats_conn

# canonical starboard schema shared with tests
STARBOARD_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS starboard_config (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    emoji TEXT NOT NULL DEFAULT '\u2b50',
    threshold INTEGER NOT NULL DEFAULT 1,
    protect INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS starboard_entries (
    guild_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    board_message_id INTEGER,
    PRIMARY KEY (guild_id, message_id)
);
"""


def _should_ignore_star(*, reactor_id: int, author_id: int, protect: bool) -> bool:
    """CorwinBot semantics: self-stars and bot reactions never count."""
    if not protect:
        return False
    return reactor_id == author_id or reactor_id is None

def _get_react_conn_ro() -> _sql.Connection | None:
    """Cached read-only connection to reactions.db (best-effort — may not exist)."""
    global _react_conn_ro
    if _react_conn_ro is None:
        path = f"{DATA_DIR}/reactions.db"
        if not os.path.isfile(path):
            return None
        _react_conn_ro = _sql.connect(path, check_same_thread=False, timeout=5.0)
        _react_conn_ro.execute("PRAGMA query_only = ON")
        _react_conn_ro.execute("PRAGMA busy_timeout=5000")
    return _react_conn_ro


# ── Image helpers ───────────────────────────────────────────────────
def _circle_avatar(img_bytes: bytes, size: int) -> Image.Image:
    im = Image.open(io.BytesIO(img_bytes)).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out

def _progress_ago(t: int) -> str:
    """Format seconds into a human-readable '1h 23m' or '2d 5h' string."""
    if t < 60:
        return f"{t}s"
    m, s = divmod(t, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{d}d {h}h"

def _format_vc_duration(total_seconds: int) -> str:
    """Format VC total seconds into 'Xh Ym' display string."""
    if total_seconds < 60:
        return f"{total_seconds}s"
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


# ── Emoji helpers (twemoji for unicode, Discord CDN for custom) ─────
def _emoji_to_url(emoji_str: str) -> str | None:
    """Resolve emoji string → CDN PNG URL."""
    if not emoji_str:
        return None
    m = re.match(r"<(a?):(\w+):(\d+)>", emoji_str)
    if m:
        ext = "gif" if m.group(1) else "png"
        return f"https://cdn.discordapp.com/emojis/{m.group(3)}.{ext}?size=96"
    parts = []
    for c in emoji_str:
        cp = ord(c)
        if cp == 0xFE0F:  # variation selector
            continue
        # keep ZWJ (200D) and skin modifiers, but handle correctly
        parts.append(f"{cp:x}")
    # Special handling: remove duplicate trailing variation but keep ZWJ chain
    # If parts result empty due to all variation selectors, fallback
    if not parts:
        return None
    # No need to strip 200D; twemoji supports ZWJ sequences, but ensure lower case
    if not parts:
        return None
    return f"https://cdn.jsdelivr.net/gh/twitter/twemoji@latest/assets/72x72/{'-'.join(parts)}.png"

async def _fetch_emoji_bytes(url: str, session: aiohttp.ClientSession) -> bytes | None:
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
            if r.status == 200:
                return await r.read()
    except Exception:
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
            # Always convert to Black & White (grayscale)
            src_bw = ImageOps.grayscale(src).convert("RGB")
            src_bw = ImageEnhance.Brightness(src_bw).enhance(0.70)
            src_bw = ImageEnhance.Contrast(src_bw).enhance(1.15)
            # Cover fit without stretching or aspect distortion
            bg = ImageOps.fit(src_bw, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
            bg = bg.filter(ImageFilter.GaussianBlur(blur_radius))
        except Exception:
            bg = Image.new("RGB", (width, height), (8, 9, 12))
    else:
        bg = Image.new("RGB", (width, height), (8, 9, 12))

    # Deep dark charcoal overlay
    overlay = Image.new("RGB", (width, height), (5, 6, 8))
    bg = Image.blend(bg, overlay, dark_tint)

    grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(height):
        alpha = int(65 * (y / height))
        gd.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
    bg = Image.alpha_composite(bg.convert("RGBA"), grad)
    return bg


# ── Server info card renderer ───────────────────────────────────────
def _render_server_card(
    icon_bytes: bytes | None,
    banner_bytes: bytes | None,
    guild_name: str,
    member_count: int,
    bot_count: int,
    boost_level: int,
    created_str: str,
    emoji_img_bytes: bytes | None,
    emoji_count_text: str,
    top_reactor_val: str,
    top_chatter_val: str,
    top_vc_val: str,
) -> io.BytesIO:
    W, H = 1000, 450
    bg = _make_glass_backdrop(banner_bytes or icon_bytes, W, H, dark_tint=0.30, blur_radius=25)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 30
    # Translucent glass fill
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    title_font   = _load_font(36, bold=True)
    stat_font    = _load_font(22, bold=False)
    small_font   = _load_font(18, bold=False)
    header_font  = _load_font(24, bold=True)
    label_font   = _load_font(18, bold=False)
    value_font   = _load_font(22, bold=True)

    # ── Left: guild icon + name ──
    icon_size = 110
    if icon_bytes:
        try:
            icon_img = Image.open(io.BytesIO(icon_bytes)).convert("RGBA").resize(
                (icon_size, icon_size), Image.Resampling.LANCZOS
            )
            m = Image.new("L", (icon_size, icon_size), 0)
            ImageDraw.Draw(m).rounded_rectangle((0, 0, icon_size, icon_size), radius=22, fill=255)
            icon_img.putalpha(m)
            bg.paste(icon_img, (55, 50), icon_img)
            draw.rounded_rectangle((55, 50, 55 + icon_size, 50 + icon_size), radius=22, outline=(255, 255, 255, 50), width=1)
        except Exception:
            pass

    # Server name
    name_y = 50 + icon_size + 20
    title_font.draw(draw, (55, name_y), guild_name, fill=(255, 255, 255, 255))

    # Member / bot counts
    info_y = name_y + 50
    stat_font.draw(draw, (55, info_y), f"Members: {member_count:,}", fill=(225, 230, 240, 210))
    stat_font.draw(draw, (55, info_y + 32), f"Bots: {bot_count:,}", fill=(200, 205, 215, 180))
    stat_font.draw(draw, (55, info_y + 64), f"Boost Level: {boost_level}", fill=(180, 185, 195, 160))
    small_font.draw(draw, (55, info_y + 96), f"Created: {created_str}", fill=(150, 155, 165, 140))

    # Separator line
    sep_x = 340
    draw.line([(sep_x, 60), (sep_x, H - 50)], fill=(255, 255, 255, 30), width=1)

    # ── Right: top stats ──
    stat_x = 380
    stat_y = 70

    header_font.draw(draw, (stat_x, stat_y), "Top Stats", fill=(255, 255, 255, 245))
    draw.line([(stat_x, stat_y + 40), (W - 50, stat_y + 40)], fill=(255, 255, 255, 30), width=1)

    rows_y = stat_y + 65
    row_h = 70
    labels = ["Most Used Emoji", "Top Reactor", "Top Chatter", "Top VC User"]

    for i in range(4):
        y = rows_y + i * row_h
        label_font.draw(draw, (stat_x, y), labels[i], fill=(160, 165, 175, 180))

    val_y0 = rows_y + 24
    if emoji_img_bytes and emoji_count_text:
        ew, eh = 28, 28
        try:
            ei = Image.open(io.BytesIO(emoji_img_bytes)).convert("RGBA").resize((ew, eh), Image.Resampling.LANCZOS)
            bg.paste(ei, (stat_x, val_y0), ei)
        except Exception:
            pass
        value_font.draw(draw, (stat_x + ew + 6, val_y0), emoji_count_text, fill=(245, 248, 255, 240))
    else:
        value_font.draw(draw, (stat_x, val_y0), "No data yet", fill=(245, 248, 255, 240))

    for i, val in enumerate([top_reactor_val, top_chatter_val, top_vc_val], start=1):
        y = rows_y + 24 + i * row_h
        value_font.draw(draw, (stat_x, y), val, fill=(245, 248, 255, 240))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=92)
    buf.seek(0)
    return buf


# ── Leaderboard card renderer ───────────────────────────────────────
def _render_lb_card(
    user_avatar_bytes: bytes | None,
    title: str,
    subtitle: str,
    rows: list[tuple[int, str, int | str]],
    page_str: str,
    caller_avatar_bytes: bytes | None,
    caller_name: str,
    user_rank_text: str,
    unit: str = "",
) -> io.BytesIO:
    W = 900
    MAX_ROWS = 10
    H = 1100
    if rows:
        n = min(len(rows), MAX_ROWS)
        H = 320 + n * 60 + 180
        H = max(H, 700)

    # Clean Black & White backdrop clearly visible through glass
    bg = _make_glass_backdrop(user_avatar_bytes, W, H, dark_tint=0.32, blur_radius=28)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 45
    # Translucent glass fill so background shows through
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

    title_font.draw(draw, (85, 75), title, fill=(255, 255, 255, 255))
    subtitle_font.draw(draw, (85, 135), subtitle, fill=(180, 185, 195, 200))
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
            while name_disp and name_font.getlength(name_disp + "\u2026") > max_w:
                name_disp = name_disp[:-1]
            name_disp = (name_disp + "\u2026") if name_disp else "\u2026"
        name_font.draw(draw, (name_x, y), name_disp, fill=(235, 240, 248, 230))

        if isinstance(count, str):
            count_str = count
        else:
            count_str = f"{count:,}{unit}"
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


# ── Paginated leaderboard view ──────────────────────────────────────
class LBPageView(OwnedLayoutView):
    def __init__(self, bot, ctx, rows, title, subtitle, unit="", per_page=10):
        self.bot = bot
        self.ctx = ctx
        self.rows = rows
        self.title = title
        self.subtitle = subtitle
        self.unit = unit
        self.per_page = per_page
        self.page = 0
        self.total = max(1, (len(rows) - 1) // per_page + 1)
        self.user_avatar_bytes: bytes | None = None
        self.guild_id = ctx.guild.id if getattr(ctx, "guild", None) else None
        super().__init__(author_id=ctx.author.id, timeout=120)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.prev_btn = action_button("‹", lambda i: self.prev(i, self.prev_btn), disabled=(self.page <= 0))
        self.page_btn = action_button(f"page {self.page + 1}/{self.total}", None, disabled=True)
        self.next_btn = action_button("›", lambda i: self.next(i, self.next_btn), disabled=(self.page + 1 >= self.total))
        self.add_item(
            panel(
                self.guild_id,
                ui.MediaGallery(discord.MediaGalleryItem(media="attachment://leaderboard.png")),
                ui.ActionRow(self.prev_btn, self.page_btn, self.next_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("-# not yours", ephemeral=True)
            return False
        if interaction.guild and self.ctx.guild and interaction.guild.id != self.ctx.guild.id:
            await interaction.response.send_message("-# this leaderboard is for another server", ephemeral=True)
            return False
        return True

    async def fetch_assets(self):
        async with aiohttp.ClientSession() as s:
            self.user_avatar_bytes = await self._fetch(s, self.ctx.author.display_avatar.url)

    async def _fetch(self, session: aiohttp.ClientSession, url: str) -> bytes | None:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    return await r.read()
        except Exception:
            return None

    def _resolve_name(self, user_id: int) -> str:
        if self.ctx.guild:
            m = self.ctx.guild.get_member(user_id)
            if m:
                return m.display_name
        return f"user-{user_id}"

    def _user_rank_text(self) -> str:
        rank = next(
            (i + 1 for i, (uid, _) in enumerate(self.rows) if uid == self.ctx.author.id),
            None,
        )
        if rank is None:
            return "unranked"
        count = self.rows[rank - 1][1]
        if isinstance(count, str):
            return f"#{rank} · {count}"
        unit = f" {self.unit.strip()}" if self.unit else ""
        return f"#{rank} · {count:,}{unit}"

    async def render_file(self) -> discord.File:
        start = self.page * self.per_page
        chunk = self.rows[start:start + self.per_page]
        named = [(rank, self._resolve_name(uid), count)
                 for rank, (uid, count) in enumerate(chunk, start=start + 1)]
        page_str = f"page {self.page + 1}/{self.total}  ·  {len(self.rows)} ranked"
        buf = await asyncio.to_thread(
            _render_lb_card,
            self.user_avatar_bytes,
            self.title,
            self.subtitle,
            named,
            page_str,
            self.user_avatar_bytes,
            self.ctx.author.display_name,
            self._user_rank_text(),
            self.unit,
        )
        return discord.File(fp=buf, filename="leaderboard.png")

    async def _refresh_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            file = await self.render_file()
            self.rebuild()
            await interaction.message.edit(attachments=[file], view=self)
        except Exception as e:
            log.warning("leaderboard refresh failed: %s", e)

    async def prev(self, interaction: discord.Interaction, _btn=None):
        if self.page > 0:
            self.page -= 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    async def next(self, interaction: discord.Interaction, _btn=None):
        if self.page + 1 < self.total:
            self.page += 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    async def on_timeout(self):
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

# ── Emoji usage leaderboard (reaction_stats based) ──────────────────
_emoji_img_cache: dict[str, bytes] = {}
_EMOJI_CACHE_MAX = 200


def _render_emoji_card(
    icon_bytes: bytes | None,
    title: str,
    subtitle: str,
    rows: list[tuple[int, str, bytes | None, int]],
    page_str: str,
    bot_avatar_bytes: bytes | None,
    user_rank_text: str,
) -> io.BytesIO:
    W = 900
    MAX_ROWS = 10
    H = 1100
    if rows:
        n = min(len(rows), MAX_ROWS)
        H = 320 + n * 70 + 180  # row_h = 70
        H = max(H, 700)
    bg = _make_glass_backdrop(icon_bytes, W, H, dark_tint=0.58, blur_radius=30)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 50
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=35, fill=(0, 0, 0, 115))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=35, outline=(255, 255, 255, 45), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 80), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    title_font    = _load_font(44, bold=True)
    subtitle_font = _load_font(24, bold=False)
    rank_font     = _load_font(30, bold=True)
    name_font     = _load_font(30, bold=False)
    count_font    = _load_font(30, bold=True)
    footer_font   = _load_font(20, bold=False)
    footer_bold   = _load_font(20, bold=True)

    title_font.draw(draw, (90, 80), title, fill=(255, 255, 255, 255))
    subtitle_font.draw(draw, (90, 140), subtitle, fill=(255, 255, 255, 170))
    draw.line([(90, 200), (W - 90, 200)], fill=(255, 255, 255, 60), width=1)

    start_y = 230
    row_h   = 70
    rank_x  = 90
    emoji_x = 170
    name_x  = 250
    count_x = W - 90

    tints = {
        1: (255, 215, 64, 255),
        2: (200, 200, 210, 255),
        3: (205, 127, 50, 255),
    }

    for i, (rank, name, img_bytes, count) in enumerate(rows[:MAX_ROWS]):
        y = start_y + i * row_h
        rank_color = tints.get(rank, (255, 255, 255, 235))
        rank_font.draw(draw, (rank_x, y), f"{rank}.", fill=rank_color)

        if img_bytes:
            try:
                e = _circle_avatar(img_bytes, 44)
                bg.paste(e, (emoji_x, y - 2), e)
            except Exception:
                pass

        name_disp = name
        max_w = (count_x - 90) - name_x
        if name_font.getlength(name_disp) > max_w:
            while name_disp and name_font.getlength(name_disp + "\u2026") > max_w:
                name_disp = name_disp[:-1]
            name_disp = (name_disp + "\u2026") if name_disp else "\u2026"
        name_font.draw(draw, (name_x, y), name_disp, fill=(255, 255, 255, 220))

        count_str = f"{count:,} uses"
        cw = count_font.getlength(count_str)
        count_font.draw(draw, (count_x - cw, y), count_str, fill=rank_color)

    footer_y = H - 130
    draw.line([(90, footer_y), (W - 90, footer_y)], fill=(255, 255, 255, 50), width=1)
    if bot_avatar_bytes:
        try:
            av = _circle_avatar(bot_avatar_bytes, 40)
            bg.paste(av, (90, footer_y + 22), av)
        except Exception:
            pass
    footer_font.draw(draw, (144, footer_y + 20), user_rank_text, fill=(255, 255, 255, 160))

    pw = footer_font.getlength(page_str)
    footer_font.draw(draw, (W - 90 - pw, footer_y + 28), page_str, fill=(255, 255, 255, 160))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", quality=92)
    buf.seek(0)
    return buf


def _emoji_display_name(emoji_str: str) -> str:
    m = re.match(r"<(a?):(\w+):\d+>", emoji_str)
    if m:
        return f":{m.group(2)}:"
    return emoji_str


class EmojiLBView(OwnedLayoutView):
    def __init__(self, bot, ctx, emoji_counts: list[tuple[str, int]], title, subtitle, per_page=10):
        self.bot = bot
        self.ctx = ctx
        self.emoji_counts = emoji_counts
        self.title = title
        self.subtitle = subtitle
        self.per_page = per_page
        self.page = 0
        self.total = max(1, (len(emoji_counts) - 1) // per_page + 1)
        self.icon_bytes: bytes | None = None
        self.bot_avatar_bytes: bytes | None = None
        self.guild_id = ctx.guild.id if getattr(ctx, "guild", None) else None
        super().__init__(author_id=ctx.author.id, timeout=120)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        self.prev_btn = action_button("‹", lambda i: self.prev(i, self.prev_btn), disabled=(self.page <= 0))
        self.page_btn = action_button(f"page {self.page + 1}/{self.total}", None, disabled=True)
        self.next_btn = action_button("›", lambda i: self.next(i, self.next_btn), disabled=(self.page + 1 >= self.total))
        self.add_item(
            panel(
                self.guild_id,
                ui.MediaGallery(discord.MediaGalleryItem(media="attachment://emoji_leaderboard.png")),
                ui.ActionRow(self.prev_btn, self.page_btn, self.next_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("-# not yours", ephemeral=True)
            return False
        if interaction.guild and self.ctx.guild and interaction.guild.id != self.ctx.guild.id:
            await interaction.response.send_message("-# this leaderboard is for another server", ephemeral=True)
            return False
        return True

    async def fetch_assets(self):
        guild_icon_url = self.ctx.guild.icon.url if self.ctx.guild and self.ctx.guild.icon else self.bot.user.display_avatar.url
        async with aiohttp.ClientSession() as s:
            tasks = [
                self._fetch(s, guild_icon_url),
                self._fetch(s, self.ctx.author.display_avatar.url),
            ]
            results = await asyncio.gather(*tasks)
            self.icon_bytes = results[0]
            self.bot_avatar_bytes = results[1]

    async def _fetch(self, session: aiohttp.ClientSession, url: str) -> bytes | None:
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status == 200:
                    return await r.read()
        except Exception:
            return None

    async def _emoji_images(self, page_emojis: list[str]) -> dict[str, bytes | None]:
        out: dict[str, bytes | None] = {}
        need: list[str] = []
        for e in page_emojis:
            if e in _emoji_img_cache:
                out[e] = _emoji_img_cache[e]
            else:
                need.append(e)
        if need:
            sem = asyncio.Semaphore(5)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
                async def _get(e):
                    async with sem:
                        url = _emoji_to_url(e)
                        if not url:
                            return e, None
                        try:
                            b = await _fetch_emoji_bytes(url, s)
                        except Exception:
                            b = None
                        return e, b
                results = await asyncio.gather(*[_get(e) for e in need])
                for e, b in results:
                    out[e] = b
                    if b and len(_emoji_img_cache) < _EMOJI_CACHE_MAX:
                        _emoji_img_cache[e] = b
        return out

    async def render_file(self) -> discord.File:
        start = self.page * self.per_page
        chunk = self.emoji_counts[start:start + self.per_page]
        imgs = await self._emoji_images([e for e, _ in chunk])
        named = [
            (rank, _emoji_display_name(e), imgs.get(e), count)
            for rank, (e, count) in enumerate(chunk, start=start + 1)
        ]
        page_str = f"page {self.page + 1}/{self.total}  ·  {len(self.emoji_counts)} emoji"
        rank_text = f"top {len(self.emoji_counts)} most reacted emoji in /{self.ctx.guild.name}"
        buf = await asyncio.to_thread(
            _render_emoji_card,
            self.icon_bytes,
            self.title,
            self.subtitle,
            named,
            page_str,
            self.bot_avatar_bytes,
            rank_text,
        )
        return discord.File(fp=buf, filename="emoji_leaderboard.png")

    async def _refresh_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            file = await self.render_file()
            self.rebuild()
            await interaction.message.edit(attachments=[file], view=self)
        except Exception as e:
            log.warning("emoji leaderboard refresh failed: %s", e)

    async def prev(self, interaction: discord.Interaction, _btn=None):
        if self.page > 0:
            self.page -= 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    async def next(self, interaction: discord.Interaction, _btn=None):
        if self.page + 1 < self.total:
            self.page += 1
            await self._refresh_page(interaction)
        else:
            await interaction.response.defer()

    async def on_timeout(self):
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


# ── Starboard Configuration V2 ─────────────────────────────────────
class StarboardEmojiModal(ui.Modal, title="starboard emoji"):
    emoji_input = ui.TextInput(label="reaction emoji", placeholder="⭐", max_length=50)

    def __init__(self, view: "StarboardConfigView"):
        super().__init__()
        self.view = view
        self.emoji_input.default = self.view.emoji

    async def on_submit(self, interaction: discord.Interaction):
        val = self.emoji_input.value.strip()
        if not val:
            return await interaction.response.send_message("-# emoji cannot be empty", ephemeral=True)
        self.view.emoji = val
        await self.view._save_config()
        self.view.rebuild()
        await refresh(interaction, self.view)


class StarboardThresholdModal(ui.Modal, title="starboard threshold"):
    threshold_input = ui.TextInput(label="minimum reaction count", placeholder="1", max_length=4)

    def __init__(self, view: "StarboardConfigView"):
        super().__init__()
        self.view = view
        self.threshold_input.default = str(self.view.threshold)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            val = int(self.threshold_input.value.strip())
            if val < 1:
                raise ValueError
        except ValueError:
            return await interaction.response.send_message("-# threshold must be at least 1", ephemeral=True)
        self.view.threshold = val
        await self.view._save_config()
        self.view.rebuild()
        await refresh(interaction, self.view)


class StarboardConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, guild: discord.Guild):
        super().__init__(author_id=author_id, timeout=180)
        self.guild = guild
        conn = _get_conn()
        existing = conn.execute(
            "SELECT channel_id, emoji, threshold, protect FROM starboard_config WHERE guild_id = ?",
            (guild.id,),
        ).fetchone()
        if existing:
            self.channel_id = existing[0]
            self.emoji = existing[1] or "⭐"
            self.threshold = existing[2] or 1
            self.protect = int(existing[3]) if len(existing) > 3 else 1
        else:
            self.channel_id = None
            self.emoji = "⭐"
            self.threshold = 1
            self.protect = 1
        self.rebuild()

    async def _save_config(self) -> None:
        if self.channel_id is None:
            return
        conn = _get_conn()
        async with _stats_write_lock:
            conn.execute(
                "INSERT OR REPLACE INTO starboard_config (guild_id, channel_id, emoji, threshold, protect) VALUES (?, ?, ?, ?, ?)",
                (self.guild.id, self.channel_id, self.emoji, self.threshold, self.protect),
            )
            conn.commit()

    def rebuild(self) -> None:
        self.clear_items()
        ch_label = f"<#{self.channel_id}>" if self.channel_id else "none"
        protect_on = bool(self.protect)

        top_row = title_row(
            "**starboard configuration**",
            accessory=toggle_button(protect_on, self._on_toggle_protect, text="on" if protect_on else "off"),
        )

        ch_select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select starboard channel...",
        )
        ch_select.callback = self._on_channel_select

        emoji_btn = action_button("edit emoji", self._on_edit_emoji)
        thresh_btn = action_button("edit threshold", self._on_edit_threshold)

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ui.TextDisplay(f"**channel**: {ch_label}\n-# channel where starred messages are posted"),
            ui.ActionRow(ch_select),
            sep(),
            setting_row(f"**emoji**: {self.emoji}", "reaction emoji to track", accessory=emoji_btn),
            setting_row(f"**threshold**: {self.threshold}", "minimum reactions required", accessory=thresh_btn),
        )
        self.add_item(container)

    async def _on_toggle_protect(self, interaction: discord.Interaction):
        self.protect = 0 if self.protect else 1
        await self._save_config()
        self.rebuild()
        await refresh(interaction, self)

    async def _on_channel_select(self, interaction: discord.Interaction):
        select_item = interaction.data.get("values", [])
        if select_item:
            self.channel_id = int(select_item[0])
            await self._save_config()
        self.rebuild()
        await refresh(interaction, self)

    async def _on_edit_emoji(self, interaction: discord.Interaction):
        await interaction.response.send_modal(StarboardEmojiModal(self))

    async def _on_edit_threshold(self, interaction: discord.Interaction):
        await interaction.response.send_modal(StarboardThresholdModal(self))


# ── Cog ─────────────────────────────────────────────────────────────
COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Server info cards, message activity & voice leaderboards.",
}

class ServerStatsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._vc_join_times: dict[int, dict[int, float]] = {}
        self._msg_buffer: dict[tuple[int, int], int] = {}
        self._starboard_inflight: set[tuple[int, int]] = set()
        self._msg_flush_task: asyncio.Task | None = None
        self._http_session: aiohttp.ClientSession | None = None

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self._vc_join_times.pop(guild.id, None)
        for key in [k for k in self._msg_buffer if k[0] == guild.id]:
            self._msg_buffer.pop(key, None)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        # flush pending VC time for leaving members
        joins = self._vc_join_times.get(member.guild.id, {})
        if member.id in joins:
            elapsed = int(time.time() - joins.pop(member.id))
            if elapsed > 0:
                try:
                    async with _stats_write_lock:
                        conn = _get_conn()
                        conn.execute(
                            "INSERT INTO vc_time (guild_id, user_id, total_seconds) VALUES (?, ?, ?) "
                            "ON CONFLICT(guild_id, user_id) DO UPDATE SET total_seconds = total_seconds + ?",
                            (member.guild.id, member.id, elapsed, elapsed),
                        )
                        conn.commit()
                except Exception:
                    pass

    async def cog_load(self):
        _get_conn()
        # bot.guilds is empty until the gateway connects (cog_load runs before
        # bot.start) — seed VC join times as a background task after ready,
        # otherwise members already in VC at restart silently lose their session
        self._vc_seed_task = asyncio.create_task(self._seed_vc_join_times())
        self._msg_flush_task = asyncio.create_task(self._msg_flush_loop())

    async def _get_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession()
        return self._http_session

    async def _msg_flush_loop(self) -> None:
        await self.bot.wait_until_ready()
        while True:
            try:
                await asyncio.sleep(12)
                await self.flush_msg_buffer()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning(f"[serverstats] message flush loop error: {e}")

    @staticmethod
    def _flush_msg_sync(items: list[tuple[int, int, int]]) -> None:
        conn = _get_conn()
        conn.executemany(
            "INSERT INTO message_counts (guild_id, user_id, count) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET count = count + excluded.count",
            items,
        )
        conn.commit()

    async def flush_msg_buffer(self) -> None:
        if not self._msg_buffer:
            return
        pending = self._msg_buffer
        self._msg_buffer = {}
        items = [(gid, uid, cnt) for (gid, uid), cnt in pending.items() if cnt > 0]
        if not items:
            return
        try:
            async with _stats_write_lock:
                await asyncio.to_thread(self._flush_msg_sync, items)
        except Exception as e:
            for key, cnt in pending.items():
                self._msg_buffer[key] = self._msg_buffer.get(key, 0) + cnt
            log.warning(f"[serverstats] flush_msg_buffer failed, restored {len(items)} rows: {e}")

    async def _seed_vc_join_times(self) -> None:
        await self.bot.wait_until_ready()
        for guild in self.bot.guilds:
            # ensure chunked for large guilds
            if not guild.chunked:
                try:
                    await guild.chunk(cache=True)
                except Exception:
                    pass
            for vc in guild.voice_channels:
                try:
                    members = vc.members
                except Exception:
                    continue
                for member in members:
                    if not member.bot:
                        self._vc_join_times.setdefault(guild.id, {})[member.id] = time.time()

    async def cog_unload(self) -> None:
        if getattr(self, "_vc_seed_task", None) and not self._vc_seed_task.done():
            self._vc_seed_task.cancel()
        if getattr(self, "_msg_flush_task", None) and not self._msg_flush_task.done():
            self._msg_flush_task.cancel()
        await self.flush_msg_buffer()
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
        self._vc_join_times.clear()

    # ── Listeners ────────────────────────────────────────────────────
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is None:
            return
        key = (message.guild.id, message.author.id)
        self._msg_buffer[key] = self._msg_buffer.get(key, 0) + 1

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        guild_id = member.guild.id
        user_id = member.id

        if before.channel is None and after.channel is not None:
            self._vc_join_times.setdefault(guild_id, {})[user_id] = time.time()
        elif after.channel is None or before.channel != after.channel:
            joins = self._vc_join_times.get(guild_id, {})
            if user_id in joins:
                elapsed = int(time.time() - joins.pop(user_id))
                if elapsed > 0:
                    async with _stats_write_lock:
                        conn = _get_conn()
                        conn.execute(
                            "INSERT INTO vc_time (guild_id, user_id, total_seconds) VALUES (?, ?, ?) "
                            "ON CONFLICT(guild_id, user_id) DO UPDATE SET total_seconds = total_seconds + ?",
                            (guild_id, user_id, elapsed, elapsed),
                        )
                        conn.commit()
            if after.channel is not None:
                self._vc_join_times.setdefault(guild_id, {})[user_id] = time.time()

    # ── Data helpers ─────────────────────────────────────────────────
    @staticmethod
    def _get_msg_top(guild_id: int, limit: int = 1):
        # use separate connection for reads to avoid writer lock contention; retry on locked
        import sqlite3
        for _ in range(3):
            try:
                conn = _sql.connect(SERVERSTATS_DB, check_same_thread=False, timeout=5.0)
                try:
                    conn.execute("PRAGMA query_only = ON")
                    return conn.execute(
                        "SELECT user_id, count FROM message_counts WHERE guild_id = ? ORDER BY count DESC LIMIT ?",
                        (guild_id, limit),
                    ).fetchall()
                finally:
                    conn.close()
            except _sql.OperationalError as e:
                if "locked" in str(e).lower():
                    import time as _t
                    _t.sleep(0.1)
                    continue
                raise
        # fallback to shared conn
        conn = _get_conn()
        return conn.execute(
            "SELECT user_id, count FROM message_counts WHERE guild_id = ? ORDER BY count DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()

    @staticmethod
    def _get_vc_top(guild_id: int, limit: int = 1):
        import sqlite3
        for _ in range(3):
            try:
                conn = _sql.connect(SERVERSTATS_DB, check_same_thread=False, timeout=5.0)
                try:
                    conn.execute("PRAGMA query_only = ON")
                    return conn.execute(
                        "SELECT user_id, total_seconds FROM vc_time WHERE guild_id = ? ORDER BY total_seconds DESC LIMIT ?",
                        (guild_id, limit),
                    ).fetchall()
                finally:
                    conn.close()
            except _sql.OperationalError as e:
                if "locked" in str(e).lower():
                    import time as _t
                    _t.sleep(0.1)
                    continue
                raise
        conn = _get_conn()
        return conn.execute(
            "SELECT user_id, total_seconds FROM vc_time WHERE guild_id = ? ORDER BY total_seconds DESC LIMIT ?",
            (guild_id, limit),
        ).fetchall()

    @staticmethod
    def _get_emoji_top(guild_id: int):
        try:
            with _react_ro_lock:
                conn = _get_react_conn_ro()
                if conn is None:
                    return None
                return conn.execute(
                    "SELECT emoji, SUM(count) as total FROM reaction_stats "
                    "WHERE guild_id = ? GROUP BY emoji ORDER BY total DESC LIMIT 1",
                    (guild_id,),
                ).fetchone()
        except Exception:
            return None

    @staticmethod
    def _get_top_reactor(guild_id: int):
        try:
            with _react_ro_lock:
                conn = _get_react_conn_ro()
                if conn is None:
                    return None
                return conn.execute(
                    "SELECT user_id, SUM(count) as total FROM reaction_stats "
                    "WHERE guild_id = ? GROUP BY user_id ORDER BY total DESC LIMIT 1",
                    (guild_id,),
                ).fetchone()
        except Exception:
            return None

    @staticmethod
    def _get_emoji_lb(guild_id: int, limit: int = 30):
        with _react_ro_lock:
            conn = _get_react_conn_ro()
            if conn is None:
                return None
            return conn.execute(
                "SELECT emoji, SUM(count) as total FROM reaction_stats "
                "WHERE guild_id = ? GROUP BY emoji ORDER BY total DESC LIMIT ?",
                (guild_id, limit),
            ).fetchall()

    def _get_msg_total(self, guild_id: int) -> int:
        try:
            conn = _sql.connect(SERVERSTATS_DB, check_same_thread=False, timeout=5.0)
            try:
                conn.execute("PRAGMA query_only = ON")
                row = conn.execute("SELECT SUM(count) FROM message_counts WHERE guild_id = ?", (guild_id,)).fetchone()
                return row[0] or 0 if row else 0
            finally:
                conn.close()
        except Exception:
            try:
                row = _get_conn().execute("SELECT SUM(count) FROM message_counts WHERE guild_id = ?", (guild_id,)).fetchone()
                return row[0] or 0 if row else 0
            except Exception:
                return 0

    # ── Starboard ─────────────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if payload.guild_id is None:
            return

        conn = _get_conn()
        row = conn.execute(
            "SELECT channel_id, emoji, threshold, protect FROM starboard_config WHERE guild_id = ?",
            (payload.guild_id,),
        ).fetchone()
        if row is None:
            return
        channel_id, star_emoji, threshold, protect = row

        if str(payload.emoji) != star_emoji and payload.emoji.name != star_emoji:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        channel = guild.get_channel(payload.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return

        # self-star / bot-reaction protection (CorwinBot semantics)
        reactor = guild.get_member(payload.user_id)
        if reactor is not None and reactor.bot:
            return
        try:
            msg = await channel.fetch_message(payload.message_id)
        except Exception:
            return

        if bool(protect) and _should_ignore_star(
            reactor_id=payload.user_id, author_id=msg.author.id, protect=True
        ):
            return

        star_count = _matching_reaction_count(msg.reactions, star_emoji)

        # already claimed? → live footer update instead of a duplicate post
        async with _stats_write_lock:
            entry = conn.execute(
                "SELECT board_message_id FROM starboard_entries WHERE guild_id = ? AND message_id = ?",
                (payload.guild_id, payload.message_id),
            ).fetchone()
        if entry is not None:
            board_msg_id = entry[0]
            if board_msg_id and star_count >= threshold:
                star_channel = guild.get_channel(channel_id)
                if star_channel is not None:
                    try:
                        board_msg = await star_channel.fetch_message(int(board_msg_id))
                        e = board_msg.embeds[0] if board_msg.embeds else None
                        if e is not None:
                            e.set_footer(text=f"{star_emoji} {star_count} \u00b7 {msg.author.id}")
                            await board_msg.edit(embed=e)
                    except Exception:
                        pass
            return

        if star_count < threshold:
            return

        key = (payload.guild_id, payload.message_id)
        if key in self._starboard_inflight:
            return

        star_channel = guild.get_channel(channel_id)
        if star_channel is None:
            return

        embed = discord.Embed(
            description=msg.content or "\u200b",
            color=get_embed_color(guild.id),
            timestamp=msg.created_at,
        )
        embed.set_author(
            name=msg.author.display_name,
            icon_url=msg.author.display_avatar.url,
        )
        if msg.attachments:
            first = msg.attachments[0]
            if first.content_type and first.content_type.startswith("image/"):
                embed.set_image(url=first.url)
        embed.add_field(
            name="Source",
            value=f"[jump to message]({msg.jump_url}) in #{channel.name}",
            inline=False,
        )
        embed.set_footer(text=f"{star_emoji} {star_count} \u00b7 {msg.author.id}")

        self._starboard_inflight.add(key)
        try:
            async with _stats_write_lock:
                already = conn.execute(
                    "SELECT board_message_id FROM starboard_entries WHERE guild_id = ? AND message_id = ?",
                    key,
                ).fetchone()
            if already is not None:
                return
            try:
                posted = await star_channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                return
            async with _stats_write_lock:
                conn.execute(
                    "INSERT OR IGNORE INTO starboard_entries (guild_id, message_id, board_message_id) VALUES (?, ?, ?)",
                    (payload.guild_id, payload.message_id, posted.id),
                )
                conn.commit()
        finally:
            self._starboard_inflight.discard(key)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        """Live update + floor semantics: falling below threshold removes the post
        and frees the claim so a future re-cross can re-post (corwinbot parity)."""
        if payload.guild_id is None:
            return
        conn = _get_conn()
        row = conn.execute(
            "SELECT channel_id, emoji, threshold FROM starboard_config WHERE guild_id = ?",
            (payload.guild_id,),
        ).fetchone()
        if row is None:
            return
        channel_id, star_emoji, threshold = row
        if str(payload.emoji) != star_emoji and payload.emoji.name != star_emoji:
            return
        async with _stats_write_lock:
            entry = conn.execute(
                "SELECT board_message_id FROM starboard_entries WHERE guild_id = ? AND message_id = ?",
                (payload.guild_id, payload.message_id),
            ).fetchone()
        if entry is None or not entry[0]:
            return
        guild = self.bot.get_guild(payload.guild_id)
        channel = guild.get_channel(payload.channel_id) if guild else None
        if channel is None:
            return
        try:
            msg = await channel.fetch_message(payload.message_id)
        except Exception:
            return
        star_count = _matching_reaction_count(msg.reactions, star_emoji)
        star_channel = guild.get_channel(channel_id) if guild else None
        if star_count < threshold and star_channel is not None:
            try:
                board_msg = await star_channel.fetch_message(int(entry[0]))
                await board_msg.delete()
            except Exception:
                pass
            async with _stats_write_lock:
                conn.execute(
                    "DELETE FROM starboard_entries WHERE guild_id = ? AND message_id = ?",
                    (payload.guild_id, payload.message_id),
                )
                conn.commit()
            return
        if star_channel is None:
            return
        try:
            board_msg = await star_channel.fetch_message(int(entry[0]))
            e = board_msg.embeds[0] if board_msg.embeds else None
            if e is not None:
                e.set_footer(text=f"{star_emoji} {star_count} \u00b7 {msg.author.id}")
                await board_msg.edit(embed=e)
        except Exception:
            pass

    @commands.group(name="starboard", invoke_without_command=True)
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.starboard #channel [emoji] [threshold]`\n`.starboard emoji <emoji>`\n`.starboard threshold 5`\n`.starboard protect on|off`",
        desc="Manages the starboard: set channel, emoji, threshold, and self-star protection.",
        section="Server Stats",
        staff=True,
        examples=[".starboard #starboard ✦ 3", ".starboard emoji :skull:", ".starboard threshold 5"],
        params=[
            {"name": "channel", "type": "discord.TextChannel", "required": False, "desc": "The channel to use as starboard."},
            {"name": "emoji", "type": "str", "required": False, "desc": "Reaction emoji to track."},
            {"name": "threshold", "type": "int", "required": False, "desc": "Number of reactions required to appear on starboard."},
        ],
        note="Admin only. Subcommands: `emoji`, `threshold`.",
    )
    async def starboard(self, ctx: commands.Context, channel: discord.TextChannel = None, emoji: str = None, threshold: int = None):
        if channel is None:
            return await ctx.send("-# `.starboard #channel [emoji] [threshold]` — or `.starboard emoji <emoji>` / `.starboard threshold 5`")
        conn = _get_conn()
        existing = conn.execute(
            "SELECT emoji, threshold, protect FROM starboard_config WHERE guild_id = ?",
            (ctx.guild.id,),
        ).fetchone()
        final_emoji = emoji or (existing[0] if existing else "\u2b50")
        final_threshold = threshold if threshold is not None else (existing[1] if existing else 1)
        final_protect = int(existing[2]) if existing and len(existing) > 2 else 1
        async with _stats_write_lock:
            conn.execute(
                "INSERT OR REPLACE INTO starboard_config (guild_id, channel_id, emoji, threshold, protect) VALUES (?, ?, ?, ?, ?)",
                (ctx.guild.id, channel.id, final_emoji, final_threshold, final_protect),
            )
            conn.commit()
        await ctx.send(f"-# ✦ starboard set to {channel.mention} \u00b7 emoji: {final_emoji} \u00b7 threshold: {final_threshold}")

    @starboard.command(name="emoji")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.starboard emoji <emoji>`",
        desc="Changes the reaction emoji the starboard watches for.",
        section="Server Stats",
        staff=True,
        examples=[".starboard emoji :skull:", ".starboard emoji ✦"],
        params=[
            {"name": "emoji", "type": "str", "required": True, "desc": "The emoji to track for starboard entries."},
        ],
        note="Admin only. A starboard channel must be set first.",
    )
    async def starboard_emoji(self, ctx: commands.Context, emoji: str):
        conn = _get_conn()
        existing = conn.execute(
            "SELECT channel_id, threshold, protect FROM starboard_config WHERE guild_id = ?",
            (ctx.guild.id,),
        ).fetchone()
        if not existing:
            return await ctx.send("set a channel first with `.starboard #channel`")
        channel_id, threshold, protect = existing
        async with _stats_write_lock:
            conn.execute(
                "INSERT OR REPLACE INTO starboard_config (guild_id, channel_id, emoji, threshold, protect) VALUES (?, ?, ?, ?, ?)",
                (ctx.guild.id, channel_id, emoji, threshold, int(protect)),
            )
            conn.commit()
        await ctx.send(f"-# ✦ starboard emoji changed to {emoji}")

    @starboard.command(name="threshold")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.starboard threshold <number>`",
        desc="Sets the minimum reactions needed for a message to appear on the starboard.",
        section="Server Stats",
        staff=True,
        examples=[".starboard threshold 3", ".starboard threshold 5"],
        params=[
            {"name": "threshold", "type": "int", "required": True, "desc": "Minimum reaction count (must be at least 1)."},
        ],
        note="Admin only. A starboard channel must be set first.",
    )
    async def starboard_threshold(self, ctx: commands.Context, threshold: int):
        if threshold < 1:
            return await ctx.send("threshold must be at least 1")
        conn = _get_conn()
        existing = conn.execute(
            "SELECT channel_id, emoji, protect FROM starboard_config WHERE guild_id = ?",
            (ctx.guild.id,),
        ).fetchone()
        if not existing:
            return await ctx.send("set a channel first with `.starboard #channel`")
        channel_id, emoji, protect = existing
        async with _stats_write_lock:
            conn.execute(
                "INSERT OR REPLACE INTO starboard_config (guild_id, channel_id, emoji, threshold, protect) VALUES (?, ?, ?, ?, ?)",
                (ctx.guild.id, channel_id, emoji, threshold, int(protect)),
            )
            conn.commit()
        await ctx.send(f"-# ✦ starboard threshold set to {threshold}")

    @starboard.command(name="protect")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.starboard protect on|off`",
        desc="Blocks self-stars and bot reactions from counting toward the starboard.",
        section="Server Stats",
        staff=True,
        examples=[".starboard protect on", ".starboard protect off"],
        params=[{"name": "mode", "type": "str", "required": True, "desc": "`on` or `off`."}],
        note="Admin only. On by default.",
    )
    async def starboard_protect(self, ctx: commands.Context, mode: str):
        mode = mode.lower()
        if mode not in ("on", "off"):
            return await ctx.send("-# pick `on` or `off`")
        conn = _get_conn()
        existing = conn.execute(
            "SELECT channel_id FROM starboard_config WHERE guild_id = ?",
            (ctx.guild.id,),
        ).fetchone()
        if not existing:
            return await ctx.send("set a channel first with `.starboard #channel`")
        val = 1 if mode == "on" else 0
        async with _stats_write_lock:
            conn.execute("UPDATE starboard_config SET protect = ? WHERE guild_id = ?", (val, ctx.guild.id))
            conn.commit()
        await ctx.send(f"-# ✦ self-stars & bots {'ignored' if val else 'counted again'}")

    @starboard.command(name="config")
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage="`.starboard config`",
        desc="Opens interactive starboard configuration panel.",
        section="Server Stats",
        staff=True,
        examples=[".starboard config"],
        params=[],
        note="Admin only. Configures channel, emoji, threshold, and self-star protection.",
    )
    async def starboard_config(self, ctx: commands.Context):
        view = StarboardConfigView(ctx.author.id, ctx.guild)
        await send_panel(ctx, view)

    # ── Commands ───────────────────────────────────────────────────────────
    @commands.command(name="serverinfo", aliases=["server", "si", "guildinfo"])
    @commands.cooldown(1, 15, commands.BucketType.channel)
    @help_meta(
        usage="`.serverinfo`",
        desc="Shows a server info card with member stats, top emoji, top reactor, top chatter, and top VC user.",
        section="Server Stats",
        perm_tier="public",
        examples=[".serverinfo", ".si", ".server"],
        params=[],
        note="Cooldown: 15s per channel. Generates an info card image.",
    )
    async def serverinfo(self, ctx: commands.Context):
        guild = ctx.guild
        if not guild:
            return await ctx.send("-# this command only works in a server.")

        async with ctx.typing():
            icon_b = None
            banner_b = None
            try:
                if guild.icon:
                    icon_b = await guild.icon.read()
                if guild.banner:
                    banner_b = await guild.banner.read()
            except Exception:
                pass

            member_count = guild.member_count or len(guild.members)
            bot_count = sum(1 for m in guild.members if m.bot)
            boost_level = guild.premium_tier
            created_str = guild.created_at.strftime("%b %d, %Y")

            await self.flush_msg_buffer()
            emoji_data = await asyncio.to_thread(self._get_emoji_top, guild.id)
            reactor_data = await asyncio.to_thread(self._get_top_reactor, guild.id)
            chatter_row = await asyncio.to_thread(self._get_msg_top, guild.id, 1)
            vc_row = await asyncio.to_thread(self._get_vc_top, guild.id, 1)

            def _name(uid: int) -> str:
                m = guild.get_member(uid)
                return m.display_name if m else f"<@{uid}>"

            # Fetch top emoji as twemoji PNG
            emoji_img_bytes = None
            emoji_count_text = "No data yet"
            if emoji_data:
                s = await self._get_http_session()
                emoji_img_url = _emoji_to_url(emoji_data[0])
                if emoji_img_url:
                    emoji_img_bytes = await _fetch_emoji_bytes(emoji_img_url, s)
                emoji_count_text = f"({emoji_data[1]:,} uses)"

            top_reactor_val = f"{_name(reactor_data[0])}  ({reactor_data[1]:,} reactions)" if reactor_data else "No data yet"
            top_chatter_val = f"{_name(chatter_row[0][0])}  ({chatter_row[0][1]:,} msgs)" if chatter_row else "No data yet"
            top_vc_val = f"{_name(vc_row[0][0])}  ({_progress_ago(vc_row[0][1])})" if vc_row else "No data yet"

            buf = await asyncio.to_thread(
                _render_server_card,
                icon_b,
                banner_b,
                guild.name,
                member_count,
                bot_count,
                boost_level,
                created_str,
                emoji_img_bytes,
                emoji_count_text,
                top_reactor_val,
                top_chatter_val,
                top_vc_val,
            )
        file = discord.File(fp=buf, filename=f"serverinfo_{guild.id}.png")
        await ctx.send(file=file)

    @commands.command(name="servericon", aliases=["sicon", "guildicon", "serveravatar"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.servericon`",
        desc="Shows the server's icon in full resolution with download links.",
        section="Server Stats",
        perm_tier="public",
        examples=[".servericon", ".sicon"],
        params=[],
        note="Supports animated GIFs, PNG, and WebP formats.",
    )
    async def servericon(self, ctx: commands.Context):
        guild = ctx.guild
        if not guild:
            return await ctx.send("-# this command only works in servers.")
        if not guild.icon:
            return await ctx.send("-# this server has no icon.")

        icon_url = guild.icon.url
        png_url = guild.icon.replace(format="png", size=4096).url
        webp_url = guild.icon.replace(format="webp", size=4096).url
        links = f"[png]({png_url}) · [webp]({webp_url})"
        if guild.icon.is_animated():
            gif_url = guild.icon.replace(format="gif", size=4096).url
            links += f" · [gif]({gif_url})"

        from utils import get_embed_color
        embed = discord.Embed(
            description=f"-# {guild.name}'s icon · {links}",
            color=get_embed_color(guild.id),
        )
        embed.set_image(url=icon_url)
        await ctx.send(embed=embed)

    @commands.command(name="serverbanner", aliases=["sbanner", "guildbanner"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.serverbanner`",
        desc="Shows the server's banner in full resolution with download links.",
        section="Server Stats",
        perm_tier="public",
        examples=[".serverbanner", ".sbanner"],
        params=[],
        note="Supports animated GIFs, PNG, and WebP formats.",
    )
    async def serverbanner(self, ctx: commands.Context):
        guild = ctx.guild
        if not guild:
            return await ctx.send("-# this command only works in servers.")
        if not guild.banner:
            return await ctx.send("-# this server has no banner.")

        banner_url = guild.banner.url
        png_url = guild.banner.replace(format="png", size=4096).url
        webp_url = guild.banner.replace(format="webp", size=4096).url
        links = f"[png]({png_url}) · [webp]({webp_url})"
        if guild.banner.is_animated():
            gif_url = guild.banner.replace(format="gif", size=4096).url
            links += f" · [gif]({gif_url})"

        from utils import get_embed_color
        embed = discord.Embed(
            description=f"-# {guild.name}'s banner · {links}",
            color=get_embed_color(guild.id),
        )
        embed.set_image(url=banner_url)
        await ctx.send(embed=embed)

    @commands.group(name="leaderboard", aliases=["lb", "top"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.lb`  ·  `.top`  ·  `.lb messages`  ·  `.lb vctime`",
        desc="leaderboards for messages and vc time",
        section="Leaderboards",
        examples=[".lb", ".top", ".lb messages"],
        params=[],
        note="subcommands: messages, vctime. 10s cooldown between uses",
    )
    async def leaderboard(self, ctx: commands.Context):
        if ctx.invoked_subcommand is None:
            await ctx.send("-# `.lb messages` — top 200 message senders · `.lb vctime` — voice time")

    @leaderboard.command(name="messages", aliases=["msgs", "msg", "lbm"])
    @help_meta(
        usage="`.lb messages`",
        desc="Shows the top 200 message senders in the server.",
        section="Leaderboards",
        examples=[".lb messages"],
        params=[],
        note="Updates in real-time as messages are sent.",
    )
    async def lb_messages(self, ctx: commands.Context):
        await self.flush_msg_buffer()
        rows = await asyncio.to_thread(self._get_msg_top, ctx.guild.id, 200)
        if not rows:
            return await ctx.send("No message data yet.")
        view = LBPageView(
            self.bot, ctx, rows,
            title="Message Leaderboard",
            subtitle=f"most messages in /{ctx.guild.name}",
            unit=" msgs",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)

    @leaderboard.command(name="vctime", aliases=["vc", "voice", "lbv"])
    @help_meta(
        usage="`.lb vctime`",
        desc="Shows the top 200 VC time leaders in the server.",
        section="Leaderboards",
        examples=[".lb vctime"],
        params=[],
        note="Tracks time spent in voice channels.",
    )
    async def lb_vctime(self, ctx: commands.Context):
        raw = await asyncio.to_thread(self._get_vc_top, ctx.guild.id, 200)
        if not raw:
            return await ctx.send("No VC time data yet.")
        rows = [(uid, _format_vc_duration(secs)) for uid, secs in raw]
        view = LBPageView(
            self.bot, ctx, rows,
            title="VC Time Leaderboard",
            subtitle=f"most time in voice in /{ctx.guild.name}",
            unit="",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)

    @leaderboard.command(name="emojis", aliases=["emj", "emoji", "lbe"])
    @help_meta(
        usage="`.lb emojis`",
        desc="Shows the most used emoji in the server, from reaction stats.",
        section="Leaderboards",
        examples=[".lb emojis"],
        params=[],
        note="counts every reaction added in the server.",
    )
    async def lb_emojis(self, ctx: commands.Context):
        try:
            rows = await asyncio.to_thread(self._get_emoji_lb, ctx.guild.id, 30)
        except Exception:
            return await ctx.send("-# no reaction data yet.")
        if rows is None:
            return await ctx.send("-# no reaction data yet.")
        if not rows:
            return await ctx.send("-# no reaction data yet. go react to stuff.")
        view = EmojiLBView(
            self.bot, ctx, [(e, c) for e, c in rows],
            title="Emoji Leaderboard",
            subtitle=f"most used emoji in /{ctx.guild.name}",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)

    @leaderboard.command(name="birthdays", aliases=["bdays", "bdaylb"])
    @help_meta(
        usage="`.lb birthdays`",
        desc="Shows birthdays coming up this month in the server.",
        section="Leaderboards",
        examples=[".lb birthdays"],
        params=[],
        note="from the birthday registry (.bday).",
    )
    async def lb_birthdays(self, ctx: commands.Context):
        from datetime import datetime
        from cogs.reminders import BIRTHDAYS_FILE
        from utils import load_json

        now = datetime.now()
        month = now.strftime("%m")
        seen_uids = set()
        rows = []
        raw_data = await asyncio.to_thread(load_json, BIRTHDAYS_FILE)
        raw_items = (raw_data or {}).get("items", [])
        # Prefer matching guild entries first
        sorted_items = sorted(
            raw_items,
            key=lambda x: 0 if x.get("guild_id") in (None, ctx.guild.id) else 1
        )
        for it in sorted_items:
            md = str(it.get("month_day", ""))
            if len(md) != 5 or md[2] != "-":
                continue
            if md[:2] != month:
                continue
            try:
                label = datetime.strptime(md, "%m-%d").strftime("%b %d")
            except ValueError:
                continue
            target_id = it.get("target_id") or it.get("creator_id")
            if target_id and str(target_id).isdigit():
                uid = int(target_id)
                if uid not in seen_uids and ctx.guild.get_member(uid):
                    seen_uids.add(uid)
                    rows.append((uid, label))
        if not rows:
            return await ctx.send("-# no birthdays this month. check back later.")
        rows.sort(key=lambda x: x[1])
        view = LBPageView(
            self.bot, ctx, rows,
            title="Birthdays This Month",
            subtitle=f"upcoming birthdays in /{ctx.guild.name}",
            unit="",
        )
        await view.fetch_assets()
        file = await view.render_file()
        view.message = await ctx.send(file=file, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(ServerStatsCog(bot))
