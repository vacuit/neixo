import asyncio
import contextlib
import functools
import html
import inspect
import io
import logging
import math
import os
import random
import re
import time
from collections import deque
from collections.abc import Iterable
from datetime import datetime, timezone

import aiohttp
import aiosqlite
import discord
from discord.ext import commands
from PIL import Image, ImageDraw

from cogs.serverstats import _load_font, _make_glass_backdrop
_load_font = functools.lru_cache(maxsize=128)(_load_font)
from utils import DATA_DIR, get_config, get_embed_color, help_meta, is_creator, is_owner_or_creator, safe_fetch_bytes
from v2ui import (
    OwnedLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
)

log = logging.getLogger(__name__)

DB_PATH = os.path.join(DATA_DIR, "social.db")

COG_META = {
    "category": "fun",
    "label": "Fun",
    "desc": "Social, marriage, mini-games, and community interactions.",
}


# ── Shared Helpers (deduped) ───────────────────────────────────────────
def _draw_corner_ornament(draw_obj: ImageDraw.ImageDraw, x: int, y: int, dx: int, dy: int, length: int = 16, dot_off: int = 8, line_alpha: int = 90, dot_alpha: int = 140):
    """Deduped corner ornament helper — single source, preserves each card's aesthetic via params."""
    draw_obj.line([(x, y), (x + dx * length, y)], fill=(255, 255, 255, line_alpha), width=1)
    draw_obj.line([(x, y), (x, y + dy * length)], fill=(255, 255, 255, line_alpha), width=1)
    px, py = x + dx * dot_off, y + dy * dot_off
    draw_obj.polygon([(px, py - 2), (px + 2, py), (px, py + 2), (px - 2, py)], fill=(255, 255, 255, dot_alpha))


def _ordered_pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)

# ── 8ball responses (minimalist aesthetic) ─────────────────────────
EIGHTBALL_RESPONSES = [
    "yes",
    "most likely",
    "definitely",
    "without a doubt",
    "signs point to yes",
    "ask again later",
    "cannot predict now",
    "don't count on it",
    "my sources say no",
    "very doubtful",
    "no",
    "absolutely not",
]

# ── Kinship Joke Banks (Pool A) ─────────────────────────────────────
# Fires ONLY when the rejection reason is an actual blood/marriage relation.
KINSHIP_JOKES = {
    "MARRY_PARENT": [
        "-# u wna fuck ur parent?? seeking help is free",
        "-# no incest mr. thats literally your parent",
        "-# sweet home alabama but no. thats your parent",
        "-# freud is having a field day with you right now",
        "-# marrying your parent is NOT the flex you think it is",
    ],
    "MARRY_CHILD": [
        "-# bro trying to marry their own child seek god",
        "-# thats your child... calling the fbi rn",
        "-# no incest mr. you raised them what is wrong with you",
        "-# thats literally your kid. get therapy",
    ],
    "MARRY_SIBLING": [
        "-# thats ur goddamn SIBLING",
        "-# no incest mr. get out of the family groupchat",
        "-# what are you doing step-bro? no.",
        "-# leave your sibling alone bro seek help",
        "-# sweet home alabama called, they want you back",
    ],
    "MARRY_GRANDPARENT": [
        "-# marrying your own grandparent? bro wants ancient lore",
        "-# they are literally in your ancestral bloodline, no.",
        "-# thats your GRANDPARENT. what is wrong with you",
    ],
    "MARRY_GRANDCHILD": [
        "-# trying to marry your grandchild is INSANE behavior",
        "-# thats your grandchild bro. absolutely not.",
        "-# no incest mr. they literally call you grandpa/grandma",
    ],
    "MARRY_AUNT_UNCLE": [
        "-# thats your aunt/uncle bro what are you doing",
        "-# no incest mr. thats literally your parents sibling",
        "-# marrying your aunt/uncle is NOT okay",
    ],
    "MARRY_NIECE_NEPHEW": [
        "-# thats your niece/nephew. absolutely disgusting",
        "-# no incest mr. thats your siblings kid",
        "-# bro trying to marry their niece/nephew seek professional help",
    ],
    "MARRY_ANCESTOR": [
        "-# marrying your own ancestor?? time travel isnt real bro",
        "-# they are literally in your ancestral bloodline. no.",
    ],
    "MARRY_DESCENDANT": [
        "-# trying to marry your own descendant. seek help immediately",
        "-# thats your descendant bro. absolutely not.",
    ],
    "MARRY_COUSIN": [
        "-# thats your cousin bro. we dont do that here",
        "-# no incest mr. yall share grandparents",
    ],
    "MARRY_STEP_PARENT": [
        "-# thats your step-parent bro. the divorce papers arent even dry",
        "-# no incest mr. they're still married to your actual parent",
        "-# step-parent marriage arc? absolutely not",
    ],
    "MARRY_STEP_CHILD": [
        "-# thats your step-kid. you raised them what is wrong with you",
        "-# no incest mr. they call you step-mom/step-dad for a reason",
    ],
    "MARRY_STEP_SIBLING": [
        "-# step-sibling romance is a fanfic trope not real life",
        "-# no incest mr. yall grew up under the same roof",
        "-# thats your step-sibling. we don't do brady bunch here",
    ],
    "MARRY_PARENT_IN_LAW": [
        "-# thats your spouse's parent. absolutely not.",
        "-# in-law incest is still incest mr.",
    ],
    "MARRY_CHILD_IN_LAW": [
        "-# thats your kid's husband/wife. no.",
        "-# in-law incest is still incest mr.",
    ],
    "MARRY_SIBLING_IN_LAW": [
        "-# thats your spouse's sibling. save it for the family reunion drama",
        "-# in-law incest is still incest mr.",
    ],
    "ADOPT_PARENT": [
        "-# you cannot adopt your own parent bro who raised who??",
        "-# trying to adopt your parent?? time travel isnt real",
        "-# adoption denied: you cannot adopt your ancestors",
    ],
    "ADOPT_GRANDPARENT": [
        "-# you cannot adopt your grandparent bro who raised who??",
        "-# adoption denied: you cannot adopt your grandparents",
    ],
    "ADOPT_ANCESTOR": [
        "-# you cannot adopt your ancestor bro time travel isnt real",
        "-# adoption denied: you cannot adopt your ancestral line",
    ],
    "ADOPT_SPOUSE": [
        "-# you cant adopt your wife/husband bro what kink is this",
        "-# they are your spouse, not your toddler",
        "-# bro trying to adopt their partner. seek help",
    ],
    "ADOPT_SIBLING": [
        "-# thats your sibling, not your kid",
        "-# you cant adopt your own sibling bro",
        "-# adoption denied: yall share parents already",
    ],
    "ADOPT_STEP_SIBLING": [
        "-# thats your step-sibling, not your child",
        "-# you cant adopt your step-sibling bro",
        "-# adoption denied: we don't do brady bunch adoptions here",
    ],
    "ADOPT_STEP_PARENT": [
        "-# you cannot adopt your step-parent bro they raised you",
        "-# thats your step-parent. adoption denied",
    ],
    "ADOPT_PARENT_IN_LAW": [
        "-# you cannot adopt your parent-in-law bro they are your spouse's parent",
        "-# trying to adopt your mother/father-in-law?? seek help",
        "-# adoption denied: thats literally your in-law parent",
    ],
    "ADOPT_CHILD_IN_LAW": [
        "-# thats your kid's spouse. they are already in the family",
        "-# you cannot adopt your child-in-law",
    ],
    "ADOPT_SIBLING_IN_LAW": [
        "-# thats your sibling-in-law. save it for the family reunion",
        "-# you cannot adopt your spouse's sibling or sibling's spouse",
    ],
    "ADOPT_AUNT_UNCLE": [
        "-# you cannot adopt your aunt/uncle bro they are your elders",
        "-# adoption denied: thats your aunt/uncle",
    ],
    "ADOPT_COUSIN": [
        "-# thats your cousin bro not your child",
        "-# you cannot adopt your cousin",
    ],
    "ADOPT_NIECE_NEPHEW": [
        "-# thats your niece/nephew bro, not your child",
        "-# adoption denied: thats literally your sibling's kid",
    ],
}

# ── Logic-Block Messages (Pool B) ───────────────────────────────────
# Neutral tone. Fires for non-kinship rejections. NEVER mixed with Pool A.
LOGIC_BLOCKS = {
    "ALREADY_MARRIED": [
        "-# {target} is already married to someone else",
    ],
    "ALREADY_YOUR_SPOUSE": [
        "-# you are already married to {target}. what more do you want",
    ],
    "ALREADY_YOUR_CHILD": [
        "-# {target} is already your child",
    ],
    "ALREADY_YOUR_PARENT": [
        "-# {target} is already your parent",
    ],
    "PARENT_CAP_REACHED": [
        "-# {target} already has the maximum of 2 parents",
    ],
    "SELF_MARRY": [
        "-# you cant marry yourself narcissist",
        "-# lonely ahh trying to marry yourself",
    ],
    "SELF_ADOPT": [
        "-# you cant adopt yourself bro",
    ],
    "BOT_TARGET_MARRY": [
        "-# you cant marry a bot. they dont love you back",
    ],
    "BOT_TARGET_ADOPT": [
        "-# you cant adopt a bot",
    ],
    "OPTED_OUT": [
        "-# {target} has opted out of social proposals",
    ],
    "OPTED_OUT_SELF": [
        "-# you have opted out of social proposals. use `.optout` to re-enable",
    ],
    "CYCLE_DETECTED": [
        "-# you cannot adopt {target} due to family cycle",
    ],
    "USER_ALREADY_MARRIED": [
        "-# you're already married to <@{spouse_id}>. use `.divorce` first",
    ],
}

# ── curated Would You Rather questions ────────────────────────────
WYR_QUESTIONS = [
    ("have the ability to fly", "have the ability to be invisible"),
    ("always be 10 minutes late", "always be 20 minutes early"),
    ("live in a futuristic cyberpunk city", "live in a peaceful secluded forest cottage"),
    ("know the history of every object you touch", "be able to talk to animals"),
    ("never have to sleep again", "never have to eat again without feeling hungry"),
    ("explore deep space", "explore the deepest trenches of the ocean"),
    ("be able to rewind time by 10 seconds", "be able to freeze time for 5 seconds"),
    ("always know when someone is lying", "always get away with any lie"),
    ("lose all your memories from yesterday", "never be able to make new long-term memories"),
    ("have infinite wealth but no internet", "have average wealth with high-speed internet forever"),
    ("be able to speak every human language", "be able to master every musical instrument"),
    ("live one life for 1,000 years", "live 10 different lives for 100 years each"),
]


# ── Marriage Card Renderers & Time Helpers ─────────────────────────
def _format_married_duration(married_dt: datetime) -> tuple[str, str, int, str]:
    now = datetime.now(timezone.utc)
    delta = now - married_dt
    total_seconds = max(0, int(delta.total_seconds()))
    days = total_seconds // 86400  # fixed: use max(0) clamped value, not delta.days which could be negative
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60

    if days > 0:
        long_str = f"{days} Day{'s' if days != 1 else ''}, {hours} Hour{'s' if hours != 1 else ''}"
        short_str = f"{days}d {hours}h {minutes}m"
    elif hours > 0:
        long_str = f"{hours} Hour{'s' if hours != 1 else ''}, {minutes} Minute{'s' if minutes != 1 else ''}"
        short_str = f"{hours}h {minutes}m {seconds}s"
    elif minutes > 0:
        long_str = f"{minutes} Minute{'s' if minutes != 1 else ''}, {seconds} Second{'s' if seconds != 1 else ''}"
        short_str = f"{minutes}m {seconds}s"
    else:
        long_str = f"{seconds} Second{'s' if seconds != 1 else ''}"
        short_str = f"{seconds}s"

    if days < 1:
        tier_title = "✦  N E W L Y W E D S  ✦"
    elif days < 7:
        tier_title = "✦  S W E E T H E A R T S  ✦"
    elif days < 30:
        tier_title = "✦  D E V O T E D   H E A R T S  ✦"
    elif days < 90:
        tier_title = "✦  S O U L B O U N D  ✦"
    elif days < 365:
        tier_title = "✦  T W I N   F L A M E S  ✦"
    else:
        tier_title = "✦  E T E R N A L   V O W  ✦"

    return long_str, short_str, days, tier_title


def _render_marriage_card(
    av1_bytes: bytes | None,
    av2_bytes: bytes | None,
    name1: str,
    name2: str,
    tag1: str,
    tag2: str,
    duration_str: str,
    date_str: str,
    sent_proposals: int = 0,
    recv_proposals: int = 0,
    header_title: str = "✦  E T E R N A L   V O W  ✦",
    children_count: int = 0,
) -> io.BytesIO:
    from cogs.serverstats import _load_font, _circle_avatar

    W, H = 880, 380
    source_bytes = av1_bytes or av2_bytes
    bg = _make_glass_backdrop(source_bytes, W, H, dark_tint=0.62, blur_radius=24)

    # ── 1. Cosmic Constellation & Sacred Geometry Layer ──────────────
    cosmic = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    c_draw = ImageDraw.Draw(cosmic)

    # Deterministic celestial sparkle positions (local RNG — does not pollute global)
    _rng = random.Random(42)
    for _ in range(45):
        sx = _rng.randint(30, W - 30)
        sy = _rng.randint(25, H - 25)
        size = _rng.choice([1, 1, 2, 2, 3])
        alpha = _rng.randint(25, 75)
        c_draw.ellipse([sx, sy, sx + size, sy + size], fill=(255, 255, 255, alpha))

    # Sacred orbital rings in background center
    cx, cy = W // 2, 160
    for r, a in [(130, 14), (170, 10), (210, 6)]:
        c_draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, a), width=1)
    c_draw.line([(cx - 220, cy), (cx + 220, cy)], fill=(255, 255, 255, 8), width=1)
    c_draw.line([(cx, cy - 140), (cx, cy + 140)], fill=(255, 255, 255, 8), width=1)

    bg = Image.alpha_composite(bg, cosmic)

    # ── 2. Glass Frame & Ornamental Corner Filigree ─────────────────
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad_x, pad_y = 26, 20

    cd.rounded_rectangle(
        [pad_x, pad_y, W - pad_x, H - pad_y],
        radius=26,
        fill=(0, 0, 0, 125),
        outline=(255, 255, 255, 45),
        width=1,
    )
    cd.rounded_rectangle(
        [pad_x + 6, pad_y + 6, W - pad_x - 6, H - pad_y - 6],
        radius=20,
        outline=(255, 255, 255, 18),
        width=1,
    )
    cd.line([(pad_x + 35, pad_y + 1), (W - pad_x - 35, pad_y + 1)], fill=(255, 255, 255, 110), width=1)

    # corner ornaments via deduped helper (aesthetic preserved: length 16, dot 8, alpha 90/140)
    _draw_corner_ornament(cd, pad_x + 12, pad_y + 12, 1, 1, length=16, dot_off=8, line_alpha=90, dot_alpha=140)
    _draw_corner_ornament(cd, W - pad_x - 12, pad_y + 12, -1, 1, length=16, dot_off=8, line_alpha=90, dot_alpha=140)
    _draw_corner_ornament(cd, pad_x + 12, H - pad_y - 12, 1, -1, length=16, dot_off=8, line_alpha=90, dot_alpha=140)
    _draw_corner_ornament(cd, W - pad_x - 12, H - pad_y - 12, -1, -1, length=16, dot_off=8, line_alpha=90, dot_alpha=140)

    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    f_title = _load_font(12, bold=True)
    f_huge = _load_font(30, bold=True)
    f_sub = _load_font(15, bold=False)
    f_name = _load_font(21, bold=True)
    f_tag = _load_font(14, bold=False)
    f_badge = _load_font(13, bold=True)
    f_symbols = _load_font(16, bold=False)

    # ── 3. Top Header Badge ──────────────────────────────────────────
    header_text = header_title
    hw = f_title.getlength(header_text)
    pill_w = hw + 36
    pill_h = 28
    pill_x = (W - pill_w) // 2
    pill_y = pad_y + 14
    draw.rounded_rectangle(
        [pill_x, pill_y, pill_x + pill_w, pill_y + pill_h],
        radius=14,
        fill=(245, 248, 255, 245),
        outline=(255, 255, 255, 120),
        width=1,
    )
    f_title.draw(draw, ((W - hw) // 2, pill_y + 7), header_text, fill=(12, 14, 18, 255))

    left_line_end = pill_x - 16
    draw.line([(pad_x + 55, pill_y + 14), (left_line_end, pill_y + 14)], fill=(255, 255, 255, 45), width=1)
    draw.ellipse([left_line_end - 4, pill_y + 12, left_line_end, pill_y + 16], fill=(255, 255, 255, 120))

    right_line_start = pill_x + pill_w + 16
    draw.line([(right_line_start, pill_y + 14), (W - pad_x - 55, pill_y + 14)], fill=(255, 255, 255, 45), width=1)
    draw.ellipse([right_line_start, pill_y + 12, right_line_start + 4, pill_y + 16], fill=(255, 255, 255, 120))

    # ── 4. Avatars with Sacred Halos & Ticks ─────────────────────────
    av_size = 120
    av1_x, av1_y = pad_x + 46, pad_y + 54
    if av1_bytes:
        try:
            av1_img = _circle_avatar(av1_bytes, av_size)
            bg.paste(av1_img, (av1_x, av1_y), av1_img)
            draw.ellipse([av1_x, av1_y, av1_x + av_size, av1_y + av_size], outline=(255, 255, 255, 95), width=2)
            draw.ellipse([av1_x - 6, av1_y - 6, av1_x + av_size + 6, av1_y + av_size + 6], outline=(255, 255, 255, 30), width=1)
            draw.ellipse([av1_x - 12, av1_y - 12, av1_x + av_size + 12, av1_y + av_size + 12], outline=(255, 255, 255, 15), width=1)
        except Exception:
            pass

    av2_x, av2_y = W - pad_x - 46 - av_size, pad_y + 54
    if av2_bytes:
        try:
            av2_img = _circle_avatar(av2_bytes, av_size)
            bg.paste(av2_img, (av2_x, av2_y), av2_img)
            draw.ellipse([av2_x, av2_y, av2_x + av_size, av2_y + av_size], outline=(255, 255, 255, 95), width=2)
            draw.ellipse([av2_x - 6, av2_y - 6, av2_x + av_size + 6, av2_y + av_size + 6], outline=(255, 255, 255, 30), width=1)
            draw.ellipse([av2_x - 12, av2_y - 12, av2_x + av_size + 12, av2_y + av_size + 12], outline=(255, 255, 255, 15), width=1)
        except Exception:
            pass

    # User 1 name & tag
    w1 = f_name.getlength(name1[:14])
    f_name.draw(draw, (av1_x + (av_size - w1) // 2, av1_y + av_size + 14), name1[:14], fill=(255, 255, 255, 245))
    t1_w = f_tag.getlength(tag1[:16])
    f_tag.draw(draw, (av1_x + (av_size - t1_w) // 2, av1_y + av_size + 38), tag1[:16], fill=(165, 170, 185, 200))

    # User 2 name & tag
    w2 = f_name.getlength(name2[:14])
    f_name.draw(draw, (av2_x + (av_size - w2) // 2, av2_y + av_size + 14), name2[:14], fill=(255, 255, 255, 245))
    t2_w = f_tag.getlength(tag2[:16])
    f_tag.draw(draw, (av2_x + (av_size - t2_w) // 2, av2_y + av_size + 38), tag2[:16], fill=(165, 170, 185, 200))

    # ── 5. Center Symbolic Interlocking Rings & Starburst ────────────
    mid_y = pad_y + 92

    l_start = av1_x + av_size + 24
    l_end = cx - 55
    draw.line([(l_start, mid_y), (l_end, mid_y)], fill=(255, 255, 255, 55), width=1)
    draw.polygon([(l_start - 3, mid_y), (l_start, mid_y - 3), (l_start + 3, mid_y), (l_start, mid_y + 3)], fill=(255, 255, 255, 160))
    draw.polygon([(l_end - 3, mid_y), (l_end, mid_y - 3), (l_end + 3, mid_y), (l_end, mid_y + 3)], fill=(255, 255, 255, 160))

    r_start = cx + 55
    r_end = av2_x - 24
    draw.line([(r_start, mid_y), (r_end, mid_y)], fill=(255, 255, 255, 55), width=1)
    draw.polygon([(r_start - 3, mid_y), (r_start, mid_y - 3), (r_start + 3, mid_y), (r_start, mid_y + 3)], fill=(255, 255, 255, 160))
    draw.polygon([(r_end - 3, mid_y), (r_end, mid_y - 3), (r_end + 3, mid_y), (r_end, mid_y + 3)], fill=(255, 255, 255, 160))

    for angle in range(0, 360, 45):
        rad = math.radians(angle)
        x1 = cx + math.cos(rad) * 22
        y1 = mid_y + math.sin(rad) * 22
        x2 = cx + math.cos(rad) * 32
        y2 = mid_y + math.sin(rad) * 32
        draw.line([(x1, y1), (x2, y2)], fill=(255, 255, 255, 30), width=1)

    ring_sym = "✦"
    f_ring = _load_font(30, bold=False)
    rw = f_ring.getlength(ring_sym)
    f_ring.draw(draw, (cx - rw // 2, mid_y - 19), ring_sym, fill=(255, 255, 255, 255))

    f_symbols.draw(draw, (cx - rw // 2 - 24, mid_y - 10), "✧", fill=(255, 255, 255, 180))
    f_symbols.draw(draw, (cx + rw // 2 + 12, mid_y - 10), "✧", fill=(255, 255, 255, 180))

    # Duration text
    dw = f_huge.getlength(duration_str)
    f_huge.draw(draw, ((W - dw) // 2, mid_y + 30), duration_str, fill=(255, 255, 255, 255))

    # Married since date with star points
    date_text = f"✦  Married on {date_str}  ✦" if not date_str.startswith("✦") else date_str
    date_w = f_sub.getlength(date_text)
    f_sub.draw(draw, ((W - date_w) // 2, mid_y + 70), date_text, fill=(185, 190, 205, 210))

    # ── 6. Bottom Proposal Stats Pill ────────────────────────────────
    if children_count > 0:
        c_label = "1 Child" if children_count == 1 else f"{children_count} Children"
        stats_text = f"✦ {c_label}   •   Proposals: {sent_proposals} sent   •   {recv_proposals} received"
    else:
        stats_text = f"Proposals: {sent_proposals} sent   •   {recv_proposals} received"
    sw = f_badge.getlength(stats_text)
    pill_w2 = sw + 36
    pill_h2 = 32
    pill_x2 = (W - pill_w2) // 2
    pill_y2 = H - pad_y - 50
    draw.rounded_rectangle(
        [pill_x2, pill_y2, pill_x2 + pill_w2, pill_y2 + pill_h2],
        radius=16,
        fill=(245, 248, 255, 245),
        outline=(255, 255, 255, 100),
        width=1,
    )
    f_badge.draw(draw, (pill_x2 + 18, pill_y2 + 8), stats_text, fill=(12, 14, 18, 255))

    # Apply card shape mask so outer background and corners are 100% transparent
    card_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle([pad_x, pad_y, W - pad_x, H - pad_y], radius=26, fill=255)
    bg_final = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bg_final.paste(bg, (0, 0), card_mask)

    out = io.BytesIO()
    bg_final.save(out, format="PNG")
    out.seek(0)
    return out


def _render_single_card(
    av_bytes: bytes | None,
    name: str,
    tag: str,
    sent_proposals: int = 0,
    recv_proposals: int = 0,
) -> io.BytesIO:
    from cogs.serverstats import _load_font, _circle_avatar

    W, H = 700, 280
    bg = _make_glass_backdrop(av_bytes, W, H, dark_tint=0.62, blur_radius=22)

    # Cosmic Dust
    cosmic = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    c_draw = ImageDraw.Draw(cosmic)
    _rng2 = random.Random(33)
    for _ in range(30):
        sx = _rng2.randint(20, W - 20)
        sy = _rng2.randint(20, H - 20)
        size = _rng2.choice([1, 2])
        alpha = _rng2.randint(20, 60)
        c_draw.ellipse([sx, sy, sx + size, sy + size], fill=(255, 255, 255, alpha))
    bg = Image.alpha_composite(bg, cosmic)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad_x, pad_y = 24, 18
    cd.rounded_rectangle(
        [pad_x, pad_y, W - pad_x, H - pad_y],
        radius=24,
        fill=(0, 0, 0, 125),
        outline=(255, 255, 255, 45),
        width=1,
    )
    cd.rounded_rectangle(
        [pad_x + 5, pad_y + 5, W - pad_x - 5, H - pad_y - 5],
        radius=19,
        outline=(255, 255, 255, 18),
        width=1,
    )
    cd.line([(pad_x + 25, pad_y + 1), (W - pad_x - 25, pad_y + 1)], fill=(255, 255, 255, 95), width=1)

    # corner ornaments via deduped helper (preserved: length 14 dot 7)
    _draw_corner_ornament(cd, pad_x + 10, pad_y + 10, 1, 1, length=14, dot_off=7, line_alpha=80, dot_alpha=120)
    _draw_corner_ornament(cd, W - pad_x - 10, pad_y + 10, -1, 1, length=14, dot_off=7, line_alpha=80, dot_alpha=120)
    _draw_corner_ornament(cd, pad_x + 10, H - pad_y - 10, 1, -1, length=14, dot_off=7, line_alpha=80, dot_alpha=120)
    _draw_corner_ornament(cd, W - pad_x - 10, H - pad_y - 10, -1, -1, length=14, dot_off=7, line_alpha=80, dot_alpha=120)

    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    f_title = _load_font(12, bold=True)
    f_huge = _load_font(25, bold=True)
    f_sub = _load_font(15, bold=False)
    f_name = _load_font(21, bold=True)
    f_tag = _load_font(14, bold=False)
    f_badge = _load_font(13, bold=True)

    header_text = "✦  M A R R I A G E   P R O F I L E  ✦"
    hw = f_title.getlength(header_text)
    pill_w1 = hw + 32
    pill_h1 = 26
    pill_x1 = (W - pill_w1) // 2
    pill_y1 = pad_y + 12
    draw.rounded_rectangle(
        [pill_x1, pill_y1, pill_x1 + pill_w1, pill_y1 + pill_h1],
        radius=13,
        fill=(245, 248, 255, 245),
        outline=(255, 255, 255, 100),
        width=1,
    )
    f_title.draw(draw, ((W - hw) // 2, pill_y1 + 6), header_text, fill=(12, 14, 18, 255))

    av_size = 105
    av_x, av_y = pad_x + 40, pad_y + 50
    if av_bytes:
        try:
            av_img = _circle_avatar(av_bytes, av_size)
            bg.paste(av_img, (av_x, av_y), av_img)
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 90), width=2)
            draw.ellipse([av_x - 5, av_y - 5, av_x + av_size + 5, av_y + av_size + 5], outline=(255, 255, 255, 25), width=1)
        except Exception:
            pass

    info_x = av_x + av_size + 35
    w_n = f_name.getlength(name[:16])
    f_name.draw(draw, (info_x, pad_y + 56), name[:16], fill=(255, 255, 255, 245))
    f_tag.draw(draw, (info_x + w_n + 10, pad_y + 61), tag[:16], fill=(160, 165, 180, 190))

    status_text = "Single  •  Not Married"
    f_huge.draw(draw, (info_x, pad_y + 88), status_text, fill=(245, 245, 255, 250))

    f_sub.draw(draw, (info_x, pad_y + 120), "✦ Use `.marry @someone` to propose! ✦", fill=(175, 180, 195, 200))

    # Stats pill
    stats_text = f"Proposals: {sent_proposals} sent   •   {recv_proposals} received"
    sw = f_badge.getlength(stats_text)
    pill_w = sw + 30
    pill_h = 30
    pill_y = H - pad_y - 44
    draw.rounded_rectangle(
        [info_x, pill_y, info_x + pill_w, pill_y + pill_h],
        radius=15,
        fill=(245, 248, 255, 245),
        outline=(255, 255, 255, 100),
        width=1,
    )
    f_badge.draw(draw, (info_x + 15, pill_y + 7), stats_text, fill=(12, 14, 18, 255))

    # Apply card shape mask so outer background and corners are 100% transparent
    card_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle([pad_x, pad_y, W - pad_x, H - pad_y], radius=26, fill=255)
    bg_final = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bg_final.paste(bg, (0, 0), card_mask)

    # Downscale oversized canvases after composing (never before — clipping
    # is what made big trees lose whole branches). Keeps memory bounded while
    # preserving every person in the image.
    MAX_DIM = 4000
    if max(W, H) > MAX_DIM:
        scale = MAX_DIM / max(W, H)
        bg_final = bg_final.resize(
            (max(1, int(W * scale)), max(1, int(H * scale))),
            Image.Resampling.LANCZOS,
        )

    out = io.BytesIO()
    bg_final.save(out, format="PNG")
    out.seek(0)
    return out


# ── Family Graph (Single-Query Connected Dynasty) ─────────────────────
class FamilyGraph:
    """In-memory connected dynasty graph loaded in 1 query."""

    def __init__(
        self,
        marriages: list[tuple[int, int, str]],  # (u1, u2, married_at)
        adoptions: list[tuple[int, int, str]],  # (parent_id, child_id, adopted_at)
    ):
        self.spouse_of: dict[int, int] = {}
        self.marriage_dates: dict[int, str] = {}
        sorted_marriages = sorted(marriages, key=lambda m: (m[2] or "", min(m[0], m[1]), max(m[0], m[1])))
        for u1, u2, m_date in sorted_marriages:
            if u1 not in self.spouse_of and u2 not in self.spouse_of:
                self.spouse_of[u1] = u2
                self.spouse_of[u2] = u1
                self.marriage_dates[u1] = m_date
                self.marriage_dates[u2] = m_date
                self.marriage_dates[(min(u1, u2), max(u1, u2))] = m_date

        self.parents_of: dict[int, list[int]] = {}
        self.children_of: dict[int, list[int]] = {}
        sorted_adoptions = sorted(adoptions, key=lambda a: (a[2] or "", a[0], a[1]))
        for pid, cid, _ in sorted_adoptions:
            if pid not in self.parents_of.setdefault(cid, []):
                self.parents_of[cid].append(pid)
            if cid not in self.children_of.setdefault(pid, []):
                self.children_of[pid].append(cid)

        self._component_cache: dict[int, set[int]] = {}

    def get_component(self, start_id: int) -> set[int]:
        """BFS across spouse_of, parents_of, children_of with unbounded depth (cached per component)."""
        if start_id in self._component_cache:
            return self._component_cache[start_id]
        visited = set()
        q = deque([start_id])
        visited.add(start_id)
        while q:
            curr = q.popleft()
            sp = self.spouse_of.get(curr)
            if sp is not None and sp not in visited:
                visited.add(sp)
                q.append(sp)
            for p in self.parents_of.get(curr, []):
                if p not in visited:
                    visited.add(p)
                    q.append(p)
            for c in self.children_of.get(curr, []):
                if c not in visited:
                    visited.add(c)
                    q.append(c)
        for uid in visited:
            self._component_cache[uid] = visited
        return visited

    def get_blood_component(self, start_id: int) -> set[int]:
        """BFS across parents_of and children_of only (blood / adoption)."""
        visited = set()
        q = deque([start_id])
        visited.add(start_id)
        while q:
            curr = q.popleft()
            for p in self.parents_of.get(curr, []):
                if p not in visited:
                    visited.add(p)
                    q.append(p)
            for c in self.children_of.get(curr, []):
                if c not in visited:
                    visited.add(c)
                    q.append(c)
        return visited

    def get_all_siblings(self, user_id: int) -> set[int]:
        """Blood siblings + step-siblings in-memory."""
        parents = self.parents_of.get(user_id, [])
        blood = set()
        for p in parents:
            for c in self.children_of.get(p, []):
                if c != user_id:
                    blood.add(c)
        step = set()
        for p in parents:
            sp = self.spouse_of.get(p)
            if sp is not None:
                for sc in self.children_of.get(sp, []):
                    if sc != user_id:
                        step.add(sc)
        return blood | step

    def is_ancestor(self, potential_ancestor: int, target: int, max_depth: int = 50) -> bool:
        if potential_ancestor == target:
            return False
        visited = {target}
        q = deque([(target, 0)])
        while q:
            curr, depth = q.popleft()
            if depth >= max_depth:
                continue
            parents = self.parents_of.get(curr, [])
            if potential_ancestor in parents:
                return True
            for p in parents:
                if p not in visited:
                    visited.add(p)
                    q.append((p, depth + 1))
        return False

    def is_descendant(self, potential_descendant: int, target: int, max_depth: int = 50) -> bool:
        if potential_descendant == target:
            return False
        visited = {target}
        q = deque([(target, 0)])
        while q:
            curr, depth = q.popleft()
            if depth >= max_depth:
                continue
            children = self.children_of.get(curr, [])
            if potential_descendant in children:
                return True
            for c in children:
                if c not in visited:
                    visited.add(c)
                    q.append((c, depth + 1))
        return False

    def is_ancestor_or_descendant(self, u1: int, u2: int) -> bool:
        return self.is_ancestor(u1, u2) or self.is_descendant(u1, u2)

    def resolve_relationship(self, u1: int, u2: int, mode: str = "combined") -> str:
        """In-memory kinship resolver: returns what u2 is to u1 (<1ms)."""
        if u1 == u2:
            return "Self"

        # Direct spouse
        if self.spouse_of.get(u1) == u2:
            return "Married (Spouse)"

        u1_parents = set(self.parents_of.get(u1, []))
        u2_parents = set(self.parents_of.get(u2, []))
        u1_children = set(self.children_of.get(u1, []))
        u2_children = set(self.children_of.get(u2, []))

        # 1. Direct Parent / Child
        if u2 in u1_children:
            return "Child"
        if u1 in u2_children:
            return "Parent"

        # 2. Siblings (Shared parent)
        if u1_parents and u2_parents and (u1_parents & u2_parents):
            return "Sibling"

        # 3. Grandparent / Grandchild
        u2_grandparents = set()
        for p in u2_parents:
            u2_grandparents.update(self.parents_of.get(p, []))
        if u1 in u2_grandparents:
            return "Grandchild"

        u1_grandparents = set()
        for p in u1_parents:
            u1_grandparents.update(self.parents_of.get(p, []))
        if u2 in u1_grandparents:
            return "Grandparent"

        # 4. Aunt/Uncle vs Niece/Nephew
        if u1_parents and (u2_grandparents & u1_parents):
            return "Niece/Nephew"
        if u2_parents and (u1_grandparents & u2_parents):
            return "Aunt/Uncle"

        # 5. First Cousins
        if u1_grandparents and u2_grandparents and (u1_grandparents & u2_grandparents):
            return "Cousin"

        # 6. Ancestor / Descendant
        if self.is_ancestor(u2, u1):
            return "Ancestor"
        if self.is_descendant(u2, u1):
            return "Descendant"

        if mode == "blood":
            return "Unrelated"

        # Combined mode: in-law and step relations
        u1_spouse = self.spouse_of.get(u1)
        u2_spouse = self.spouse_of.get(u2)

        # Parent-in-law / Child-in-law
        if u1_spouse:
            u1_sp_parents = set(self.parents_of.get(u1_spouse, []))
            if u2 in u1_sp_parents:
                return "Parent-in-law"
            for p in u1_sp_parents:
                if self.spouse_of.get(p) == u2:
                    return "Parent-in-law"

        if u2_spouse:
            u2_sp_parents = set(self.parents_of.get(u2_spouse, []))
            if u1 in u2_sp_parents:
                return "Child-in-law"
            if u2_spouse in u1_children:
                return "Child-in-law"
            if u1_spouse and u2_spouse in self.children_of.get(u1_spouse, []):
                return "Child-in-law"
            for p in u2_sp_parents:
                if self.spouse_of.get(p) == u1:
                    return "Child-in-law"

        u1_all_sibs = self.get_all_siblings(u1)
        u2_all_sibs = self.get_all_siblings(u2)

        if u2_spouse and u2_spouse in u1_all_sibs:
            return "Sibling-in-law"
        if u1_spouse and u1_spouse in u2_all_sibs:
            return "Sibling-in-law"
        if u1_spouse and (u2 in self.get_all_siblings(u1_spouse)):
            return "Sibling-in-law"
        if u2_spouse and (u1 in self.get_all_siblings(u2_spouse)):
            return "Sibling-in-law"

        if u1_spouse:
            u1_sp_parents = set(self.parents_of.get(u1_spouse, []))
            if u1_sp_parents and (u1_sp_parents & u2_parents):
                return "Sibling-in-law"
        if u2_spouse:
            u2_sp_parents = set(self.parents_of.get(u2_spouse, []))
            if u2_sp_parents and (u2_sp_parents & u1_parents):
                return "Sibling-in-law"

        if u2_parents and (u2_parents & u1_all_sibs):
            return "Niece/Nephew"
        if u1_parents and (u1_parents & u2_all_sibs):
            return "Aunt/Uncle"

        for p in u1_parents:
            if u2_parents & self.get_all_siblings(p):
                return "Cousin"

        if u2 in u1_all_sibs:
            return "Step-Sibling"

        if u1_spouse and u2 in self.children_of.get(u1_spouse, []):
            return "Step-Child"
        for p in u1_parents:
            if self.spouse_of.get(p) == u2:
                return "Step-Parent"

        if u2 in self.get_component(u1):
            return "Extended Family"

        return "Unrelated"



# ── Family Tree Graphic Node & Card Renderer ─────────────────────────
class TreeNode:
    def __init__(
        self,
        uid: int,
        name: str,
        tag: str,
        role: str,
        is_direct: bool = True,
        is_focus: bool = False,
        av_bytes: bytes | None = None,
        spouse: "TreeNode | None" = None,
        children: list["TreeNode"] | None = None,
        spouse_uid: int | None = None,
    ):
        self.uid = uid
        self.name = name
        self.tag = tag
        self.role = role
        self.is_direct = is_direct
        self.is_focus = is_focus
        self.av_bytes = av_bytes
        self.spouse = spouse
        self.children = children or []
        self.spouse_uid = spouse_uid


def _safe_circle_avatar(img_bytes: bytes | None, size: int) -> Image.Image:
    im = None
    if img_bytes:
        try:
            im = Image.open(io.BytesIO(img_bytes)).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        except Exception:
            im = None
    if im is None:
        im = Image.new("RGBA", (size, size), (22, 25, 33, 255))
        d = ImageDraw.Draw(im)
        f_av = _load_font(size // 3, bold=True)
        f_av.draw(d, (size // 3, size // 4), "✦", fill=(120, 125, 145, 255))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def _draw_celestial_couple_connector(draw: ImageDraw.ImageDraw, x1: int, x2: int, y: int, scale: float = 1.0):
    """Draws a glowing celestial couple connector (── ✦ ──)."""
    cx = (x1 + x2) // 2
    r = max(4, int(7 * scale))
    draw.line([(x1, y), (cx - r - 4, y)], fill=(200, 215, 255, 110), width=max(1, int(2 * scale)))
    draw.line([(cx + r + 4, y), (x2, y)], fill=(200, 215, 255, 110), width=max(1, int(2 * scale)))
    draw.ellipse([cx - r - 2, y - r - 2, cx + r + 2, y + r + 2], fill=(124, 58, 237, 75))
    draw.ellipse([cx - r, y - r, cx + r, y + r], outline=(255, 255, 255, 220), width=max(1, int(2 * scale)))
    sparkle_len = max(3, int(5 * scale))
    draw.line([(cx - sparkle_len, y), (cx + sparkle_len, y)], fill=(255, 255, 255, 255), width=1)
    draw.line([(cx, y - sparkle_len), (cx, y + sparkle_len)], fill=(255, 255, 255, 255), width=1)


def _draw_interlocking_rings(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 7):
    """Backward compatibility wrapper for celestial connector."""
    _draw_celestial_couple_connector(draw, cx - r - 10, cx + r + 10, cy, scale=1.0)


def get_subtree_width(node: TreeNode) -> int:
    base_w = 110 if not node.spouse else 200
    if not node.children:
        return base_w
    children_w = sum(get_subtree_width(c) for c in node.children) + max(0, len(node.children) - 1) * 24
    return max(base_w, children_w)


def get_subtree_depth(node: TreeNode) -> int:
    if not node.children:
        return 1
    return 1 + max(get_subtree_depth(c) for c in node.children)


def count_subtree_nodes(node: TreeNode) -> int:
    cnt = 1 + (1 if node.spouse else 0)
    for c in node.children:
        cnt += count_subtree_nodes(c)
    return cnt


def _draw_sparkle(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, color: tuple[int, int, int, int] = (245, 158, 11, 255)):
    """Draws a crisp 4-point celestial star/diamond without relying on font glyphs."""
    s = max(2, size)
    inner = max(1, s // 3)
    pts = [
        (cx, cy - s),
        (cx + inner, cy - inner),
        (cx + s, cy),
        (cx + inner, cy + inner),
        (cx, cy + s),
        (cx - inner, cy + inner),
        (cx - s, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(pts, fill=color)


def _generate_celestial_backdrop(width: int, height: int, av_bytes: bytes | None = None) -> Image.Image:
    """Generates a deep celestial night-sky backdrop at 1/6 resolution (<8ms, <1MB RAM)."""
    bw = max(16, width // 6)
    bh = max(16, height // 6)
    bg_small = Image.new("RGB", (bw, bh), (5, 7, 16))
    d_small = ImageDraw.Draw(bg_small)

    for y in range(bh):
        factor = y / max(1, bh - 1)
        r = int(5 * (1 - factor) + 12 * factor)
        g = int(7 * (1 - factor) + 16 * factor)
        b = int(18 * (1 - factor) + 42 * factor)
        d_small.line([(0, y), (bw, y)], fill=(r, g, b))

    nebula = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))

    def add_nebula(cx: int, cy: int, radius: int, rgb: tuple[int, int, int], peak_alpha: int):
        layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        dl = ImageDraw.Draw(layer)
        step = max(3, radius // 10)
        for r in range(radius, 0, -step):
            t = 1.0 - (r / max(1, radius))
            alpha = int(peak_alpha * (t ** 1.6))
            if alpha > 0:
                dl.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(rgb[0], rgb[1], rgb[2], alpha))
        nebula.alpha_composite(layer)

    add_nebula(int(bw * 0.20), int(bh * 0.30), int(bw * 0.32), (124, 58, 237), 68)
    add_nebula(int(bw * 0.80), int(bh * 0.68), int(bw * 0.34), (56, 189, 248), 58)
    add_nebula(int(bw * 0.50), int(bh * 0.18), int(bw * 0.24), (245, 158, 11), 42)
    add_nebula(int(bw * 0.50), int(bh * 0.52), int(bw * 0.28), (139, 92, 246), 40)

    bg_rgba = bg_small.convert("RGBA")
    bg_rgba.alpha_composite(nebula)
    bg = bg_rgba.convert("RGB").resize((width, height), Image.Resampling.BILINEAR)

    d = ImageDraw.Draw(bg, "RGBA")
    rng = random.Random(42)
    star_count = min(140, max(65, (width * height) // 22000))
    for _ in range(star_count):
        sx = rng.randint(24, max(25, width - 24))
        sy = rng.randint(24, max(25, height - 24))
        sz = rng.choice([1, 1, 1, 2, 2])
        alpha = rng.randint(70, 220)
        tint = rng.choice([(255, 255, 255), (210, 228, 255), (245, 225, 255), (255, 240, 200)])
        d.ellipse([sx, sy, sx + sz, sy + sz], fill=(tint[0], tint[1], tint[2], alpha))

    for _ in range(10):
        bx = rng.randint(40, max(41, width - 40))
        by = rng.randint(40, max(41, height - 40))
        _draw_sparkle(d, bx, by, rng.choice([3, 4]), (220, 235, 255, 160))

    return bg


def _fast_glass_backdrop(av_bytes: bytes | None, width: int, height: int, dark_tint: float = 0.68) -> Image.Image:
    """Backward-compatible alias for celestial backdrop generator."""
    return _generate_celestial_backdrop(width, height, av_bytes)


def _render_tree_card(
    focus_user: TreeNode,
    parents: list[TreeNode],            # Parents (direct and step)
    grandparents: list[TreeNode],       # Grandparents
    sibling_clusters: list[TreeNode],   # Every child of parents (including Focus & each sibling with full recursive descendants!)
    family_name: str | None = None,
) -> io.BytesIO:
    has_grandparents = len(grandparents) > 0
    has_parents = len(parents) > 0

    total_relatives = len(parents) + len(grandparents) + sum(count_subtree_nodes(sc) for sc in sibling_clusters)
    is_compact = (total_relatives > 30)

    node_w_base = 78 if is_compact else 94
    node_h_base = 36 if is_compact else 46
    tier_h_base = 112 if is_compact else 145
    cluster_gap_base = 24 if is_compact else 36

    cluster_widths = [get_subtree_width(sc) for sc in sibling_clusters]
    total_sibling_span = sum(cluster_widths) + max(0, len(sibling_clusters) - 1) * cluster_gap_base
    gp_span = len(grandparents) * (node_w_base + 16)
    parent_span = max(node_w_base, len(parents) * (node_w_base + 16))

    max_content_w = max(total_sibling_span, gp_span, parent_span, 760)
    natural_W = max(920, max_content_w + 140)

    max_descendant_depth = max((get_subtree_depth(sc) for sc in sibling_clusters), default=1)
    ancestor_tiers = (1 if has_grandparents else 0) + (1 if has_parents else 0)
    total_tiers = ancestor_tiers + max_descendant_depth

    natural_H = max(460, total_tiers * tier_h_base + 140)

    # Canvas bounds: <=1920x1400 for standard trees (preserves existing assertions), <=3200x2400 for mega-dynasties
    if total_relatives > 35:
        MAX_W = 3200
        MAX_H = 2400
    else:
        MAX_W = 1920
        MAX_H = 1400

    scale_w = MAX_W / natural_W if natural_W > MAX_W else 1.0
    scale_h = MAX_H / natural_H if natural_H > MAX_H else 1.0
    scale = min(scale_w, scale_h, 1.0)

    W = max(920, min(MAX_W, int(natural_W * scale)))
    H = max(460, min(MAX_H, int(natural_H * scale)))
    tier_height = int(tier_h_base * scale)
    cx = W // 2
    pad_x, pad_y = max(16, int(26 * scale)), max(14, int(20 * scale))

    # Single pass fast celestial canvas (convert to RGB before ImageDraw("RGBA") so translucent fills blend over the nebula!)
    bg = _generate_celestial_backdrop(W, H, focus_user.av_bytes).convert("RGB")
    draw = ImageDraw.Draw(bg, "RGBA")

    # Subtle outer celestial frame border (transparent center so the starfield & nebula shine through!)
    frame_r = max(12, int(24 * scale))
    draw.rounded_rectangle(
        [pad_x, pad_y, W - pad_x, H - pad_y],
        radius=frame_r,
        fill=(4, 6, 16, 75),
        outline=(165, 180, 252, 95),
        width=1,
    )
    draw.rounded_rectangle(
        [pad_x + 5, pad_y + 5, W - pad_x - 5, H - pad_y - 5],
        radius=max(8, frame_r - 5),
        outline=(196, 181, 253, 35),
        width=1,
    )
    draw.line([(pad_x + 35, pad_y + 1), (W - pad_x - 35, pad_y + 1)], fill=(224, 231, 255, 130), width=1)

    # Corner ornaments
    orn_len = max(8, int(16 * scale))
    orn_dot = max(4, int(8 * scale))
    _draw_corner_ornament(draw, pad_x + 10, pad_y + 10, 1, 1, length=orn_len, dot_off=orn_dot, line_alpha=120, dot_alpha=180)
    _draw_corner_ornament(draw, W - pad_x - 10, pad_y + 10, -1, 1, length=orn_len, dot_off=orn_dot, line_alpha=120, dot_alpha=180)
    _draw_corner_ornament(draw, pad_x + 10, H - pad_y - 10, 1, -1, length=orn_len, dot_off=orn_dot, line_alpha=120, dot_alpha=180)
    _draw_corner_ornament(draw, W - pad_x - 10, H - pad_y - 10, -1, -1, length=orn_len, dot_off=orn_dot, line_alpha=120, dot_alpha=180)

    # Fonts
    f_title = _load_font(max(9, int(12 * scale)), bold=True)
    f_name = _load_font(max(8, int(10 * scale)), bold=True)
    f_badge = _load_font(max(7, int(8 * scale)), bold=True)
    f_mono = _load_font(max(7, int(9 * scale)), bold=True)

    # Title header pill (dark celestial glass with gold/violet trim + vector sparkles)
    if family_name:
        family_name = html.unescape(family_name)
        clean_name = re.sub(r"^house\s+of\s+", "", family_name.strip(), flags=re.IGNORECASE)
        title_text = f"HOUSE OF {clean_name.upper()}"
    else:
        title_text = f"{focus_user.name.upper()}'S FAMILY DYNASTY"

    tw = f_title.getlength(title_text)
    pill_w = int(tw + 52 * scale)
    pill_h = max(20, int(26 * scale))
    pill_x = (W - pill_w) // 2
    pill_y = pad_y + max(8, int(12 * scale))

    draw.rounded_rectangle(
        [pill_x, pill_y, pill_x + pill_w, pill_y + pill_h],
        radius=max(6, int(13 * scale)),
        fill=(14, 18, 38, 235),
        outline=(167, 139, 250, 170),
        width=1,
    )
    f_title.draw(draw, ((W - tw) // 2, pill_y + max(3, int(5 * scale))), title_text, fill=(240, 244, 255, 255))
    _draw_sparkle(draw, pill_x + max(10, int(14 * scale)), pill_y + pill_h // 2, max(3, int(4 * scale)), (245, 158, 11, 240))
    _draw_sparkle(draw, pill_x + pill_w - max(10, int(14 * scale)), pill_y + pill_h // 2, max(3, int(4 * scale)), (245, 158, 11, 240))

    # Node Card Dimensions
    node_w = max(56, int(node_w_base * scale))
    node_h = max(30, int(node_h_base * scale))

    def render_node(x: int, y: int, node: TreeNode, is_focus: bool = False, role_label: str | None = None):
        half_w = node_w // 2
        half_h = node_h // 2
        card_rect = [x - half_w, y - half_h, x + half_w, y + half_h]
        radius = max(6, int(8 * scale))

        if is_focus:
            # Outer celestial gold/violet aura
            draw.rounded_rectangle(
                [card_rect[0] - 3, card_rect[1] - 3, card_rect[2] + 3, card_rect[3] + 3],
                radius=radius + 3,
                outline=(245, 158, 11, 130),
                width=2,
            )
            draw.rounded_rectangle(
                card_rect,
                radius=radius,
                fill=(24, 20, 52, 240),
                outline=(251, 191, 36, 245),
                width=max(1, int(2 * scale)),
            )
        else:
            r_lbl = role_label or node.role or "Member"
            if r_lbl == "Spouse":
                border_col = (192, 132, 252, 175)
                fill_col = (22, 18, 46, 225)
            elif r_lbl in ("Parent", "Grandparent"):
                border_col = (56, 189, 248, 150)
                fill_col = (13, 22, 44, 225)
            elif r_lbl in ("Child", "Grandchild"):
                border_col = (129, 140, 248, 145)
                fill_col = (14, 20, 42, 225)
            else:
                border_col = (148, 163, 184, 95)
                fill_col = (12, 16, 34, 215)
            draw.rounded_rectangle(
                card_rect,
                radius=radius,
                fill=fill_col,
                outline=border_col,
                width=1,
            )

        # Avatar or Monogram
        av_bytes = getattr(node, "av_bytes", None)
        has_av = av_bytes is not None
        icon_sz = max(16, min(int(24 * scale), node_h - 8))
        icon_x = x - half_w + icon_sz // 2 + max(4, int(5 * scale))
        icon_y = y

        if has_av:
            try:
                av_img = _safe_circle_avatar(av_bytes, icon_sz)
                bg.paste(av_img, (icon_x - icon_sz // 2, icon_y - icon_sz // 2), av_img)
                av_border_color = (251, 191, 36, 245) if is_focus else (56, 189, 248, 210)
                draw.ellipse(
                    [icon_x - icon_sz // 2, icon_y - icon_sz // 2, icon_x + icon_sz // 2, icon_y + icon_sz // 2],
                    outline=av_border_color,
                    width=1,
                )
            except Exception:
                has_av = False

        name_str = node.name if isinstance(node.name, str) and node.name else f"User {node.uid}"
        if not has_av:
            m_r = icon_sz // 2
            draw.ellipse(
                [icon_x - m_r, icon_y - m_r, icon_x + m_r, icon_y + m_r],
                fill=(22, 28, 54, 245),
                outline=(129, 140, 248, 160),
                width=1,
            )
            initial = (name_str[:1] if name_str else "U").upper()
            mw = f_mono.getlength(initial)
            f_mono.draw(draw, (icon_x - mw // 2, icon_y - max(4, int(6 * scale))), initial, fill=(224, 231, 255, 245))

        text_left = icon_x + icon_sz // 2 + max(3, int(4 * scale))
        avail_w = (x + half_w) - text_left - max(2, int(4 * scale))

        n_txt = name_str
        while len(n_txt) > 2 and f_name.getlength(n_txt) > avail_w:
            n_txt = n_txt[:-1]
        name_y = y - half_h + max(3, int(4 * scale))
        name_fill = (255, 255, 255, 255) if is_focus else (235, 240, 255, 235)
        f_name.draw(draw, (text_left, name_y), n_txt, fill=name_fill)

        role_txt = role_label or node.role or "Member"
        rw = f_badge.getlength(role_txt)
        rb_w = int(rw + max(6, int(8 * scale)))
        rb_h = max(10, int(13 * scale))
        rb_x = x + half_w - rb_w - max(3, int(4 * scale))
        rb_y = y + half_h - rb_h - max(2, int(3 * scale))

        if is_focus:
            draw.rounded_rectangle(
                [rb_x, rb_y, rb_x + rb_w, rb_y + rb_h],
                radius=max(3, int(5 * scale)),
                fill=(245, 158, 11, 240),
                outline=(255, 255, 255, 140),
                width=1,
            )
            f_badge.draw(draw, (rb_x + max(3, int(4 * scale)), rb_y + max(1, int(1 * scale))), role_txt, fill=(10, 12, 22, 255))
        elif role_txt == "Spouse":
            draw.rounded_rectangle(
                [rb_x, rb_y, rb_x + rb_w, rb_y + rb_h],
                radius=max(3, int(5 * scale)),
                fill=(147, 51, 234, 225),
                outline=(233, 213, 255, 110),
                width=1,
            )
            f_badge.draw(draw, (rb_x + max(3, int(4 * scale)), rb_y + max(1, int(1 * scale))), role_txt, fill=(255, 255, 255, 255))
        else:
            draw.rounded_rectangle(
                [rb_x, rb_y, rb_x + rb_w, rb_y + rb_h],
                radius=max(3, int(5 * scale)),
                fill=(24, 32, 60, 235),
                outline=(129, 140, 248, 80),
                width=1,
            )
            f_badge.draw(draw, (rb_x + max(3, int(4 * scale)), rb_y + max(1, int(1 * scale))), role_txt, fill=(199, 210, 254, 245))

    curr_tier_y = pad_y + max(50, int(70 * scale))

    # Grandparents Tier
    tier_gp_y = 0
    gp_centers: dict[int, int] = {}
    if has_grandparents:
        tier_gp_y = curr_tier_y + node_h // 2
        curr_tier_y += tier_height
        gp_count = len(grandparents)
        scaled_gp_gap = int(110 * scale)
        span_gp = (gp_count - 1) * scaled_gp_gap
        start_gp_x = cx - span_gp // 2
        for i, gp in enumerate(grandparents):
            gx = start_gp_x + i * scaled_gp_gap
            gp_centers[gp.uid] = gx
            render_node(gx, tier_gp_y, gp, role_label="Grandparent")
        # Draw couple connectors between married grandparents who are adjacent
        for i in range(len(grandparents) - 1):
            g1, g2 = grandparents[i], grandparents[i + 1]
            if getattr(g1, "spouse_uid", None) == g2.uid or getattr(g2, "spouse_uid", None) == g1.uid:
                _draw_celestial_couple_connector(draw, gp_centers[g1.uid] + node_w // 2, gp_centers[g2.uid] - node_w // 2, tier_gp_y, scale)

    # Parents Tier
    tier_p_y = 0
    parent_drop_x = cx
    if has_parents:
        tier_p_y = curr_tier_y + node_h // 2
        curr_tier_y += tier_height

        parent_groups = []
        visited_p = set()
        for p in parents:
            if p.uid in visited_p:
                continue
            visited_p.add(p.uid)
            partner = next(
                (
                    other for other in parents
                    if other.uid not in visited_p and (
                        getattr(other, "spouse_uid", None) == p.uid
                        or getattr(p, "spouse_uid", None) == other.uid
                    )
                ),
                None
            )
            if partner:
                visited_p.add(partner.uid)
                parent_groups.append(("couple", p, partner))
            else:
                parent_groups.append(("single", p))

        grp_w_couple = int(200 * scale)
        grp_w_single = int(110 * scale)
        group_widths = [grp_w_couple if g[0] == "couple" else grp_w_single for g in parent_groups]
        gap_p = int(cluster_gap_base * scale)
        total_p_span = sum(group_widths) + max(0, len(parent_groups) - 1) * gap_p
        curr_p_x = cx - total_p_span // 2

        pair_offset = int(48 * scale)
        chosen_drop_x = None
        parent_node_xs: list[int] = []
        for i, g in enumerate(parent_groups):
            gw = group_widths[i]
            g_center = curr_p_x + gw // 2
            if g[0] == "single":
                p = g[1]
                render_node(g_center, tier_p_y, p, is_focus=p.is_focus, role_label=p.role or "Parent")
                parent_node_xs.append(g_center)
                if (p.role == "Parent" or p.is_focus) and chosen_drop_x is None:
                    chosen_drop_x = g_center
            else:
                p1, p2 = g[1], g[2]
                p1_x = g_center - pair_offset
                p2_x = g_center + pair_offset
                render_node(p1_x, tier_p_y, p1, is_focus=p1.is_focus, role_label=p1.role or "Parent")
                render_node(p2_x, tier_p_y, p2, is_focus=p2.is_focus, role_label=p2.role or "Parent")
                _draw_celestial_couple_connector(draw, p1_x + node_w // 2, p2_x - node_w // 2, tier_p_y, scale)
                parent_node_xs.append(g_center)
                if (p1.role in ("Parent", "Focus") or p2.role in ("Parent", "Focus") or p1.is_focus or p2.is_focus) and chosen_drop_x is None:
                    chosen_drop_x = g_center
            curr_p_x += gw + gap_p

        parent_drop_x = chosen_drop_x if chosen_drop_x is not None else cx
        if has_grandparents and tier_gp_y:
            gp_bottom_y = tier_gp_y + node_h // 2
            p_top_y = tier_p_y - node_h // 2
            gp_bus_y = (gp_bottom_y + p_top_y) // 2
            draw.line([(cx, gp_bottom_y), (cx, gp_bus_y)], fill=(165, 180, 252, 110), width=2)
            draw.line([(min(cx, parent_drop_x), gp_bus_y), (max(cx, parent_drop_x), gp_bus_y)], fill=(165, 180, 252, 110), width=2)
            draw.line([(parent_drop_x, gp_bus_y), (parent_drop_x, p_top_y)], fill=(165, 180, 252, 110), width=2)
            draw.ellipse([parent_drop_x - 2, p_top_y - 2, parent_drop_x + 2, p_top_y + 2], fill=(224, 231, 255, 200))

    # Sibling / Focus Tier
    tier_sib_y = curr_tier_y + node_h // 2

    # Recursive Tree Renderer
    def render_subtree(node: TreeNode, center_x: int, y: int, is_focus_node: bool = False, default_role: str = "Child"):
        is_foc = is_focus_node or getattr(node, "is_focus", False)
        role_lbl = default_role
        if is_foc:
            role_lbl = "Focus"

        pair_offset = int(48 * scale)
        if node.spouse:
            f_x = center_x - pair_offset
            sp_x = center_x + pair_offset
            sp_is_foc = getattr(node.spouse, "is_focus", False)
            render_node(f_x, y, node, is_focus=is_foc, role_label=role_lbl)
            render_node(sp_x, y, node.spouse, is_focus=sp_is_foc, role_label="Focus" if sp_is_foc else ("Spouse" if is_foc else (node.spouse.role or "In-law")))
            _draw_celestial_couple_connector(draw, f_x + node_w // 2, sp_x - node_w // 2, y, scale)
            drop_start_y = y + node_h // 2
        else:
            render_node(center_x, y, node, is_focus=is_foc, role_label=role_lbl)
            drop_start_y = y + node_h // 2

        if node.children:
            child_tier_y = y + tier_height
            bus_y = y + int(tier_height * 0.48)
            draw.line([(center_x, drop_start_y), (center_x, bus_y)], fill=(165, 180, 252, 115), width=2)

            k_widths = [int(get_subtree_width(c) * scale) for c in node.children]
            k_gap = int(18 * scale) if is_compact else int(24 * scale)
            k_total_span = sum(k_widths) + max(0, len(node.children) - 1) * k_gap
            k_curr_x = center_x - k_total_span // 2

            if len(node.children) > 1:
                first_k_mid = k_curr_x + k_widths[0] // 2
                last_k_mid = k_curr_x + k_total_span - k_widths[-1] // 2
                draw.line([(first_k_mid, bus_y), (last_k_mid, bus_y)], fill=(165, 180, 252, 115), width=2)

            for j, kid in enumerate(node.children):
                kw = k_widths[j]
                kid_center_x = k_curr_x + kw // 2
                kid_top = child_tier_y - node_h // 2
                draw.line([(kid_center_x, bus_y), (kid_center_x, kid_top)], fill=(165, 180, 252, 115), width=2)
                draw.ellipse([kid_center_x - 2, kid_top - 2, kid_center_x + 2, kid_top + 2], fill=(224, 231, 255, 210))
                render_subtree(kid, kid_center_x, child_tier_y, is_focus_node=False, default_role=kid.role or "Child")
                k_curr_x += kw + k_gap

    # Layout Sibling Clusters across canvas
    scaled_cluster_widths = [int(w * scale) for w in cluster_widths]
    scaled_cluster_gap = int(cluster_gap_base * scale)
    scaled_total_sib_span = sum(scaled_cluster_widths) + max(0, len(sibling_clusters) - 1) * scaled_cluster_gap
    start_cluster_x = cx - scaled_total_sib_span // 2
    curr_x = start_cluster_x
    cluster_top_xs = []

    pair_offset = int(48 * scale)
    for i, sc in enumerate(sibling_clusters):
        cw = scaled_cluster_widths[i]
        c_center = curr_x + cw // 2
        is_foc = (sc.uid == focus_user.uid) or getattr(sc, "is_focus", False)

        top_pos = c_center - pair_offset if sc.spouse else c_center
        cluster_top_xs.append(top_pos)

        render_subtree(sc, c_center, tier_sib_y, is_focus_node=is_foc, default_role="Focus" if is_foc else (sc.role or "Sibling"))
        curr_x += cw + scaled_cluster_gap

    # Parent to Sibling Clusters Branch Bar
    if has_parents and cluster_top_xs:
        p_drop_start = tier_p_y + node_h // 2
        branch_y = tier_sib_y - max(16, int(24 * scale))
        min_x = min(min(cluster_top_xs), parent_drop_x)
        max_x = max(max(cluster_top_xs), parent_drop_x)

        draw.line([(parent_drop_x, p_drop_start), (parent_drop_x, branch_y)], fill=(165, 180, 252, 120), width=2)
        if len(cluster_top_xs) > 1 or min_x != max_x:
            draw.line([(min_x, branch_y), (max_x, branch_y)], fill=(165, 180, 252, 120), width=2)

        for top_x in cluster_top_xs:
            top_y = tier_sib_y - node_h // 2
            draw.line([(top_x, branch_y), (top_x, top_y)], fill=(165, 180, 252, 120), width=2)
            draw.ellipse([top_x - 2, top_y - 2, top_x + 2, top_y + 2], fill=(224, 231, 255, 210))

    # Total relatives footer
    stats_text = f"FAMILY DYNASTY NETWORK   •   {total_relatives}   TOTAL MEMBERS"
    stw = f_title.getlength(stats_text)
    spill_w = int(stw + 52 * scale)
    spill_h = max(18, int(22 * scale))
    spill_x = (W - spill_w) // 2
    spill_y = H - pad_y - max(14, int(22 * scale))
    draw.rounded_rectangle(
        [spill_x, spill_y, spill_x + spill_w, spill_y + spill_h],
        radius=max(6, int(11 * scale)),
        fill=(14, 18, 38, 235),
        outline=(167, 139, 250, 150),
        width=1,
    )
    f_title.draw(draw, ((W - stw) // 2, spill_y + max(2, int(4 * scale))), stats_text, fill=(224, 231, 255, 255))
    _draw_sparkle(draw, spill_x + max(10, int(14 * scale)), spill_y + spill_h // 2, max(2, int(3 * scale)), (245, 158, 11, 220))
    _draw_sparkle(draw, spill_x + spill_w - max(10, int(14 * scale)), spill_y + spill_h // 2, max(2, int(3 * scale)), (245, 158, 11, 220))

    out = io.BytesIO()
    bg.save(out, format="PNG", compress_level=1)
    out.seek(0)
    return out



PINK_LOTUS = "<:pinklotus:1263556545686405170>"
RED_LOTUS = "<:redlotus:1263556248310386800>"


async def _edit_v2_or_fallback(
    interaction_or_msg: discord.Interaction | discord.Message,
    view: OwnedLayoutView,
    text: str | None = None,
    *,
    attachments: list[discord.File] | None = None,
) -> None:
    if text is not None:
        view.status_text = text
    view.rebuild()
    if hasattr(interaction_or_msg, "response"):
        inter = interaction_or_msg
        resp = getattr(inter, "response", None)
        is_done = False
        if resp and callable(getattr(resp, "is_done", None)):
            val = resp.is_done()
            if isinstance(val, bool):
                is_done = val
        if not is_done and resp and hasattr(resp, "edit_message"):
            kwargs = {"view": view}
            if attachments is not None:
                kwargs["attachments"] = attachments
            await resp.edit_message(**kwargs)
            return
        msg = getattr(inter, "message", None) or view.message
        if msg and hasattr(msg, "edit"):
            kwargs = {"view": view}
            if attachments is not None:
                kwargs["attachments"] = attachments
            await msg.edit(**kwargs)
    elif hasattr(interaction_or_msg, "edit"):
        kwargs = {"view": view}
        if attachments is not None:
            kwargs["attachments"] = attachments
        await interaction_or_msg.edit(**kwargs)


# ── Marriage Proposal View ─────────────────────────────────────────
class MarryProposalView(OwnedLayoutView):
    def __init__(self, author: discord.Member, target: discord.Member, cog: "Social"):
        self.author = author
        self.target = target
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = f"{target.mention}, **{author.display_name}** has proposed to you ✦"
        self.image_url: str | None = None
        super().__init__(author_id=target.id, allowed_user_ids={target.id}, timeout=60)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.accept_btn = discord.ui.Button(
            label="accept",
            style=discord.ButtonStyle.secondary,
            emoji=PINK_LOTUS,
            disabled=done,
        )
        self.accept_btn.callback = lambda inter: self.accept(inter, self.accept_btn)
        self.decline_btn = discord.ui.Button(
            label="decline",
            style=discord.ButtonStyle.secondary,
            emoji=RED_LOTUS,
            disabled=done,
        )
        self.decline_btn.callback = lambda inter: self.decline(inter, self.decline_btn)

        children: list[discord.ui.Item] = [discord.ui.TextDisplay(self.status_text)]
        if self.image_url:
            children.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=self.image_url)))
        children.append(discord.ui.ActionRow(self.accept_btn, self.decline_btn))
        self.add_item(panel(self.guild_id, *children))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("-# this proposal isn't for you", ephemeral=True)
            return False
        return True

    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        try:
            resp = getattr(interaction, "response", None)
            defer_fn = getattr(resp, "defer", None)
            is_done_fn = getattr(resp, "is_done", None)
            already_done = is_done_fn() if callable(is_done_fn) else False
            if not isinstance(already_done, bool):
                already_done = False
            deferred = already_done
            if not deferred and defer_fn is not None and inspect.iscoroutinefunction(defer_fn):
                try:
                    await defer_fn()
                    deferred = True
                except Exception:
                    pass

            a, b = _ordered_pair(self.author.id, self.target.id)
            lock_a = self.cog._get_user_lock(a)
            lock_b = self.cog._get_user_lock(b)
            invalid = False
            ok = False
            async with lock_a:
                async with lock_b if lock_b is not lock_a else contextlib.nullcontext():
                    async with self.cog._db_lock:
                        m1 = await self.cog.get_marriage(self.author.id)
                        m2 = await self.cog.get_marriage(self.target.id)
                        if m1 or m2:
                            invalid = True
                        else:
                            graph = await self.cog.load_family_graph((self.author.id, self.target.id))
                            if self.target.id in graph.get_component(self.author.id):
                                invalid = True
                            else:
                                ok = await self.cog._create_marriage_unlocked(
                                    self.author.id, self.target.id, interaction.guild_id or 0
                                )
                                if ok:
                                    await self.cog._record_proposal_result_unlocked(
                                        self.author.id, self.target.id, accepted=True
                                    )

            if invalid or not ok:
                try:
                    await _edit_v2_or_fallback(
                        interaction, self, "-# relationship is no longer valid (family tree changed)!"
                    )
                except discord.HTTPException:
                    pass
                return

            if not deferred and defer_fn is not None and callable(defer_fn):
                try:
                    await defer_fn()
                except Exception:
                    pass
            try:
                av1_bytes = await self.cog._fetch_avatar(self.author)
                av2_bytes = await self.cog._fetch_avatar(self.target)
                now_dt = datetime.now(timezone.utc)
                date_str = now_dt.strftime("%b %d, %Y")
                stats = await self.cog.get_proposal_stats(self.author.id)
                sent, recv, _, _ = stats
                card_buf = await asyncio.to_thread(
                    _render_marriage_card,
                    av1_bytes,
                    av2_bytes,
                    self.author.display_name,
                    self.target.display_name,
                    f"@{self.author.name}",
                    f"@{self.target.name}",
                    "Just Married ✦",
                    date_str,
                    sent,
                    recv,
                    "✦  N E W L Y W E D S  ✦",
                    0,
                )
                file = discord.File(card_buf, filename="wedding.png")
                self.image_url = "attachment://wedding.png"
                await _edit_v2_or_fallback(
                    interaction,
                    self,
                    f"-# {self.author.mention} and {self.target.mention} are now married ✦",
                    attachments=[file],
                )
            except Exception as e:
                log.warning(f"error rendering wedding card: {e}")
                await _edit_v2_or_fallback(
                    interaction,
                    self,
                    f"-# {self.author.mention} and {self.target.mention} are now married ✦",
                )
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        try:
            await self.cog.record_proposal_result(self.author.id, self.target.id, accepted=False)
            await _edit_v2_or_fallback(
                interaction,
                self,
                f"-# {self.target.mention} declined {self.author.mention}'s proposal",
            )
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = f"-# proposal from {self.author.mention} to {self.target.mention} timed out"
        self.rebuild()
        self.disable_all()
        try:
            if self.message:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()


# ── Adoption Proposal View ─────────────────────────────────────────
class AdoptProposalView(OwnedLayoutView):
    def __init__(self, author: discord.Member, target: discord.Member, cog: "Social"):
        self.author = author
        self.target = target
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = f"{target.mention}, **{author.display_name}** wants to adopt you ✦"
        super().__init__(author_id=target.id, allowed_user_ids={target.id}, timeout=60)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.accept_btn = discord.ui.Button(
            label="accept",
            style=discord.ButtonStyle.secondary,
            emoji=PINK_LOTUS,
            disabled=done,
        )
        self.accept_btn.callback = lambda inter: self.accept(inter, self.accept_btn)
        self.decline_btn = discord.ui.Button(
            label="decline",
            style=discord.ButtonStyle.secondary,
            emoji=RED_LOTUS,
            disabled=done,
        )
        self.decline_btn.callback = lambda inter: self.decline(inter, self.decline_btn)

        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(self.accept_btn, self.decline_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("-# this proposal isn't for you", ephemeral=True)
            return False
        return True

    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        try:
            resp = getattr(interaction, "response", None)
            defer_fn = getattr(resp, "defer", None)
            is_done_fn = getattr(resp, "is_done", None)
            already_done = is_done_fn() if callable(is_done_fn) else False
            if isinstance(already_done, bool) and not already_done and defer_fn is not None and inspect.iscoroutinefunction(defer_fn):
                try:
                    await defer_fn()
                except Exception:
                    pass
            a, b = _ordered_pair(self.author.id, self.target.id)
            lock_a = self.cog._get_user_lock(a)
            lock_b = self.cog._get_user_lock(b)
            invalid = False
            ok = False
            parents: list[int] = []
            author_m = None
            async with lock_a:
                async with lock_b if lock_b is not lock_a else contextlib.nullcontext():
                    async with self.cog._db_lock:
                        parents = await self.cog.get_parents(self.target.id)
                        if len(parents) >= 2 or self.author.id in parents:
                            invalid = True
                        else:
                            author_m = await self.cog.get_marriage(self.author.id)
                            author_sp = author_m[0] if author_m else None
                            if len(parents) == 1:
                                p1_id = parents[0]
                                if not author_sp or author_sp != p1_id:
                                    invalid = True
                            if not invalid:
                                graph = await self.cog.load_family_graph((self.author.id, self.target.id))
                                if graph.is_ancestor_or_descendant(self.author.id, self.target.id):
                                    invalid = True
                                elif self.target.id in graph.get_component(self.author.id):
                                    if not (len(parents) == 1 and author_sp in parents):
                                        invalid = True
                                elif len(parents) == 0 and author_sp:
                                    if (
                                        self.target.id == author_sp
                                        or self.target.id in graph.get_component(author_sp)
                                        or graph.is_ancestor_or_descendant(author_sp, self.target.id)
                                    ):
                                        invalid = True
                            if not invalid:
                                ok = await self.cog._create_adoption_unlocked(
                                    self.author.id, self.target.id, interaction.guild_id or 0
                                )

            if invalid or not ok:
                try:
                    await _edit_v2_or_fallback(
                        interaction, self, "-# relationship is no longer valid (family tree changed)!"
                    )
                except discord.HTTPException:
                    pass
                return

            if len(parents) == 0 and author_m:
                adopt_text = f"-# {self.target.mention} is now adopted by {self.author.mention} & <@{author_m[0]}> ✦"
            else:
                adopt_text = f"-# {self.target.mention} is now adopted by {self.author.mention} ✦"
            await _edit_v2_or_fallback(interaction, self, adopt_text)
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        try:
            await _edit_v2_or_fallback(
                interaction,
                self,
                f"-# {self.target.mention} declined {self.author.mention}'s adoption request",
            )
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = f"-# adoption proposal from {self.author.mention} to {self.target.mention} timed out"
        self.rebuild()
        self.disable_all()
        try:
            if self.message:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()


# ── Make Parent Proposal View ──────────────────────────────────────
class MakeParentProposalView(OwnedLayoutView):
    def __init__(self, author: discord.Member, target: discord.Member, cog: "Social"):
        self.author = author
        self.target = target
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = f"{target.mention}, **{author.display_name}** wants you to be their parent ✦"
        super().__init__(author_id=target.id, allowed_user_ids={target.id}, timeout=60)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.accept_btn = discord.ui.Button(
            label="accept",
            style=discord.ButtonStyle.secondary,
            emoji=PINK_LOTUS,
            disabled=done,
        )
        self.accept_btn.callback = lambda inter: self.accept(inter, self.accept_btn)
        self.decline_btn = discord.ui.Button(
            label="decline",
            style=discord.ButtonStyle.secondary,
            emoji=RED_LOTUS,
            disabled=done,
        )
        self.decline_btn.callback = lambda inter: self.decline(inter, self.decline_btn)

        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(self.accept_btn, self.decline_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target.id:
            await interaction.response.send_message("-# this proposal isn't for you", ephemeral=True)
            return False
        return True

    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        try:
            resp = getattr(interaction, "response", None)
            defer_fn = getattr(resp, "defer", None)
            is_done_fn = getattr(resp, "is_done", None)
            already_done = is_done_fn() if callable(is_done_fn) else False
            if isinstance(already_done, bool) and not already_done and defer_fn is not None and inspect.iscoroutinefunction(defer_fn):
                try:
                    await defer_fn()
                except Exception:
                    pass
            a, b = _ordered_pair(self.author.id, self.target.id)
            lock_a = self.cog._get_user_lock(a)
            lock_b = self.cog._get_user_lock(b)
            invalid = False
            ok = False
            async with lock_a:
                async with lock_b if lock_b is not lock_a else contextlib.nullcontext():
                    async with self.cog._db_lock:
                        parents = await self.cog.get_parents(self.author.id)
                        if len(parents) >= 2 or self.target.id in parents:
                            invalid = True
                        else:
                            target_m = await self.cog.get_marriage(self.target.id)
                            target_sp = target_m[0] if target_m else None
                            if len(parents) == 1:
                                p1_id = parents[0]
                                if not target_sp or target_sp != p1_id:
                                    invalid = True
                            if not invalid:
                                graph = await self.cog.load_family_graph((self.target.id, self.author.id))
                                if graph.is_ancestor_or_descendant(self.target.id, self.author.id):
                                    invalid = True
                                elif self.author.id in graph.get_component(self.target.id):
                                    if not (len(parents) == 1 and target_sp in parents):
                                        invalid = True
                                elif len(parents) == 0 and target_sp:
                                    if (
                                        self.author.id == target_sp
                                        or self.author.id in graph.get_component(target_sp)
                                        or graph.is_ancestor_or_descendant(target_sp, self.author.id)
                                    ):
                                        invalid = True
                            if not invalid:
                                ok = await self.cog._create_adoption_unlocked(
                                    self.target.id, self.author.id, interaction.guild_id or 0
                                )

            if invalid or not ok:
                try:
                    await _edit_v2_or_fallback(
                        interaction, self, "-# relationship is no longer valid (family tree changed)!"
                    )
                except discord.HTTPException:
                    pass
                return

            await _edit_v2_or_fallback(
                interaction,
                self,
                f"-# {self.target.mention} is now the parent of {self.author.mention} ✦",
            )
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        try:
            await _edit_v2_or_fallback(
                interaction,
                self,
                f"-# {self.target.mention} declined to be {self.author.mention}'s parent",
            )
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = f"-# parent request from {self.author.mention} to {self.target.mention} timed out"
        self.rebuild()
        self.disable_all()
        try:
            if self.message:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass
        finally:
            self.cog._release_locks(self.author.id, self.target.id)
            self.stop()


# ── Disown Confirmation View ───────────────────────────────────────
class DisownConfirmView(OwnedLayoutView):
    def __init__(self, author: discord.Member, child_id: int, cog: "Social"):
        self.author = author
        self.child_id = child_id
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = f"-# are you sure you want to disown <@{child_id}>?"
        super().__init__(author_id=author.id, timeout=30)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.confirm_btn = action_button("disown", lambda inter: self.confirm(inter, self.confirm_btn), disabled=done)
        self.cancel_btn = action_button("cancel", lambda inter: self.cancel(inter, self.cancel_btn), disabled=done)
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(self.confirm_btn, self.cancel_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("-# not your confirmation", ephemeral=True)
            return False
        return True

    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        await self.cog.delete_adoption(self.author.id, self.child_id)
        await _edit_v2_or_fallback(interaction, self, f"-# you have disowned <@{self.child_id}>")
        self.stop()

    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        await _edit_v2_or_fallback(interaction, self, "-# disown cancelled")
        self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = "-# disown confirmation timed out"
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


# ── Emancipate Confirmation View ───────────────────────────────────
class EmancipateConfirmView(OwnedLayoutView):
    def __init__(self, author: discord.Member, parent_ids: list[int], cog: "Social"):
        self.author = author
        self.parent_ids = parent_ids
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = "-# are you sure you want to emancipate from your parents?"
        super().__init__(author_id=author.id, timeout=30)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.confirm_btn = action_button("emancipate", lambda inter: self.confirm(inter, self.confirm_btn), disabled=done)
        self.cancel_btn = action_button("cancel", lambda inter: self.cancel(inter, self.cancel_btn), disabled=done)
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(self.confirm_btn, self.cancel_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("-# not your confirmation", ephemeral=True)
            return False
        return True

    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        await self.cog.emancipate_child(self.author.id, self.parent_ids)
        await _edit_v2_or_fallback(interaction, self, "-# you have emancipated and left your family lineage ✦")
        self.stop()

    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        await _edit_v2_or_fallback(interaction, self, "-# emancipation cancelled")
        self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = "-# emancipation confirmation timed out"
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


# ── Divorce Confirmation View ──────────────────────────────────────
class DivorceConfirmView(OwnedLayoutView):
    def __init__(self, author: discord.Member, partner_id: int, cog: "Social"):
        self.author = author
        self.partner_id = partner_id
        self.cog = cog
        self.value = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        self.status_text = f"-# are you sure you want to divorce <@{partner_id}>?"
        super().__init__(author_id=author.id, timeout=30)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        done = self.value is not None
        self.confirm_btn = action_button("divorce", lambda inter: self.confirm(inter, self.confirm_btn), disabled=done)
        self.cancel_btn = action_button("cancel", lambda inter: self.cancel(inter, self.cancel_btn), disabled=done)
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(self.confirm_btn, self.cancel_btn),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("-# not your confirmation", ephemeral=True)
            return False
        return True

    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = True
        self.disable_all()
        await self.cog.archive_marriage(self.author.id)
        await _edit_v2_or_fallback(interaction, self, f"-# you have divorced <@{self.partner_id}>")
        self.stop()

    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.value is not None:
            return
        self.value = False
        self.disable_all()
        await _edit_v2_or_fallback(interaction, self, "-# divorce cancelled")
        self.stop()

    async def on_timeout(self):
        if self.value is not None:
            return
        self.value = False
        self.status_text = "-# divorce confirmation timed out"
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


# ── Interactive Rock-Paper-Scissors View ──────────────────────────
class RPSView(OwnedLayoutView):
    CHOICES = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
    BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}

    def __init__(self, author: discord.Member, opponent: discord.Member | None = None):
        self.author = author
        self.opponent = opponent
        self.p1_choice: str | None = None
        self.p2_choice: str | None = None
        self.finished = False
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        if opponent:
            self.status_text = f"{author.mention} challenged {opponent.mention} to rock-paper-scissors — make your picks"
            allowed = {author.id, opponent.id}
        else:
            self.status_text = "-# choose your move:"
            allowed = {author.id}
        super().__init__(author_id=author.id, allowed_user_ids=allowed, timeout=45)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        btn_r = action_button("rock", lambda i: self.rock(i, btn_r), emoji="🪨", disabled=self.finished)
        btn_p = action_button("paper", lambda i: self.paper(i, btn_p), emoji="📄", disabled=self.finished)
        btn_s = action_button("scissors", lambda i: self.scissors(i, btn_s), emoji="✂️", disabled=self.finished)
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self.status_text),
                discord.ui.ActionRow(btn_r, btn_p, btn_s),
            )
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        allowed = [self.author.id]
        if self.opponent:
            allowed.append(self.opponent.id)
        if interaction.user.id not in allowed:
            await interaction.response.send_message("-# not your game", ephemeral=True)
            return False
        return True

    async def _handle_choice(self, interaction: discord.Interaction, choice: str):
        if self.finished:
            return await interaction.response.send_message("-# game already finished", ephemeral=True)
        if self.opponent is None:
            bot_choice = random.choice(list(self.CHOICES.keys()))
            self.finished = True
            if choice == bot_choice:
                res = f"tie — both chose {self.CHOICES[choice]}"
            elif self.BEATS[choice] == bot_choice:
                res = f"you won — {self.CHOICES[choice]} beats {self.CHOICES[bot_choice]}"
            else:
                res = f"you lost — {self.CHOICES[bot_choice]} beats {self.CHOICES[choice]}"
            await _edit_v2_or_fallback(interaction, self, f"-# {res}")
            self.stop()
            return

        if interaction.user.id == self.author.id:
            if self.p1_choice is not None:
                return await interaction.response.send_message("-# you already picked", ephemeral=True)
            self.p1_choice = choice
            await interaction.response.send_message(f"-# you selected {self.CHOICES[choice]}", ephemeral=True)
        else:
            if self.p2_choice is not None:
                return await interaction.response.send_message("-# you already picked", ephemeral=True)
            self.p2_choice = choice
            await interaction.response.send_message(f"-# you selected {self.CHOICES[choice]}", ephemeral=True)

        if self.p1_choice and self.p2_choice:
            self.finished = True
            c1, c2 = self.p1_choice, self.p2_choice
            e1, e2 = self.CHOICES[c1], self.CHOICES[c2]
            if c1 == c2:
                winner_text = f"tie — both picked {e1}"
            elif self.BEATS[c1] == c2:
                winner_text = f"{self.author.mention} won ({e1} beats {e2})"
            else:
                winner_text = f"{self.opponent.mention} won ({e2} beats {e1})"

            self.status_text = f"-# {winner_text}"
            self.rebuild()
            if self.message:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass
            self.stop()

    async def rock(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        await self._handle_choice(interaction, "rock")

    async def paper(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        await self._handle_choice(interaction, "paper")

    async def scissors(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        await self._handle_choice(interaction, "scissors")

    async def on_timeout(self):
        if self.finished:
            return
        self.finished = True
        self.status_text = "-# rps game timed out"
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


# ── Interactive Trivia View ────────────────────────────────────────
class TriviaView(OwnedLayoutView):
    def __init__(
        self,
        author: discord.Member,
        correct_answer: str,
        all_options: list[str],
        *,
        question: str = "",
        category: str = "general",
        difficulty: str = "medium",
    ):
        self.author = author
        self.correct_answer = correct_answer
        self.all_options = list(all_options)
        self.question = question
        self.category = category
        self.difficulty = difficulty
        self.answered = False
        self.chosen_answer: str | None = None
        self.result_text: str | None = None
        self.guild_id = getattr(getattr(author, "guild", None), "id", None)
        super().__init__(author_id=author.id, timeout=25)
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        children: list[discord.ui.Item] = []
        if self.question:
            children.append(title_row(f"**trivia ({self.difficulty.lower()})**"))
            children.append(sep())
            children.append(discord.ui.TextDisplay(f"**{self.question}**\n-# category: {self.category.lower()}"))
        if self.result_text:
            children.append(discord.ui.TextDisplay(self.result_text))

        buttons: list[discord.ui.Button] = []
        for idx, opt in enumerate(self.all_options):
            style = discord.ButtonStyle.secondary
            if self.answered:
                if opt == self.correct_answer:
                    style = discord.ButtonStyle.success
                elif opt == self.chosen_answer:
                    style = discord.ButtonStyle.danger
            btn = discord.ui.Button(
                label=opt[:80],
                style=style,
                custom_id=f"trivia_{idx}",
                disabled=self.answered,
            )
            btn.callback = self._make_callback(opt)
            buttons.append(btn)

        if buttons:
            children.append(discord.ui.ActionRow(*buttons))
        self.add_item(panel(self.guild_id, *children))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message("-# not your trivia question", ephemeral=True)
            return False
        return True

    def _make_callback(self, chosen: str):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.author.id:
                return await interaction.response.send_message("-# not your trivia question", ephemeral=True)
            if self.answered:
                return
            self.answered = True
            self.chosen_answer = chosen
            if chosen == self.correct_answer:
                self.result_text = f"-# correct — **{self.correct_answer}**"
            else:
                self.result_text = f"-# wrong — the correct answer was **{self.correct_answer}**"
            self.rebuild()
            await refresh(interaction, self)
            self.stop()

        return callback

    async def on_timeout(self):
        if self.answered:
            return
        self.answered = True
        self.result_text = f"-# timed out — answer was **{self.correct_answer}**"
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()


# ── Would You Rather View ──────────────────────────────────────────
class WYRView(OwnedLayoutView):
    def __init__(self, opt1: str, opt2: str, *, guild_id: int | None = None):
        self.opt1 = opt1
        self.opt2 = opt2
        self.guild_id = guild_id
        self.votes1: set[int] = set()
        self.votes2: set[int] = set()
        self.timed_out = False
        super().__init__(author_id=None, allowed_user_ids=None, timeout=120)
        self.rebuild()

    def _render_content(self) -> str:
        t1 = len(self.votes1)
        t2 = len(self.votes2)
        total = t1 + t2
        p1 = round((t1 / total) * 100) if total > 0 else 50
        p2 = 100 - p1 if total > 0 else 50
        return (
            f"**would you rather...**\n\n"
            f"**a.** **{self.opt1}** — `{p1}%` ({t1} votes)\n"
            f"**b.** **{self.opt2}** — `{p2}%` ({t2} votes)"
        )

    def rebuild(self) -> None:
        self.clear_items()
        btn_a = action_button("option a", lambda i: self.btn_a(i, btn_a), disabled=self.timed_out)
        btn_b = action_button("option b", lambda i: self.btn_b(i, btn_b), disabled=self.timed_out)
        self.add_item(
            panel(
                self.guild_id,
                discord.ui.TextDisplay(self._render_content()),
                discord.ui.ActionRow(btn_a, btn_b),
            )
        )

    async def on_timeout(self):
        self.timed_out = True
        self.rebuild()
        self.disable_all()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
        self.stop()

    async def btn_a(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.timed_out:
            return
        uid = interaction.user.id
        self.votes2.discard(uid)
        self.votes1.add(uid)
        self.rebuild()
        await refresh(interaction, self)

    async def btn_b(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        if self.timed_out:
            return
        uid = interaction.user.id
        self.votes1.discard(uid)
        self.votes2.add(uid)
        self.rebuild()
        await refresh(interaction, self)


# ── The Social Cog ─────────────────────────────────────────────────
class Social(commands.Cog, name="Social"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db: aiosqlite.Connection | None = None
        self._active_proposals: dict[int, float] = {}  # user_id -> monotonic expiration timestamp
        self._kinship_cache: dict[tuple[int, int, str], tuple[str, float]] = {}
        self._proposal_meta_lock = asyncio.Lock()  # protects _active_proposals — fixes _is_locked non-atomic
        self._db_lock = asyncio.Lock()  # serializes DB writes (BEGIN IMMEDIATE fallback)
        self._user_locks: dict[int, asyncio.Lock] = {}  # per-user locks via setdefault + async with
        self._http_session: aiohttp.ClientSession | None = None  # reused avatar session
        self._name_cache: dict[int, str] = {}
        self._avatar_cache: dict[int, tuple[bytes, float]] = {}
        self._cached_family_graph: FamilyGraph | None = None

    _MAX_NAME_CACHE = 2000
    _MAX_AVATAR_CACHE = 256
    _AVATAR_CACHE_TTL = 1800.0
    _MAX_KINSHIP_CACHE = 2048
    _MAX_USER_LOCKS = 512

    def _cache_name(self, user_id: int, display_name: str) -> None:
        self._name_cache.pop(user_id, None)
        self._name_cache[user_id] = display_name
        while len(self._name_cache) > self._MAX_NAME_CACHE:
            self._name_cache.pop(next(iter(self._name_cache)), None)

    def _get_cached_avatar(self, user_id: int) -> bytes | None:
        entry = self._avatar_cache.get(user_id)
        if not entry:
            return None
        data, exp = entry
        if exp <= time.monotonic():
            self._avatar_cache.pop(user_id, None)
            return None
        return data

    def _set_cached_avatar(self, user_id: int, data: bytes) -> None:
        self._avatar_cache.pop(user_id, None)
        self._avatar_cache[user_id] = (data, time.monotonic() + self._AVATAR_CACHE_TTL)
        if len(self._avatar_cache) > self._MAX_AVATAR_CACHE:
            now = time.monotonic()
            expired = [uid for uid, (_, exp) in self._avatar_cache.items() if exp <= now]
            for uid in expired:
                self._avatar_cache.pop(uid, None)
            while len(self._avatar_cache) > self._MAX_AVATAR_CACHE:
                self._avatar_cache.pop(next(iter(self._avatar_cache)), None)

    async def _init_db(self):
        if not self.db:
            return
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS social_names (
                user_id INTEGER PRIMARY KEY,
                display_name TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_social_names_updated ON social_names(updated_at)")
        await self.db.commit()

    async def cog_load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        self.db = await aiosqlite.connect(DB_PATH)
        await self.db.execute("PRAGMA journal_mode=WAL")
        await self.db.execute("PRAGMA synchronous=NORMAL")
        await self.db.execute("PRAGMA busy_timeout=5000")
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_marriages_u1 ON marriages(user1_id)")
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_marriages_u2 ON marriages(user2_id)")
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_marriages_guild ON marriages(guild_id)")
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS proposal_stats (
                user_id INTEGER PRIMARY KEY,
                sent_count INTEGER NOT NULL DEFAULT 0,
                received_count INTEGER NOT NULL DEFAULT 0,
                accepted_count INTEGER NOT NULL DEFAULT 0,
                declined_count INTEGER NOT NULL DEFAULT 0
            )
        """)
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_adoptions_parent ON adoptions(parent_id)")
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_adoptions_child ON adoptions(child_id)")
        await self.db.execute("CREATE INDEX IF NOT EXISTS idx_adoptions_guild ON adoptions(guild_id)")
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS family_milestones (
                user_id INTEGER NOT NULL,
                milestone_type TEXT NOT NULL,
                achieved_at TEXT NOT NULL,
                PRIMARY KEY (user_id, milestone_type)
            )
        """)
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS family_names (
                user_id INTEGER PRIMARY KEY,
                family_name TEXT NOT NULL,
                set_at TEXT NOT NULL
            )
        """)
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS social_optout (
                user_id INTEGER PRIMARY KEY,
                opted_out_at TEXT NOT NULL
            )
        """)
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS marriage_history (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                divorced_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL
            )
        """)
        await self.db.commit()
        await self._init_db()

    async def cog_unload(self):
        # Close reused http session
        if self._http_session and not self._http_session.closed:
            try:
                await self._http_session.close()
            except Exception:
                pass
            self._http_session = None
        if self.db:
            await self.db.close()
            self.db = None

    def _get_user_lock(self, user_id: int) -> asyncio.Lock:
        # Use setdefault pattern as required (atomic dict of Locks)
        if len(self._user_locks) > self._MAX_USER_LOCKS and user_id not in self._user_locks:
            for uid, lock in list(self._user_locks.items()):
                if not lock.locked():
                    self._user_locks.pop(uid, None)
                    if len(self._user_locks) <= self._MAX_USER_LOCKS // 2:
                        break
        return self._user_locks.setdefault(user_id, asyncio.Lock())

    async def _ensure_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            timeout = aiohttp.ClientTimeout(total=6)
            self._http_session = aiohttp.ClientSession(timeout=timeout)
        return self._http_session

    # ── State Lock & Cache Helpers ─────────────────────────────────
    def _is_locked(self, user_id: int) -> bool:
        # Read-only check — does NOT mutate _active_proposals (pruning is done
        # atomically inside _try_acquire_locks under _proposal_meta_lock).
        exp = self._active_proposals.get(user_id)
        if exp is None:
            return False
        if exp <= time.monotonic():
            return False
        return True

    def _acquire_locks(self, *user_ids: int, ttl: float = 65.0):
        # Legacy sync version — still called from Views (already under proposal lock)
        # For atomic acquisition, use _try_acquire_locks instead
        now = time.monotonic()
        exp = now + ttl
        for uid in user_ids:
            self._active_proposals[uid] = exp

    async def _try_acquire_locks(self, *user_ids: int, ttl: float = 65.0) -> bool:
        """Atomically check-and-acquire proposal locks. Returns True if acquired, False if any busy."""
        async with self._proposal_meta_lock:
            self._cleanup_stale_proposals()
            now = time.monotonic()
            for uid in user_ids:
                if uid in self._active_proposals:
                    return False
            exp = now + ttl
            for uid in user_ids:
                self._active_proposals[uid] = exp
            return True

    def _release_locks(self, *user_ids: int):
        for uid in user_ids:
            self._active_proposals.pop(uid, None)

    def _cleanup_stale_proposals(self):
        now = time.monotonic()
        self._active_proposals = {uid: exp for uid, exp in self._active_proposals.items() if exp > now}
        if len(self._user_locks) > self._MAX_USER_LOCKS:
            for uid, lock in list(self._user_locks.items()):
                if not lock.locked():
                    self._user_locks.pop(uid, None)
                    if len(self._user_locks) <= self._MAX_USER_LOCKS // 2:
                        break
        if len(self._kinship_cache) > self._MAX_KINSHIP_CACHE:
            expired = [k for k, (_, exp) in self._kinship_cache.items() if exp <= now]
            for k in expired:
                self._kinship_cache.pop(k, None)
            while len(self._kinship_cache) > self._MAX_KINSHIP_CACHE:
                self._kinship_cache.pop(next(iter(self._kinship_cache)), None)
        if len(self._avatar_cache) > self._MAX_AVATAR_CACHE:
            expired_av = [uid for uid, (_, exp) in self._avatar_cache.items() if exp <= now]
            for uid in expired_av:
                self._avatar_cache.pop(uid, None)
            while len(self._avatar_cache) > self._MAX_AVATAR_CACHE:
                self._avatar_cache.pop(next(iter(self._avatar_cache)), None)
        while len(self._name_cache) > self._MAX_NAME_CACHE:
            self._name_cache.pop(next(iter(self._name_cache)), None)

    def _invalidate_kinship_cache(self):
        self._kinship_cache.clear()
        self._cached_family_graph = None

    def _invalidate_kinship_cache_for(self, *user_ids: int):
        self._cached_family_graph = None
        if not user_ids:
            self._kinship_cache.clear()
            return
        uid_set = set(user_ids)
        to_delete = [k for k in self._kinship_cache.keys() if k[0] in uid_set or k[1] in uid_set]
        for k in to_delete:
            self._kinship_cache.pop(k, None)

    async def _acquire_db_user_locks(self, *user_ids: int):
        """Acquire per-user asyncio locks via setdefault + async with pattern (caller uses 'async with')."""
        # Sort to prevent deadlock when acquiring multiple
        locks = [self._get_user_lock(uid) for uid in sorted(set(user_ids))]
        # Returns list of locks to be used with AsyncExitStack; for simplicity we just acquire sequentially via caller
        return locks

    # ── Privacy Opt-Out ─────────────────────────────────────────────
    async def is_opted_out(self, user_id: int) -> bool:
        if not self.db:
            return False
        async with self.db.execute("SELECT 1 FROM social_optout WHERE user_id = ?", (user_id,)) as cur:
            return (await cur.fetchone()) is not None

    async def set_optout(self, user_id: int, optout: bool):
        if not self.db:
            return
        async with self._db_lock:
            if optout:
                now_iso = datetime.now(timezone.utc).isoformat()
                await self.db.execute("INSERT OR REPLACE INTO social_optout (user_id, opted_out_at) VALUES (?, ?)", (user_id, now_iso))
            else:
                await self.db.execute("DELETE FROM social_optout WHERE user_id = ?", (user_id,))
            await self.db.commit()

    # ── Avatar & Formatting Helpers ────────────────────────────────
    async def _fetch_avatar(self, user: discord.abc.User | discord.Member | None) -> bytes | None:
        if user is None or not hasattr(user, "display_avatar"):
            return None
        try:
            url = str(user.display_avatar.with_format("png").with_size(64).url)
            if not url.startswith(("http://", "https://")):
                return None
            session = await self._ensure_http_session()
            return await safe_fetch_bytes(url, session=session, max_bytes=8 * 1024 * 1024, timeout=6)
        except asyncio.TimeoutError:
            log.warning(f"avatar fetch timeout for {getattr(user, 'id', None)}")
        except Exception as e:
            log.warning(f"failed to fetch avatar for {getattr(user, 'id', None)}: {e}")
        return None

    def cache_user_display(self, user_id: int, display_name: str):
        self._cache_name(user_id, display_name)
        if self.db:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._persist_user_name(user_id, display_name, time.time()))
            except RuntimeError:
                pass

    async def _persist_user_name(self, user_id: int, display_name: str, updated_at: float):
        if not self.db:
            return
        try:
            async with self._db_lock:
                await self.db.execute(
                    "INSERT OR REPLACE INTO social_names (user_id, display_name, updated_at) VALUES (?, ?, ?)",
                    (user_id, display_name, updated_at),
                )
                await self.db.commit()
        except Exception:
            pass

    async def get_cached_names(self, user_ids: Iterable[int]) -> dict[int, str]:
        results: dict[int, str] = {}
        missing: list[int] = []
        for uid in user_ids:
            cached = self._name_cache.get(uid)
            if isinstance(cached, str):
                results[uid] = cached
            else:
                u = self.bot.get_user(uid) if hasattr(self.bot, "get_user") else None
                dname = getattr(u, "display_name", None) if u else None
                if isinstance(dname, str):
                    results[uid] = dname
                    self._cache_name(uid, dname)
                else:
                    missing.append(uid)

        if missing and self.db and hasattr(self.db, "execute"):
            for i in range(0, len(missing), 900):
                chunk = missing[i : i + 900]
                placeholders = ",".join("?" * len(chunk))
                try:
                    async with self.db.execute(
                        f"SELECT user_id, display_name FROM social_names WHERE user_id IN ({placeholders})",  # noqa: S608
                        tuple(chunk),
                    ) as cur:
                        for uid, dname in await cur.fetchall():
                            if isinstance(dname, str):
                                results[uid] = dname
                                self._cache_name(uid, dname)
                except Exception:
                    pass
        return results

    async def _get_user_display(self, user_id: int, guild: discord.Guild | None = None, allow_fetch: bool = True) -> tuple[str, str]:
        if guild and hasattr(guild, "get_member"):
            member = guild.get_member(user_id)
            dname = getattr(member, "display_name", None) if member else None
            uname = getattr(member, "name", None) if member else None
            if isinstance(dname, str):
                self._cache_name(user_id, dname)
                return dname, f"@{uname if isinstance(uname, str) else user_id}"
        u = self.bot.get_user(user_id) if hasattr(self.bot, "get_user") else None
        dname = getattr(u, "display_name", None) if u else None
        uname = getattr(u, "name", None) if u else None
        if isinstance(dname, str):
            self._cache_name(user_id, dname)
            return dname, f"@{uname if isinstance(uname, str) else user_id}"
        cached = self._name_cache.get(user_id)
        if isinstance(cached, str):
            return cached, f"@{user_id}"
        if self.db and hasattr(self.db, "execute"):
            try:
                async with self.db.execute("SELECT display_name FROM social_names WHERE user_id = ?", (user_id,)) as cur:
                    row = await cur.fetchone()
                    if row and isinstance(row[0], str):
                        self._cache_name(user_id, row[0])
                        return row[0], f"@{user_id}"
            except Exception:
                pass
        if allow_fetch and hasattr(self.bot, "fetch_user"):
            try:
                u = await self.bot.fetch_user(user_id)
                dname = getattr(u, "display_name", None) if u else None
                uname = getattr(u, "name", None) if u else None
                if isinstance(dname, str):
                    self.cache_user_display(user_id, dname)
                    return dname, f"@{uname if isinstance(uname, str) else user_id}"
            except Exception:
                pass
        return f"User {user_id}", f"@{user_id}"

    async def load_family_graph(self, seed_ids: Iterable[int] = ()) -> FamilyGraph:
        if self._cached_family_graph is not None:
            return self._cached_family_graph

        if self.db and hasattr(self.db, "execute"):
            marriages = []
            try:
                async with self.db.execute("SELECT user1_id, user2_id, married_at FROM marriages") as cur:
                    marriages = await cur.fetchall()
            except Exception:
                pass
            adoptions = []
            try:
                async with self.db.execute("SELECT parent_id, child_id, adopted_at FROM adoptions") as cur:
                    adoptions = await cur.fetchall()
            except Exception:
                pass
            graph = FamilyGraph(marriages, adoptions)
            self._cached_family_graph = graph
            return graph

        # Fallback when DB is None / mocked (unit tests)
        marriages = []
        adoptions = []
        visited = set()
        q = deque(list(seed_ids))
        for s in seed_ids:
            visited.add(s)

        while q:
            batch = list(q)
            q.clear()
            results = await asyncio.gather(*[
                asyncio.gather(self.get_parents(u), self.get_children(u), self.get_marriage(u))
                for u in batch
            ])
            for u, (parents, children, m) in zip(batch, results):
                for p in parents:
                    adoptions.append((p, u, "2026-01-01"))
                    if p not in visited:
                        visited.add(p)
                        q.append(p)
                for c in children:
                    adoptions.append((u, c, "2026-01-01"))
                    if c not in visited:
                        visited.add(c)
                        q.append(c)
                if m:
                    sp = m[0]
                    m_date = m[1] if len(m) > 1 else "2026-01-01"
                    marriages.append((u, sp, m_date))
                    if sp not in visited:
                        visited.add(sp)
                        q.append(sp)

        graph = FamilyGraph(marriages, adoptions)
        self._cached_family_graph = graph
        return graph


    # ── Marriage DB Methods ─────────────────────────────────────────
    async def get_marriage(self, user_id: int) -> tuple[int, str, int] | None:
        """Returns (partner_id, married_at_iso, guild_id) or None.

        Ordered by married_at so duplicate/legacy rows resolve deterministically
        instead of by arbitrary fetchone() ordering (which could hide a spouse
        from the tree)."""
        if not self.db:
            return None
        async with self.db.execute(
            "SELECT user2_id, married_at, guild_id FROM marriages WHERE user1_id = ? ORDER BY married_at ASC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            if row:
                return row[0], row[1], row[2]

        async with self.db.execute(
            "SELECT user1_id, married_at, guild_id FROM marriages WHERE user2_id = ? ORDER BY married_at ASC LIMIT 1",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            if row:
                return row[0], row[1], row[2]
        return None

    async def _create_marriage_unlocked(self, u1: int, u2: int, guild_id: int) -> bool:
        """Create marriage assuming caller already holds per-user locks and self._db_lock."""
        if not self.db or u1 == u2:
            return False
        a, b = _ordered_pair(u1, u2)
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await self.db.execute("BEGIN IMMEDIATE")
            # Enforce monogamy at the DB level: if either party is
            # already married to ANYONE, reject.
            async with self.db.execute(
                "SELECT 1 FROM marriages WHERE user1_id=? OR user2_id=? OR user1_id=? OR user2_id=? LIMIT 1",
                (a, a, b, b),
            ) as cur:
                if await cur.fetchone() is not None:
                    await self.db.execute("ROLLBACK")
                    return False
            m_rows = []
            try:
                async with self.db.execute("SELECT user1_id, user2_id, married_at FROM marriages") as cur:
                    m_rows = await cur.fetchall()
            except Exception:
                pass
            a_rows = []
            try:
                async with self.db.execute("SELECT parent_id, child_id, adopted_at FROM adoptions") as cur:
                    a_rows = await cur.fetchall()
            except Exception:
                pass
            graph = FamilyGraph(m_rows, a_rows)
            if graph.resolve_relationship(a, b, mode="combined") != "Unrelated":
                await self.db.execute("ROLLBACK")
                return False
            cursor = await self.db.execute(
                "INSERT OR IGNORE INTO marriages (user1_id, user2_id, married_at, guild_id) VALUES (?, ?, ?, ?)",
                (a, b, now_iso, guild_id),
            )
            if cursor.rowcount == 0:
                await self.db.execute("ROLLBACK")
                return False
            await self.db.commit()
            self._invalidate_kinship_cache_for(a, b)
            return True
        except Exception as e:
            try:
                await self.db.execute("ROLLBACK")
            except Exception:
                pass
            log.warning(f"create_marriage failed for {a},{b}: {e}")
            return False

    async def create_marriage(self, u1: int, u2: int, guild_id: int) -> bool:
        if not self.db or u1 == u2:
            return False
        a, b = _ordered_pair(u1, u2)
        locks = [self._get_user_lock(uid) for uid in (a, b)]
        async with locks[0]:
            async with locks[1] if locks[1] is not locks[0] else contextlib.nullcontext():
                async with self._db_lock:
                    return await self._create_marriage_unlocked(u1, u2, guild_id)

    async def _delete_marriage_unlocked(self, user_id: int):
        if not self.db:
            return
        try:
            await self.db.execute("BEGIN IMMEDIATE")
            m = await self.get_marriage(user_id)
            if m:
                partner_id = m[0]
                a, b = _ordered_pair(user_id, partner_id)
                await self.db.execute("DELETE FROM marriages WHERE user1_id=? AND user2_id=?", (a, b))
                self._invalidate_kinship_cache_for(user_id, partner_id)
            else:
                await self.db.execute("DELETE FROM marriages WHERE user1_id=? OR user2_id=?", (user_id, user_id))
                self._invalidate_kinship_cache_for(user_id)
            await self.db.commit()
        except Exception as e:
            try:
                await self.db.execute("ROLLBACK")
            except Exception:
                pass
            log.warning(f"delete_marriage failed for {user_id}: {e}")

    async def delete_marriage(self, user_id: int):
        if not self.db:
            return
        async with self._db_lock:
            await self._delete_marriage_unlocked(user_id)

    async def _archive_marriage_unlocked(self, user_id: int):
        if not self.db:
            return
        try:
            await self.db.execute("BEGIN IMMEDIATE")
            m = await self.get_marriage(user_id)
            if m:
                partner_id, married_at_iso, guild_id = m
                now_iso = datetime.now(timezone.utc).isoformat()
                a, b = _ordered_pair(user_id, partner_id)
                await self.db.execute(
                    "INSERT INTO marriage_history (user1_id, user2_id, married_at, divorced_at, guild_id) VALUES (?, ?, ?, ?, ?)",
                    (a, b, married_at_iso, now_iso, guild_id),
                )
                await self.db.execute("DELETE FROM marriages WHERE user1_id=? AND user2_id=?", (a, b))
                self._invalidate_kinship_cache_for(user_id, partner_id)
            else:
                await self.db.execute("DELETE FROM marriages WHERE user1_id=? OR user2_id=?", (user_id, user_id))
                self._invalidate_kinship_cache_for(user_id)
            await self.db.commit()
        except Exception as e:
            try:
                await self.db.execute("ROLLBACK")
            except Exception:
                pass
            log.warning(f"archive_marriage failed for {user_id}: {e}")

    async def archive_marriage(self, user_id: int):
        """Soft-delete: move active marriage to history, then remove from active table (ordered + transactional)."""
        if not self.db:
            return
        async with self._db_lock:
            await self._archive_marriage_unlocked(user_id)

    # ── Adoption & Lineage DB Methods ──────────────────────────────
    async def _create_adoption_unlocked(self, parent_id: int, child_id: int, guild_id: int) -> bool:
        """Create adoption assuming caller already holds per-user locks and self._db_lock."""
        if not self.db or parent_id == child_id:
            return False
        now_iso = datetime.now(timezone.utc).isoformat()
        try:
            await self.db.execute("BEGIN IMMEDIATE")
            async with self.db.execute("SELECT parent_id FROM adoptions WHERE child_id=?", (child_id,)) as cur:
                existing_parents = [r[0] for r in await cur.fetchall()]

            if len(existing_parents) >= 2 or parent_id in existing_parents:
                await self.db.execute("ROLLBACK")
                return False

            m_rows = []
            try:
                async with self.db.execute("SELECT user1_id, user2_id, married_at FROM marriages") as cur:
                    m_rows = await cur.fetchall()
            except Exception:
                pass
            a_rows = []
            try:
                async with self.db.execute("SELECT parent_id, child_id, adopted_at FROM adoptions") as cur:
                    a_rows = await cur.fetchall()
            except Exception:
                pass
            graph = FamilyGraph(m_rows, a_rows)

            if graph.is_ancestor_or_descendant(parent_id, child_id):
                await self.db.execute("ROLLBACK")
                return False

            if len(existing_parents) == 1:
                p1 = existing_parents[0]
                if graph.spouse_of.get(p1) != parent_id:
                    await self.db.execute("ROLLBACK")
                    return False
                cursor = await self.db.execute(
                    "INSERT OR IGNORE INTO adoptions (parent_id, child_id, adopted_at, guild_id) VALUES (?, ?, ?, ?)",
                    (parent_id, child_id, now_iso, guild_id),
                )
                if cursor.rowcount == 0:
                    await self.db.execute("ROLLBACK")
                    return False
                await self.db.commit()
                self._invalidate_kinship_cache_for(parent_id, child_id)
                return True

            p_rel = graph.resolve_relationship(parent_id, child_id, mode="combined")
            if p_rel != "Unrelated":
                await self.db.execute("ROLLBACK")
                return False

            spouse_id = graph.spouse_of.get(parent_id)
            if spouse_id and spouse_id != child_id:
                if graph.is_ancestor_or_descendant(spouse_id, child_id):
                    await self.db.execute("ROLLBACK")
                    return False
                sp_rel = graph.resolve_relationship(spouse_id, child_id, mode="combined")
                if sp_rel != "Unrelated":
                    await self.db.execute("ROLLBACK")
                    return False
                await self.db.execute(
                    "INSERT OR IGNORE INTO adoptions (parent_id, child_id, adopted_at, guild_id) VALUES (?, ?, ?, ?)",
                    (parent_id, child_id, now_iso, guild_id),
                )
                await self.db.execute(
                    "INSERT OR IGNORE INTO adoptions (parent_id, child_id, adopted_at, guild_id) VALUES (?, ?, ?, ?)",
                    (spouse_id, child_id, now_iso, guild_id),
                )
                await self.db.commit()
                self._invalidate_kinship_cache_for(parent_id, child_id, spouse_id)
                return True
            else:
                cursor = await self.db.execute(
                    "INSERT OR IGNORE INTO adoptions (parent_id, child_id, adopted_at, guild_id) VALUES (?, ?, ?, ?)",
                    (parent_id, child_id, now_iso, guild_id),
                )
                if cursor.rowcount == 0:
                    await self.db.execute("ROLLBACK")
                    return False
                await self.db.commit()
                self._invalidate_kinship_cache_for(parent_id, child_id)
                return True
        except Exception as e:
            try:
                await self.db.execute("ROLLBACK")
            except Exception:
                pass
            log.warning(f"create_adoption failed {parent_id}->{child_id}: {e}")
            return False

    async def create_adoption(self, parent_id: int, child_id: int, guild_id: int) -> bool:
        if not self.db or parent_id == child_id:
            return False
        plock = self._get_user_lock(parent_id)
        clock = self._get_user_lock(child_id)
        first, second = (plock, clock) if parent_id < child_id else (clock, plock)
        async with first:
            async with second if second is not first else contextlib.nullcontext():
                async with self._db_lock:
                    return await self._create_adoption_unlocked(parent_id, child_id, guild_id)

    async def _delete_adoption_unlocked(self, parent_id: int, child_id: int) -> bool:
        if not self.db:
            return False
        try:
            await self.db.execute("BEGIN IMMEDIATE")
            cursor = await self.db.execute("DELETE FROM adoptions WHERE parent_id=? AND child_id=?", (parent_id, child_id))
            await self.db.commit()
            self._invalidate_kinship_cache_for(parent_id, child_id)
            return cursor.rowcount > 0
        except Exception as e:
            try:
                await self.db.execute("ROLLBACK")
            except Exception:
                pass
            log.warning(f"delete_adoption failed {parent_id}->{child_id}: {e}")
            return False

    async def delete_adoption(self, parent_id: int, child_id: int) -> bool:
        if not self.db:
            return False
        async with self._db_lock:
            return await self._delete_adoption_unlocked(parent_id, child_id)

    async def emancipate_child(self, author_id: int, parent_ids: list[int]) -> None:
        if not self.db or not parent_ids:
            return
        async with self._db_lock:
            try:
                await self.db.execute("BEGIN IMMEDIATE")
                for p in parent_ids:
                    await self.db.execute(
                        "DELETE FROM adoptions WHERE parent_id=? AND child_id=?",
                        (p, author_id),
                    )
                await self.db.commit()
                self._invalidate_kinship_cache_for(author_id, *parent_ids)
            except Exception as e:
                try:
                    await self.db.execute("ROLLBACK")
                except Exception:
                    pass
                log.warning(f"emancipate_child failed for {author_id}: {e}")

    async def delete_orphans(self, user_id: int, orphan_ids: list[int]) -> None:
        if not self.db or not orphan_ids:
            return
        async with self._db_lock:
            try:
                await self.db.execute("BEGIN IMMEDIATE")
                for oid in orphan_ids:
                    await self.db.execute(
                        "DELETE FROM adoptions WHERE (parent_id=? AND child_id=?) OR (parent_id=? AND child_id=?)",
                        (oid, user_id, user_id, oid),
                    )
                await self.db.commit()
                self._invalidate_kinship_cache_for(user_id, *orphan_ids)
            except Exception as e:
                try:
                    await self.db.execute("ROLLBACK")
                except Exception:
                    pass
                log.warning(f"delete_orphans failed for {user_id}: {e}")

    async def get_parents(self, child_id: int) -> list[int]:
        if not self.db:
            return []
        async with self.db.execute(
            "SELECT parent_id FROM adoptions WHERE child_id = ? ORDER BY adopted_at ASC",
            (child_id,),
        ) as cur:
            return [r[0] for r in await cur.fetchall()]

    async def get_children(self, parent_id: int) -> list[int]:
        if not self.db:
            return []
        async with self.db.execute(
            "SELECT child_id FROM adoptions WHERE parent_id = ? ORDER BY adopted_at ASC",
            (parent_id,),
        ) as cur:
            return [r[0] for r in await cur.fetchall()]

    async def get_siblings(self, user_id: int) -> list[int]:
        parents = await self.get_parents(user_id)
        if not parents:
            return []
        siblings = set()
        for p in parents:
            for c in await self.get_children(p):
                if c != user_id:
                    siblings.add(c)
        return sorted(siblings)

    async def get_all_siblings(self, user_id: int) -> set[int]:
        """Blood siblings + step-siblings. Single source of truth for kinship."""
        blood = set(await self.get_siblings(user_id))
        parents = await self.get_parents(user_id)
        step = set()
        for p in parents:
            pm = await self.get_marriage(p)
            if pm:
                sp_id = pm[0]
                for sp_c in await self.get_children(sp_id):
                    if sp_c != user_id:
                        step.add(sp_c)
        return blood | step

    async def is_ancestor(self, potential_ancestor: int, target: int, visited: set[int] | None = None, max_depth: int = 50) -> bool:
        graph = await self.load_family_graph(seed_ids=(potential_ancestor, target))
        return graph.is_ancestor(potential_ancestor, target, max_depth=max_depth)

    async def is_descendant(self, potential_descendant: int, target: int, visited: set[int] | None = None, max_depth: int = 50) -> bool:
        graph = await self.load_family_graph(seed_ids=(potential_descendant, target))
        return graph.is_descendant(potential_descendant, target, max_depth=max_depth)

    async def is_ancestor_or_descendant(self, u1: int, u2: int) -> bool:
        graph = await self.load_family_graph(seed_ids=(u1, u2))
        return graph.is_ancestor_or_descendant(u1, u2)

    # ── Kinship Resolver ────────────────────────────────────────────
    async def resolve_relationship(self, u1: int, u2: int, mode: str = "combined") -> str:
        if u1 == u2:
            return "Self"

        cache_key = (u1, u2, mode)
        cached = self._kinship_cache.get(cache_key)
        now = time.monotonic()
        if cached and cached[1] > now:
            return cached[0]

        graph = await self.load_family_graph(seed_ids=(u1, u2))
        res = graph.resolve_relationship(u1, u2, mode=mode)
        self._kinship_cache.pop(cache_key, None)
        self._kinship_cache[cache_key] = (res, now + 120)
        if len(self._kinship_cache) > self._MAX_KINSHIP_CACHE:
            expired = [k for k, (_, exp) in self._kinship_cache.items() if exp <= now]
            for k in expired:
                self._kinship_cache.pop(k, None)
            while len(self._kinship_cache) > self._MAX_KINSHIP_CACHE:
                self._kinship_cache.pop(next(iter(self._kinship_cache)), None)
        return res

    async def get_family_network(self, user_id: int, max_depth: int | None = None) -> set[int]:
        graph = await self.load_family_graph(seed_ids=(user_id,))
        return graph.get_component(user_id)

    async def get_family_size(self, user_id: int) -> int:
        return len(await self.get_family_network(user_id))

    async def get_family_name(self, user_id: int) -> str | None:
        if not self.db:
            return None
        async with self.db.execute("SELECT family_name FROM family_names WHERE user_id = ?", (user_id,)) as cur:
            r = await cur.fetchone()
            return r[0] if r else None

    async def set_family_name(self, user_id: int, name: str):
        if not self.db:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        async with self._db_lock:
            await self.db.execute(
                "INSERT OR REPLACE INTO family_names (user_id, family_name, set_at) VALUES (?, ?, ?)",
                (user_id, name, now_iso),
            )
            await self.db.commit()
        # No kinship cache change needed, but selective clear if ever relevant

    # ── Proposal Statistics DB Methods ─────────────────────────────
    async def get_proposal_stats(self, user_id: int) -> tuple[int, int, int, int]:
        if not self.db:
            return 0, 0, 0, 0
        async with self.db.execute(
            "SELECT sent_count, received_count, accepted_count, declined_count FROM proposal_stats WHERE user_id = ?",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            if row:
                return row[0], row[1], row[2], row[3]
        return 0, 0, 0, 0

    async def record_proposal(self, sender_id: int, target_id: int):
        if not self.db:
            return
        async with self._db_lock:
            await self.db.execute("""
                INSERT INTO proposal_stats (user_id, sent_count, received_count, accepted_count, declined_count)
                VALUES (?, 1, 0, 0, 0)
                ON CONFLICT(user_id) DO UPDATE SET sent_count = sent_count + 1
            """, (sender_id,))
            await self.db.execute("""
                INSERT INTO proposal_stats (user_id, sent_count, received_count, accepted_count, declined_count)
                VALUES (?, 0, 1, 0, 0)
                ON CONFLICT(user_id) DO UPDATE SET received_count = received_count + 1
            """, (target_id,))
            await self.db.commit()

    async def _record_proposal_result_unlocked(self, sender_id: int, target_id: int, accepted: bool):
        if not self.db:
            return
        acc = 1 if accepted else 0
        dec = 1 if not accepted else 0
        for uid in (sender_id, target_id):
            await self.db.execute(
                """
                INSERT INTO proposal_stats (user_id, sent_count, received_count, accepted_count, declined_count)
                VALUES (?, 0, 0, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    accepted_count = accepted_count + excluded.accepted_count,
                    declined_count = declined_count + excluded.declined_count
                """,
                (uid, acc, dec),
            )
        await self.db.commit()

    async def record_proposal_result(self, sender_id: int, target_id: int, accepted: bool):
        if not self.db:
            return
        async with self._db_lock:
            await self._record_proposal_result_unlocked(sender_id, target_id, accepted)

    async def set_proposal_stats(self, user_id: int, sent: int, received: int):
        if not self.db:
            return
        async with self._db_lock:
            await self.db.execute("""
                INSERT INTO proposal_stats (user_id, sent_count, received_count, accepted_count, declined_count)
                VALUES (?, ?, ?, 0, 0)
                ON CONFLICT(user_id) DO UPDATE SET sent_count = ?, received_count = ?
            """, (user_id, sent, received, sent, received))
            await self.db.commit()

    # ── Tree Lineage Builder Helper ────────────────────────────────
    async def _build_tree_pages(self, user_id: int, guild: discord.Guild | None) -> list[str]:
        lines = []
        user_name, _ = await self._get_user_display(user_id, guild)
        m = await self.get_marriage(user_id)
        spouse_id = m[0] if m else None
        if spouse_id:
            sp_name, _ = await self._get_user_display(spouse_id, guild)
            spouse_name = f" ✦ {sp_name}"
        else:
            spouse_name = ""

        # 1. Parents, In-law Parents & Grandparents
        user_parents = await self.get_parents(user_id)
        all_ancestor_entries = []  # (id, label) tuples
        for p in user_parents:
            all_ancestor_entries.append((p, "Parent"))

        # Spouse's parents as in-laws
        in_law_parent_ids_text = []
        if spouse_id:
            spouse_parents = await self.get_parents(spouse_id)
            for sp_pid in spouse_parents:
                if sp_pid not in user_parents and sp_pid != user_id:
                    all_ancestor_entries.append((sp_pid, "Parent-in-law"))
                    in_law_parent_ids_text.append(sp_pid)
                sp_pm = await self.get_marriage(sp_pid)
                if sp_pm and sp_pm[0] not in spouse_parents and sp_pm[0] not in user_parents and sp_pm[0] != user_id and sp_pm[0] != spouse_id:
                    all_ancestor_entries.append((sp_pm[0], "Parent-in-law"))
                    in_law_parent_ids_text.append(sp_pm[0])

        if all_ancestor_entries:
            lines.append("Ancestors ✦")
            all_parent_ids_text = [e[0] for e in all_ancestor_entries]
            for i, (p, p_label) in enumerate(all_ancestor_entries):
                is_last_p = (i == len(all_ancestor_entries) - 1)
                p_prefix = "└── " if is_last_p else "├── "
                p_name, _ = await self._get_user_display(p, guild)
                pm = await self.get_marriage(p)
                p_spouse = pm[0] if pm else None
                if p_spouse and p_spouse not in all_parent_ids_text:
                    psp_name, _ = await self._get_user_display(p_spouse, guild)
                    p_sp_str = f" ✦ {psp_name}"
                else:
                    p_sp_str = ""
                lines.append(f"{p_prefix}{p_name}{p_sp_str} ({p_label})")

                # Grandparents
                p_parents = await self.get_parents(p)
                for j, gp in enumerate(p_parents):
                    is_last_gp = (j == len(p_parents) - 1)
                    sub_prefix = "    " if is_last_p else "│   "
                    gp_branch = "└── " if is_last_gp else "├── "
                    gp_name, _ = await self._get_user_display(gp, guild)
                    lines.append(f"{sub_prefix}{gp_branch}{gp_name} (Grandparent)")
            lines.append("│")

        # 2. Main Focus & Spouse
        fam_name = await self.get_family_name(user_id)
        dynasty_str = f" [House of {fam_name}]" if fam_name else ""
        lines.append(f"● {user_name}{spouse_name}{dynasty_str}")

        # 3. Siblings, Step-Siblings & In-law Siblings
        siblings = await self.get_siblings(user_id)
        all_sibs = await self.get_all_siblings(user_id)
        step_siblings = sorted(all_sibs - set(siblings))

        # Spouse's siblings as in-laws
        in_law_siblings = []
        if spouse_id:
            spouse_all_sibs = await self.get_all_siblings(spouse_id)
            for in_sib in sorted(spouse_all_sibs):
                if in_sib != user_id and in_sib not in siblings and in_sib not in step_siblings and in_sib not in in_law_siblings:
                    in_law_siblings.append(in_sib)

        if siblings or step_siblings or in_law_siblings:
            lines.append("│")
            if siblings:
                lines.append("├── Siblings ✦")
                for s in siblings:
                    s_name, _ = await self._get_user_display(s, guild)
                    sm = await self.get_marriage(s)
                    s_sp = sm[0] if sm else None
                    s_sp_str = ""
                    if s_sp:
                        s_sp_name, _ = await self._get_user_display(s_sp, guild)
                        s_sp_str = f" ✦ {s_sp_name}"
                    lines.append(f"│   ├── {s_name}{s_sp_str}")
            if step_siblings:
                lines.append("├── Step-Siblings ✦")
                for ss in step_siblings:
                    ss_name, _ = await self._get_user_display(ss, guild)
                    ssm = await self.get_marriage(ss)
                    ss_sp = ssm[0] if ssm else None
                    ss_sp_str = ""
                    if ss_sp:
                        ss_sp_name, _ = await self._get_user_display(ss_sp, guild)
                        ss_sp_str = f" ✦ {ss_sp_name}"
                    lines.append(f"│   ├── {ss_name}{ss_sp_str}")
            if in_law_siblings:
                lines.append("├── In-laws ✦")
                for il in in_law_siblings:
                    il_name, _ = await self._get_user_display(il, guild)
                    ilm = await self.get_marriage(il)
                    il_sp = ilm[0] if ilm else None
                    il_sp_str = ""
                    if il_sp and il_sp != user_id:
                        il_sp_name, _ = await self._get_user_display(il_sp, guild)
                        il_sp_str = f" ✦ {il_sp_name}"
                    lines.append(f"│   ├── {il_name}{il_sp_str}")

        # 4. Children & Grandchildren
        user_children = await self.get_children(user_id)
        if spouse_id:
            for sc in await self.get_children(spouse_id):
                if sc not in user_children:
                    user_children.append(sc)

        if user_children:
            lines.append("│")
            lines.append("└── Children ✦")
            for i, c in enumerate(user_children):
                is_last_c = (i == len(user_children) - 1)
                c_branch = "└── " if is_last_c else "├── "
                c_name, _ = await self._get_user_display(c, guild)
                cm = await self.get_marriage(c)
                c_spouse = cm[0] if cm else None
                c_sp_str = ""
                if c_spouse:
                    c_sp_name, _ = await self._get_user_display(c_spouse, guild)
                    c_sp_str = f" ✦ {c_sp_name}"
                lines.append(f"    {c_branch}{c_name}{c_sp_str}")

                # Grandchildren
                c_children = await self.get_children(c)
                if c_spouse:
                    for gc in await self.get_children(c_spouse):
                        if gc not in c_children:
                            c_children.append(gc)
                for j, gc in enumerate(c_children):
                    is_last_gc = (j == len(c_children) - 1)
                    sub_indent = "    " if is_last_c else "│   "
                    gc_branch = "└── " if is_last_gc else "├── "
                    gc_name, _ = await self._get_user_display(gc, guild)
                    lines.append(f"    {sub_indent}{gc_branch}{gc_name}")

        full_text = "\n".join(lines)
        if len(full_text) <= 1800:
            return [full_text]

        # Paginate lines if long
        pages = []
        cur_page = []
        cur_len = 0
        for line in lines:
            if cur_len + len(line) + 1 > 1800:
                pages.append("\n".join(cur_page))
                cur_page = [line]
                cur_len = len(line)
            else:
                cur_page.append(line)
                cur_len += len(line) + 1
        if cur_page:
            pages.append("\n".join(cur_page))
        return pages

    # ── Marriage Commands ───────────────────────────────────────────
    @commands.command(name="marry", aliases=["propose"])
    @commands.cooldown(1, 15, commands.BucketType.user)
    @help_meta(
        usage="`.marry [@user]`",
        desc="proposes to another member, or views your marriage card if omitted",
        section="Fun",
        perm_tier="public",
        examples=[".marry", ".marry @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to propose to, or omit to view marriage card."},
        ],
        note="target user must click accept within 60 seconds",
    )
    async def marry(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if user is None:
            return await self.marriage(ctx)
        if user.id == ctx.author.id:
            return await ctx.send(random.choice(LOGIC_BLOCKS["SELF_MARRY"]))
        if user.bot:
            return await ctx.send(random.choice(LOGIC_BLOCKS["BOT_TARGET_MARRY"]))

        # TTL lock check
        if self._is_locked(ctx.author.id):
            return await ctx.send("-# you already have a pending proposal")
        if self._is_locked(user.id):
            return await ctx.send("-# that user already has a pending proposal")

        # Opt-out checks
        if await self.is_opted_out(ctx.author.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT_SELF"]))
        if await self.is_opted_out(user.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT"]).format(target=user.display_name))

        # Already married check for own spouse
        m1 = await self.get_marriage(ctx.author.id)
        if m1 and m1[0] == user.id:
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_YOUR_SPOUSE"]).format(target=user.display_name))

        # Kinship blocker (combined mode -- checks blood, step, and in-law relations)
        rel = await self.resolve_relationship(ctx.author.id, user.id, mode="combined")
        kinship_map = {
            # Blood relations
            "Parent": "MARRY_PARENT",
            "Child": "MARRY_CHILD",
            "Sibling": "MARRY_SIBLING",
            "Grandparent": "MARRY_GRANDPARENT",
            "Grandchild": "MARRY_GRANDCHILD",
            "Aunt/Uncle": "MARRY_AUNT_UNCLE",
            "Niece/Nephew": "MARRY_NIECE_NEPHEW",
            "Ancestor": "MARRY_ANCESTOR",
            "Descendant": "MARRY_DESCENDANT",
            "Cousin": "MARRY_COUSIN",
            # Step & in-law relations
            "Step-Parent": "MARRY_STEP_PARENT",
            "Step-Child": "MARRY_STEP_CHILD",
            "Step-Sibling": "MARRY_STEP_SIBLING",
            "Parent-in-law": "MARRY_PARENT_IN_LAW",
            "Child-in-law": "MARRY_CHILD_IN_LAW",
            "Sibling-in-law": "MARRY_SIBLING_IN_LAW",
        }
        if rel in kinship_map:
            return await ctx.send(random.choice(KINSHIP_JOKES[kinship_map[rel]]))
        if rel != "Unrelated":
            return await ctx.send("-# marriage denied: you are already part of the same family lineage (extended family)")

        # No kinship match -- fall back to married-status checks
        if m1:
            return await ctx.send(random.choice(LOGIC_BLOCKS["USER_ALREADY_MARRIED"]).format(spouse_id=m1[0]))

        m2 = await self.get_marriage(user.id)
        if m2:
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_MARRIED"]).format(target=user.display_name))

        # Atomic lock acquisition (fixes race between get_marriage then create_marriage)
        if not await self._try_acquire_locks(ctx.author.id, user.id):
            return await ctx.send("-# you or the target already has a pending proposal")

        view = MarryProposalView(ctx.author, user, self)
        try:
            await send_panel(ctx, view)
            await self.record_proposal(ctx.author.id, user.id)
        except Exception:
            self._release_locks(ctx.author.id, user.id)
            raise

    @commands.command(name="divorce")
    @commands.cooldown(1, 20, commands.BucketType.user)
    @help_meta(
        usage="`.divorce`",
        desc="Divorces your current married partner with safety confirmation.",
        section="Fun",
        perm_tier="public",
        examples=[".divorce"],
        params=[],
        note="Requires interactive confirmation before dissolving marriage.",
    )
    async def divorce(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        m = await self.get_marriage(ctx.author.id)
        if not m:
            return await ctx.send("-# you aren't married to anyone")

        partner_id = m[0]
        p_name, _ = await self._get_user_display(partner_id, ctx.guild)

        view = DivorceConfirmView(ctx.author, partner_id, self)
        view.status_text = f"-# are you sure you want to divorce **{p_name}**?"
        view.rebuild()
        await send_panel(ctx, view)

    @commands.command(name="marriage", aliases=["marrystatus"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.marriage [@user]`",
        desc="Displays marriage status, partner, anniversary duration, proposal statistics, and custom glass card.",
        section="Fun",
        perm_tier="public",
        examples=[".marriage", ".marriage @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def marriage(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        target = user or ctx.author
        m = await self.get_marriage(target.id)
        stats = await self.get_proposal_stats(target.id)
        sent, recv, accepted, declined = stats

        if not m:
            av_bytes = await self._fetch_avatar(target)
            card_buf = await asyncio.to_thread(
                _render_single_card,
                av_bytes,
                target.display_name,
                f"@{target.name}",
                sent,
                recv,
            )
            file = discord.File(card_buf, filename="marriage.png")
            return await ctx.send(file=file)

        partner_id, iso_str, _ = m
        try:
            married_dt = datetime.fromisoformat(iso_str)
            long_dur, short_dur, days, tier_title = _format_married_duration(married_dt)
            date_str = married_dt.strftime("%b %d, %Y")
        except Exception:
            long_dur = "Some Time"
            tier_title = "✦  E T E R N A L   V O W  ✦"
            date_str = "Recently"

        partner_name, partner_tag = await self._get_user_display(partner_id, ctx.guild)
        partner_obj = ctx.guild.get_member(partner_id) or self.bot.get_user(partner_id)

        av1_bytes = await self._fetch_avatar(target)
        av2_bytes = await self._fetch_avatar(partner_obj) if partner_obj else None

        # Compute shared children count (union of both spouses' children)
        my_children = set(await self.get_children(target.id))
        partner_children = set(await self.get_children(partner_id))
        total_children = len(my_children | partner_children)

        card_buf = await asyncio.to_thread(
            _render_marriage_card,
            av1_bytes,
            av2_bytes,
            target.display_name,
            partner_name,
            f"@{target.name}",
            partner_tag,
            long_dur,
            date_str,
            sent,
            recv,
            tier_title,
            total_children,
        )

        file = discord.File(card_buf, filename="marriage.png")
        await ctx.send(file=file)

    @commands.command(name="marrysetstats", aliases=["setproposals"])
    @help_meta(
        usage="`.marrysetstats <@user> <sent> <received>`",
        desc="Sets the proposal statistics for a user.",
        section="Fun",
        perm_tier="whitelist",
        examples=[".marrysetstats @someone 5 12"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member to update."},
            {"name": "sent", "type": "int", "required": True, "desc": "Proposals sent count."},
            {"name": "received", "type": "int", "required": True, "desc": "Proposals received count."},
        ],
        note="Server Owner / Whitelisted only.",
    )
    async def marrysetstats(self, ctx: commands.Context, user: discord.Member = None, sent: int = 0, received: int = 0):
        if not is_owner_or_creator(ctx):
            config = get_config() or {}
            guild_config = config.get(str(ctx.guild.id), {}) if ctx.guild else {}
            whitelist = guild_config.get("whitelist", [])
            # Use set of strings once, consistent with help.py/admin.py
            wl_set = {str(uid) for uid in whitelist}
            if str(ctx.author.id) not in wl_set:
                return await ctx.send("no perms")

        if user is None:
            return await ctx.send("usage: `.marrysetstats <@user> <sent> <received>`")

        await self.set_proposal_stats(user.id, max(0, sent), max(0, received))
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except Exception:
            await ctx.send(f"-# updated proposal stats for {user.display_name}: `{sent}` sent • `{received}` received")

    @commands.command(name="marriages", aliases=["marrylist", "marrytop"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.marriages`",
        desc="Lists the top longest lasting marriages in this server.",
        section="Fun",
        perm_tier="public",
        examples=[".marriages", ".marrytop"],
        params=[],
    )
    async def marrylist(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not self.db:
            return await ctx.send("-# no marriage records found")

        # Filter by guild_id to avoid cross-guild leakage; fallback to member_ids if legacy rows have guild_id=0
        async with self.db.execute(
            "SELECT user1_id, user2_id, married_at FROM marriages WHERE guild_id = ? ORDER BY married_at ASC",
            (ctx.guild.id,),
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            async with self.db.execute(
                "SELECT user1_id, user2_id, married_at, guild_id FROM marriages ORDER BY married_at ASC",
            ) as cur:
                all_rows = await cur.fetchall()
            guild_member_ids = {m.id for m in ctx.guild.members}
            rows = [(u1, u2, iso) for u1, u2, iso, gid in all_rows if gid == ctx.guild.id or (gid == 0 and (u1 in guild_member_ids or u2 in guild_member_ids))]

        if not rows:
            return await ctx.send("-# no marriages in this server yet")

        lines = []
        for i, (u1, u2, iso_str) in enumerate(rows[:20], 1):
            try:
                days = (datetime.now(timezone.utc) - datetime.fromisoformat(iso_str)).days
                d_str = f"{days}d"
            except Exception:
                d_str = "?"
            lines.append(f"`{i}.` ✦ <@{u1}> & <@{u2}> — `{d_str}`")

        embed = discord.Embed(
            title="server marriages",
            description="\n".join(lines),
            color=get_embed_color(ctx.guild.id),
        )
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # ── Adoption & Family Commands ─────────────────────────────────
    @commands.command(name="adopt")
    @commands.cooldown(1, 15, commands.BucketType.user)
    @help_meta(
        usage="`.adopt <@user>`",
        desc="Sends an adoption proposal to adopt another member into your family.",
        section="Fun",
        perm_tier="public",
        examples=[".adopt @someone"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member to adopt."},
        ],
        note="Target user must accept within 60 seconds.",
    )
    async def adopt(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if user is None:
            return await ctx.send("-# usage: `.adopt <@user>`")
        if user.id == ctx.author.id:
            return await ctx.send(random.choice(LOGIC_BLOCKS["SELF_ADOPT"]))
        if user.bot:
            return await ctx.send(random.choice(LOGIC_BLOCKS["BOT_TARGET_ADOPT"]))

        # TTL lock check
        if self._is_locked(ctx.author.id):
            return await ctx.send("-# you already have a pending proposal")
        if self._is_locked(user.id):
            return await ctx.send("-# that user already has a pending proposal")

        # Opt-out checks
        if await self.is_opted_out(ctx.author.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT_SELF"]))
        if await self.is_opted_out(user.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT"]).format(target=user.display_name))

        # Check existing parents cap (max 2)
        parents = await self.get_parents(user.id)
        if len(parents) >= 2:
            return await ctx.send(random.choice(LOGIC_BLOCKS["PARENT_CAP_REACHED"]).format(target=user.display_name))
        if ctx.author.id in parents:
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_YOUR_CHILD"]).format(target=user.display_name))
        is_retroactive_spouse = False
        if len(parents) == 1:
            p1_id = parents[0]
            m_p1 = await self.get_marriage(p1_id)
            if m_p1 and m_p1[0] == ctx.author.id:
                is_retroactive_spouse = True

        # Kinship check
        rel = await self.resolve_relationship(ctx.author.id, user.id, mode="combined")
        adopt_kinship_map = {
            "Married (Spouse)": "ADOPT_SPOUSE",
            "Parent": "ADOPT_PARENT",
            "Grandparent": "ADOPT_GRANDPARENT",
            "Ancestor": "ADOPT_ANCESTOR",
            "Step-Parent": "ADOPT_STEP_PARENT",
            "Parent-in-law": "ADOPT_PARENT_IN_LAW",
            "Child-in-law": "ADOPT_CHILD_IN_LAW",
            "Sibling": "ADOPT_SIBLING",
            "Step-Sibling": "ADOPT_STEP_SIBLING",
            "Sibling-in-law": "ADOPT_SIBLING_IN_LAW",
            "Aunt/Uncle": "ADOPT_AUNT_UNCLE",
            "Niece/Nephew": "ADOPT_NIECE_NEPHEW",
            "Cousin": "ADOPT_COUSIN",
        }
        if is_retroactive_spouse and rel == "Step-Child":
            pass
        elif rel in adopt_kinship_map:
            return await ctx.send(random.choice(KINSHIP_JOKES[adopt_kinship_map[rel]]))
        elif rel == "Child":
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_YOUR_CHILD"]).format(target=user.display_name))
        elif rel in ("Grandchild", "Descendant"):
            return await ctx.send("-# you cannot adopt your own descendant/grandchild bro")
        elif rel != "Unrelated":
            return await ctx.send("-# you cannot adopt someone who is already part of your family lineage (extended family)")

        # Cycle check (catches descendant-adopts-ancestor and other loops)
        if await self.is_ancestor_or_descendant(ctx.author.id, user.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["CYCLE_DETECTED"]).format(target=user.display_name))

        # Check author's spouse
        m_author = await self.get_marriage(ctx.author.id)
        author_spouse = m_author[0] if m_author else None
        if author_spouse and not is_retroactive_spouse:
            if author_spouse == user.id:
                return await ctx.send(random.choice(KINSHIP_JOKES["ADOPT_SPOUSE"]))
            sp_rel = await self.resolve_relationship(author_spouse, user.id, mode="combined")
            if sp_rel != "Unrelated":
                return await ctx.send("-# your spouse is already related to that user")
            if await self.is_ancestor_or_descendant(author_spouse, user.id):
                return await ctx.send(random.choice(LOGIC_BLOCKS["CYCLE_DETECTED"]).format(target=user.display_name))

        if len(parents) == 1 and not is_retroactive_spouse:
            p1_id = parents[0]
            p1_name, _ = await self._get_user_display(p1_id, ctx.guild)
            return await ctx.send(f"-# you are not married to {p1_name}, cannot adopt")

        if not await self._try_acquire_locks(ctx.author.id, user.id):
            return await ctx.send("-# you or the target already has a pending proposal")

        view = AdoptProposalView(ctx.author, user, self)
        try:
            await send_panel(ctx, view)
        except Exception:
            self._release_locks(ctx.author.id, user.id)
            raise

    @commands.command(name="makeparent", aliases=["askparent"])
    @commands.cooldown(1, 15, commands.BucketType.user)
    @help_meta(
        usage="`.makeparent <@user>`",
        desc="Asks another server member to become your parent.",
        section="Fun",
        perm_tier="public",
        examples=[".makeparent @someone"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Member to request as parent."},
        ],
    )
    async def makeparent(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if user is None:
            return await ctx.send("-# usage: `.makeparent <@user>`")
        if user.id == ctx.author.id:
            return await ctx.send("-# you can't be your own parent")
        if user.bot:
            return await ctx.send("-# a bot cannot be your parent")

        # TTL lock check
        if self._is_locked(ctx.author.id):
            return await ctx.send("-# you already have a pending proposal")
        if self._is_locked(user.id):
            return await ctx.send("-# that user already has a pending proposal")

        if await self.is_opted_out(ctx.author.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT_SELF"]))
        if await self.is_opted_out(user.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["OPTED_OUT"]).format(target=user.display_name))

        # DIRECTION FLIP: check AUTHOR's parent cap (author becomes the child)
        parents = await self.get_parents(ctx.author.id)
        if len(parents) >= 2:
            return await ctx.send("-# you already have 2 parents")
        if user.id in parents:
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_YOUR_PARENT"]).format(target=user.display_name))
        is_retroactive_spouse = False
        if len(parents) == 1:
            p1_id = parents[0]
            m_p1 = await self.get_marriage(p1_id)
            if m_p1 and m_p1[0] == user.id:
                is_retroactive_spouse = True

        # Kinship check (user adopting author)
        rel = await self.resolve_relationship(user.id, ctx.author.id, mode="combined")
        adopt_kinship_map = {
            "Married (Spouse)": "ADOPT_SPOUSE",
            "Parent": "ADOPT_PARENT",
            "Grandparent": "ADOPT_GRANDPARENT",
            "Ancestor": "ADOPT_ANCESTOR",
            "Step-Parent": "ADOPT_STEP_PARENT",
            "Parent-in-law": "ADOPT_PARENT_IN_LAW",
            "Child-in-law": "ADOPT_CHILD_IN_LAW",
            "Sibling": "ADOPT_SIBLING",
            "Step-Sibling": "ADOPT_STEP_SIBLING",
            "Sibling-in-law": "ADOPT_SIBLING_IN_LAW",
            "Aunt/Uncle": "ADOPT_AUNT_UNCLE",
            "Niece/Nephew": "ADOPT_NIECE_NEPHEW",
            "Cousin": "ADOPT_COUSIN",
        }
        if is_retroactive_spouse and rel == "Step-Child":
            pass
        elif rel in adopt_kinship_map:
            return await ctx.send(random.choice(KINSHIP_JOKES[adopt_kinship_map[rel]]))
        elif rel == "Child":
            return await ctx.send(random.choice(LOGIC_BLOCKS["ALREADY_YOUR_PARENT"]).format(target=user.display_name))
        elif rel in ("Grandchild", "Descendant"):
            return await ctx.send("-# you cannot make your own descendant your parent bro")
        elif rel != "Unrelated":
            return await ctx.send("-# you cannot make someone your parent who is already part of your family lineage (extended family)")

        # Ancestor/descendant check
        if await self.is_ancestor_or_descendant(user.id, ctx.author.id):
            return await ctx.send(random.choice(LOGIC_BLOCKS["CYCLE_DETECTED"]).format(target=user.display_name))

        # Check target user's spouse
        m_user = await self.get_marriage(user.id)
        user_spouse = m_user[0] if m_user else None
        if user_spouse and not is_retroactive_spouse:
            if user_spouse == ctx.author.id:
                return await ctx.send(random.choice(KINSHIP_JOKES["ADOPT_SPOUSE"]))
            sp_rel = await self.resolve_relationship(user_spouse, ctx.author.id, mode="combined")
            if sp_rel != "Unrelated":
                return await ctx.send("-# that user's spouse is already related to you")
            if await self.is_ancestor_or_descendant(user_spouse, ctx.author.id):
                return await ctx.send(random.choice(LOGIC_BLOCKS["CYCLE_DETECTED"]).format(target=user.display_name))

        if len(parents) == 1 and not is_retroactive_spouse:
            p1_id = parents[0]
            p1_name, _ = await self._get_user_display(p1_id, ctx.guild)
            return await ctx.send(f"-# {user.display_name} is not married to your parent {p1_name}, cannot become your parent")

        if not await self._try_acquire_locks(ctx.author.id, user.id):
            return await ctx.send("-# you or the target already has a pending proposal")

        view = MakeParentProposalView(ctx.author, user, self)
        try:
            await send_panel(ctx, view)
        except Exception:
            self._release_locks(ctx.author.id, user.id)
            raise

    @commands.command(name="disown")
    @commands.cooldown(1, 20, commands.BucketType.user)
    @help_meta(
        usage="`.disown <@user>`",
        desc="Disowns an adopted child with safety confirmation.",
        section="Fun",
        perm_tier="public",
        examples=[".disown @someone"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "Child to disown."},
        ],
    )
    async def disown(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if user is None:
            return await ctx.send("-# usage: `.disown <@user>`")

        children = await self.get_children(ctx.author.id)
        if user.id not in children:
            return await ctx.send(f"-# {user.display_name} is not your child")

        view = DisownConfirmView(ctx.author, user.id, self)
        view.status_text = f"-# are you sure you want to disown **{user.display_name}**?"
        view.rebuild()
        await send_panel(ctx, view)

    @commands.command(name="emancipate", aliases=["runaway", "leavefamily"])
    @commands.cooldown(1, 20, commands.BucketType.user)
    @help_meta(
        usage="`.emancipate`",
        desc="Emancipate and remove yourself from your parent(s) lineage.",
        section="Fun",
        perm_tier="public",
        examples=[".emancipate", ".runaway"],
        params=[],
    )
    async def emancipate(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        parents = await self.get_parents(ctx.author.id)
        if not parents:
            return await ctx.send("-# you do not have any parents")

        view = EmancipateConfirmView(ctx.author, parents, self)
        await send_panel(ctx, view)

    @commands.command(name="parents", aliases=["parent"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.parents [@user]`",
        desc="Displays the parent(s) of a member.",
        section="Fun",
        perm_tier="public",
        examples=[".parents", ".parents @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def parents(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        parents = await self.get_parents(target.id)
        if not parents:
            return await ctx.send(f"-# **{target.display_name}** has no parents")

        p_mentions = [f"<@{p}>" for p in parents]
        await ctx.send(f"-# **{target.display_name}**'s parents: {' & '.join(p_mentions)} ✦", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="children", aliases=["child", "kids"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.children [@user]`",
        desc="Displays the children of a member.",
        section="Fun",
        perm_tier="public",
        examples=[".children", ".children @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def children(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        children = await self.get_children(target.id)
        if not children:
            return await ctx.send(f"-# **{target.display_name}** has no children")

        c_mentions = [f"<@{c}>" for c in children]
        await ctx.send(f"-# **{target.display_name}**'s children ({len(children)}): {', '.join(c_mentions)} ✦", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="siblings", aliases=["sibling", "bros"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.siblings [@user]`",
        desc="Displays the siblings of a member.",
        section="Fun",
        perm_tier="public",
        examples=[".siblings", ".siblings @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def siblings(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        siblings = await self.get_siblings(target.id)
        if not siblings:
            return await ctx.send(f"-# **{target.display_name}** has no siblings")

        s_mentions = [f"<@{s}>" for s in siblings]
        await ctx.send(f"-# **{target.display_name}**'s siblings ({len(siblings)}): {', '.join(s_mentions)} ✦", allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="family", aliases=["fam"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.family [@user]`",
        desc="Displays a complete family summary overview for a member.",
        section="Fun",
        perm_tier="public",
        examples=[".family", ".family @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def family(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        m = await self.get_marriage(target.id)
        parents = await self.get_parents(target.id)
        # Merge parent's spouse as step-parent only if not already present — dedupe to avoid double-count
        if len(parents) == 1:
            p_m = await self.get_marriage(parents[0])
            if p_m and p_m[0] not in parents and p_m[0] != target.id:
                parents.append(p_m[0])
        parents = list(dict.fromkeys(parents))

        children = await self.get_children(target.id)
        if m:
            for sc in await self.get_children(m[0]):
                if sc not in children and sc != target.id:
                    children.append(sc)
        siblings = await self.get_siblings(target.id)
        fam_size = await self.get_family_size(target.id)
        fam_name = await self.get_family_name(target.id)

        lines = []
        if fam_name:
            fam_name = html.unescape(fam_name)
            lines.append(f"**House of {fam_name}** ✦\n")

        # Spouse
        if m:
            sp_name, _ = await self._get_user_display(m[0], ctx.guild)
            try:
                days = (datetime.now(timezone.utc) - datetime.fromisoformat(m[1])).days
                d_str = f" • `{days}d`"
            except Exception:
                d_str = ""
            lines.append(f"✦ **Spouse:** <@{m[0]}>{d_str}")
        else:
            lines.append("✦ **Spouse:** None")

        # Parents
        if parents:
            p_str = ", ".join(f"<@{p}>" for p in parents)
            lines.append(f"• **Parents:** {p_str}")
        else:
            lines.append("• **Parents:** None")

        # Children
        if children:
            c_str = ", ".join(f"<@{c}>" for c in children[:8])
            if len(children) > 8:
                c_str += f" *(+{len(children)-8} more)*"
            lines.append(f"• **Children ({len(children)}):** {c_str}")
        else:
            lines.append("• **Children:** None")

        # Siblings
        if siblings:
            s_str = ", ".join(f"<@{s}>" for s in siblings[:8])
            if len(siblings) > 8:
                s_str += f" *(+{len(siblings)-8} more)*"
            lines.append(f"• **Siblings ({len(siblings)}):** {s_str}")

        lines.append(f"\n*Total Family Size: `{fam_size}` member{'s' if fam_size != 1 else ''}*")

        embed = discord.Embed(
            title=f"{target.display_name}'s family",
            description="\n".join(lines),
            color=get_embed_color(ctx.guild.id if ctx.guild else 0),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="tree", aliases=["familytree", "lineage"])
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.tree [@user]`",
        desc="Generates a customized visual family lineage graphic card.",
        section="Fun",
        perm_tier="public",
        examples=[".tree", ".tree @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to view tree for. Defaults to you."},
        ],
    )
    async def tree(self, ctx: commands.Context, user: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        target = user or ctx.author
        fam_name = await self.get_family_name(target.id)

        target_m = await self.get_marriage(target.id)
        tree_spouse_id = target_m[0] if target_m else None

        graph = await self.load_family_graph(seed_ids=(target.id,))
        component = graph.get_component(target.id)

        # BFS from target.id (gen=0) to assign generations across the component
        gen: dict[int, int] = {target.id: 0}
        q = deque([target.id])
        while q:
            curr = q.popleft()
            curr_gen = gen[curr]
            sp = graph.spouse_of.get(curr)
            if sp is not None and sp not in gen:
                gen[sp] = curr_gen
                q.append(sp)
            for p in graph.parents_of.get(curr, set()):
                if p not in gen:
                    gen[p] = curr_gen - 1
                    q.append(p)
            for c in graph.children_of.get(curr, set()):
                if c not in gen:
                    gen[c] = curr_gen + 1
                    q.append(c)

        for u in component:
            if u not in gen:
                gen[u] = 0

        # Bulk warm name cache for all members of the component
        await self.get_cached_names(component)

        # Pre-fetch avatars for key members (target, spouse, direct parents)
        avatar_targets = [target.id]
        if tree_spouse_id and tree_spouse_id not in avatar_targets:
            avatar_targets.append(tree_spouse_id)
        for p in graph.parents_of.get(target.id, set()):
            if p not in avatar_targets and len(avatar_targets) < 4:
                avatar_targets.append(p)

        avatar_bytes_map: dict[int, bytes | None] = {}

        async def _fetch_single_av(uid: int):
            cached_av = self._get_cached_avatar(uid)
            if cached_av is not None:
                avatar_bytes_map[uid] = cached_av
                return
            m = ctx.guild.get_member(uid) if ctx.guild else None
            if not m and hasattr(self.bot, "get_user"):
                m = self.bot.get_user(uid)
            if m and isinstance(getattr(m, "id", None), int):
                try:
                    b = await asyncio.wait_for(self._fetch_avatar(m), timeout=0.4)
                    if b:
                        self._set_cached_avatar(uid, b)
                    avatar_bytes_map[uid] = b
                except Exception:
                    avatar_bytes_map[uid] = None
            else:
                avatar_bytes_map[uid] = None

        await asyncio.gather(*[_fetch_single_av(u) for u in avatar_targets])

        async def fetch_node(uid: int, fallback_role: str = "Member", is_direct: bool = True) -> TreeNode:
            if uid in self._name_cache:
                name, tag = self._name_cache[uid], f"@{uid}"
            else:
                name, tag = await self._get_user_display(uid, ctx.guild)
                self._cache_name(uid, name)
            sp_uid = graph.spouse_of.get(uid)

            is_focus = (uid == target.id)
            if is_focus:
                role = "Focus"
            elif uid == tree_spouse_id:
                role = "Spouse"
            else:
                rel = graph.resolve_relationship(target.id, uid, mode="combined")
                if rel in ("Self", "Unrelated", "Extended Family"):
                    role = fallback_role
                elif rel == "Married (Spouse)":
                    role = "Spouse"
                elif rel in ("Sibling-in-law", "Child-in-law"):
                    role = "In-law"
                elif rel == "Parent-in-law":
                    role = "Parent-in-law"
                else:
                    role = rel

            return TreeNode(
                uid, name, tag, role,
                is_direct=is_direct,
                is_focus=is_focus,
                av_bytes=avatar_bytes_map.get(uid),
                spouse_uid=sp_uid,
            )

        # Partition ancestors and middle tier by generation
        grandparent_set = {u for u in component if gen.get(u, 0) <= -2 and u != target.id and u != tree_spouse_id}
        parent_set = {u for u in component if gen.get(u, 0) == -1 and u != target.id and u != tree_spouse_id}
        middle_set = {u for u in component if gen.get(u, 0) == 0}
        middle_set.add(target.id)

        # Canonical sort for ancestor tiers
        def sort_nodes_canonically(uids: set[int]) -> list[int]:
            keys = {}
            for u in uids:
                sp = graph.spouse_of.get(u)
                if sp is not None:
                    m_pair = (min(u, sp), max(u, sp))
                    m_date = graph.marriage_dates.get(m_pair) or "9999-99-99T99:99:99"
                    keys[u] = (m_date, min(u, sp), u)
                else:
                    keys[u] = ("9999-99-99T99:99:99", u, u)
            return sorted(uids, key=lambda u: keys[u])

        grandparents_nodes: list[TreeNode] = []
        parents_nodes: list[TreeNode] = []
        if grandparent_set:
            gp_ids = sort_nodes_canonically(grandparent_set)
            p_ids = sort_nodes_canonically(parent_set)
            grandparents_nodes = list(await asyncio.gather(*[fetch_node(gpid, fallback_role="Grandparent") for gpid in gp_ids]))
            parents_nodes = list(await asyncio.gather(*[fetch_node(pid, fallback_role="Parent") for pid in p_ids]))
        elif parent_set:
            p_ids = sort_nodes_canonically(parent_set)
            parents_nodes = list(await asyncio.gather(*[fetch_node(pid, fallback_role="Parent") for pid in p_ids]))

        # Group couples in middle tier (gen == 0) deterministically
        clusters_map = {}
        cluster_seen = set()
        for uid in sorted(middle_set):
            if uid in cluster_seen:
                continue
            sp = graph.spouse_of.get(uid)
            if sp is not None and sp in middle_set:
                cluster_seen.add(uid)
                cluster_seen.add(sp)
                # If target is part of the couple, target MUST be the root
                if uid == target.id or sp == target.id:
                    root_id = target.id
                else:
                    rel_u = graph.resolve_relationship(target.id, uid, mode="combined")
                    rel_sp = graph.resolve_relationship(target.id, sp, mode="combined")
                    u_direct = rel_u in ("Sibling", "Step-Sibling", "Cousin")
                    sp_direct = rel_sp in ("Sibling", "Step-Sibling", "Cousin")
                    if u_direct and not sp_direct:
                        root_id = uid
                    elif sp_direct and not u_direct:
                        root_id = sp
                    else:
                        root_id = min(uid, sp)
                m_pair = (min(uid, sp), max(uid, sp))
                m_date = graph.marriage_dates.get(m_pair) or "9999-99-99T99:99:99"
                couple_key = (m_date, min(uid, sp))
            else:
                cluster_seen.add(uid)
                root_id = uid
                sp = graph.spouse_of.get(uid)
                if sp is not None:
                    m_pair = (min(uid, sp), max(uid, sp))
                    m_date = graph.marriage_dates.get(m_pair) or "9999-99-99T99:99:99"
                    couple_key = (m_date, min(uid, sp))
                else:
                    couple_key = ("9999-99-99T99:99:99", uid)
            clusters_map[root_id] = couple_key

        sibling_cluster_ids = sorted(clusters_map.keys(), key=lambda r: clusters_map[r])
        if not sibling_cluster_ids:
            sibling_cluster_ids = [target.id]

        cluster_root_ids = set(sibling_cluster_ids)
        visited: set[int] = set(grandparent_set) | set(parent_set) | cluster_root_ids

        async def fetch_subtree(
            uid: int,
            fallback_role: str = "Member",
            is_direct: bool = True,
            depth: int = 0,
            max_depth: int = 40,
        ) -> TreeNode:
            visited.add(uid)
            node = await fetch_node(uid, fallback_role=fallback_role, is_direct=is_direct)

            if depth >= max_depth:
                log.warning("tree subtree hit depth cap at uid %s", uid)
                return node

            # Check spouse
            spouse_id = graph.spouse_of.get(uid)
            if (
                spouse_id
                and spouse_id not in visited
                and spouse_id not in cluster_root_ids
            ):
                visited.add(spouse_id)
                node.spouse = await fetch_node(
                    spouse_id,
                    fallback_role="Spouse" if node.is_focus else "In-law",
                    is_direct=False,
                )

            # Union children of user AND their spouse
            child_ids = list(graph.children_of.get(uid, set()))
            if spouse_id:
                for sc in graph.children_of.get(spouse_id, set()):
                    if sc not in child_ids:
                        child_ids.append(sc)

            unvisited_children = [
                cid for cid in child_ids
                if cid not in visited and gen.get(cid, 1) > gen.get(uid, 0)
            ]
            visited.update(unvisited_children)
            if unvisited_children:
                node.children = list(await asyncio.gather(*[
                    fetch_subtree(
                        cid,
                        fallback_role="Child",
                        is_direct=True,
                        depth=depth + 1,
                        max_depth=max_depth,
                    )
                    for cid in sorted(unvisited_children)
                ]))

            return node

        sibling_clusters = await asyncio.gather(
            *[fetch_subtree(cid, fallback_role="Focus" if cid == target.id else "Sibling") for cid in sibling_cluster_ids]
        )

        focus_avatar = avatar_bytes_map.get(target.id)
        focus_stub = TreeNode(target.id, target.display_name, "", "Focus", is_focus=True, av_bytes=focus_avatar)

        # Single-image tree (user preference) — no pagination, render all tiers in one card
        try:
            card_buf = await asyncio.to_thread(
                _render_tree_card,
                focus_stub,
                parents_nodes,
                grandparents_nodes,
                list(sibling_clusters),
                fam_name,
            )
        except Exception:
            log.exception("tree render failed for %s", target.id)
            return await ctx.send("-# couldn't render the family tree, try again in a bit.")
        file = discord.File(card_buf, filename="tree.png")
        await ctx.send(file=file)

    @commands.command(name="relationship", aliases=["rel", "relation"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.relationship <@user1> [user2]`",
        desc="Calculates and explains the exact family kinship relation between two members.",
        section="Fun",
        perm_tier="public",
        examples=[".relationship @someone", ".relationship @user1 @user2"],
        params=[
            {"name": "user1", "type": "user", "required": True, "desc": "First member."},
            {"name": "user2", "type": "user", "required": False, "desc": "Second member. Defaults to you."},
        ],
    )
    async def relationship(self, ctx: commands.Context, user1: discord.Member = None, user2: discord.Member = None):
        if user1 is None:
            return await ctx.send("-# usage: `.relationship <@user1> [user2]`")

        if user2 is None:
            u1, u2 = ctx.author, user1
        else:
            u1, u2 = user1, user2

        if u1.id == u2.id:
            return await ctx.send("-# they are the same person")

        blood_rel = await self.resolve_relationship(u1.id, u2.id, mode="blood")
        combined_rel = await self.resolve_relationship(u1.id, u2.id, mode="combined")

        if blood_rel != "Unrelated":
            desc = f"**{u2.display_name}** is **{u1.display_name}**'s **{blood_rel}** (Bloodline) ✦"
        elif combined_rel != "Unrelated":
            desc = f"**{u2.display_name}** is **{u1.display_name}**'s **{combined_rel}** (Combined Family) ✦"
        else:
            desc = f"**{u1.display_name}** and **{u2.display_name}** are not related."

        await ctx.send(f"-# {desc}")

    @commands.command(name="familysize")
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.familysize [@user]`",
        desc="Calculates total number of connected relatives in a member's family network.",
        section="Fun",
        perm_tier="public",
        examples=[".familysize", ".familysize @someone"],
        params=[
            {"name": "user", "type": "user", "required": False, "desc": "Member to check. Defaults to you."},
        ],
    )
    async def familysize(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        size = await self.get_family_size(target.id)
        await ctx.send(f"-# **{target.display_name}**'s family network contains **{size}** connected member{'s' if size != 1 else ''} ✦")

    @commands.command(name="familytop", aliases=["famtop", "topfamilies"])
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage="`.familytop`",
        desc="Leaderboard of the largest family dynasties in this server.",
        section="Fun",
        perm_tier="public",
        examples=[".familytop"],
        params=[],
    )
    async def familytop(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not self.db:
            return await ctx.send("-# no family data available")

        # Collect unique users in this guild with relations
        member_ids = {m.id for m in ctx.guild.members if not m.bot}
        if not member_ids:
            return await ctx.send("-# no members found")

        # Build adjacency in-memory with batched queries to avoid O(M*N) sequential DB hits
        family_sizes: list[tuple[int, int]] = []
        seen_roots = set()
        # Batch-fetch all edges for this guild to compute components locally
        try:
            async with self.db.execute(
                "SELECT user1_id, user2_id FROM marriages WHERE guild_id = ?", (ctx.guild.id,)
            ) as cur:
                marriage_rows = await cur.fetchall()
            async with self.db.execute(
                "SELECT parent_id, child_id FROM adoptions WHERE guild_id = ?", (ctx.guild.id,)
            ) as cur:
                adoption_rows = await cur.fetchall()
        except Exception:
            marriage_rows, adoption_rows = [], []
        # Fallback: if guild_id filtering yields nothing (legacy rows with 0), scan by member_ids
        if not marriage_rows and not adoption_rows and member_ids:
            # Chunk at <=450 ids (2 * 450 = 900 < SQLite 999 variable limit)
            member_list = list(member_ids)
            seen_marriages: set[tuple[int, int]] = set()
            seen_adoptions: set[tuple[int, int]] = set()
            try:
                for i in range(0, len(member_list), 450):
                    chunk = member_list[i : i + 450]
                    placeholders = ",".join("?" * len(chunk))
                    params = (*chunk, *chunk)
                    async with self.db.execute(
                        f"SELECT user1_id, user2_id FROM marriages WHERE user1_id IN ({placeholders}) OR user2_id IN ({placeholders})",  # noqa: S608
                        params,
                    ) as cur:
                        for row in await cur.fetchall():
                            seen_marriages.add((row[0], row[1]))
                    async with self.db.execute(
                        f"SELECT parent_id, child_id FROM adoptions WHERE parent_id IN ({placeholders}) OR child_id IN ({placeholders})",  # noqa: S608
                        params,
                    ) as cur:
                        for row in await cur.fetchall():
                            seen_adoptions.add((row[0], row[1]))
                marriage_rows = list(seen_marriages)
                adoption_rows = list(seen_adoptions)
            except Exception:
                pass
        # Build undirected adjacency
        adj: dict[int, set[int]] = {mid: set() for mid in member_ids}
        has_edge = set()
        for u1, u2 in marriage_rows:
            if u1 in member_ids or u2 in member_ids:
                if u1 in adj:
                    adj.setdefault(u1, set()).add(u2)
                if u2 in adj:
                    adj.setdefault(u2, set()).add(u1)
                # also ensure nodes outside member_ids but connected are tracked for BFS expansion limit
                if u1 not in adj and u1 not in has_edge:
                    has_edge.add(u1)
                if u2 not in adj and u2 not in has_edge:
                    has_edge.add(u2)
                # mark members with edges
                if u1 in member_ids:
                    has_edge.add(u1)
                if u2 in member_ids:
                    has_edge.add(u2)
        for p, c in adoption_rows:
            if p in adj:
                adj[p].add(c)
            else:
                adj.setdefault(p, set()).add(c)
            if c in adj:
                adj[c].add(p)
            else:
                adj.setdefault(c, set()).add(p)
            if p in member_ids:
                has_edge.add(p)
            if c in member_ids:
                has_edge.add(c)
        # BFS over adjacency to find components, limited to max_depth 6 expansion (approx)
        visited = set()
        for mid in member_ids:
            if mid in visited:
                continue
            if mid not in has_edge:
                continue
            # BFS component
            comp = set()
            q_local = deque([(mid, 0)])
            comp.add(mid)
            visited.add(mid)
            while q_local:
                curr, depth = q_local.popleft()
                if depth >= 6:
                    continue
                for nb in adj.get(curr, set()):
                    if nb not in comp:
                        comp.add(nb)
                        if nb in member_ids and nb not in visited:
                            visited.add(nb)
                            q_local.append((nb, depth + 1))
                        elif nb not in member_ids:
                            # allow traversing through non-member nodes up to depth
                            q_local.append((nb, depth + 1))
            # only count members in component for leaderboard
            member_comp = comp & member_ids
            if len(member_comp) > 1 or (len(comp) > 1 and mid in has_edge):
                # For accurate size, fallback to DB-based network if component seems incomplete
                # Use in-memory size as estimate; validate with get_family_network for top candidates if needed
                family_sizes.append((mid, len(member_comp)))
        # If batched method yields no sizes but legacy data exists, fallback to per-member sequential (with concurrency)
        if not family_sizes and has_edge:
            family_sizes = []
            seen_roots = set()
            for mid in member_ids:
                if mid in seen_roots:
                    continue
                parents, children, m = await asyncio.gather(
                    self.get_parents(mid), self.get_children(mid), self.get_marriage(mid)
                )
                if parents or children or m:
                    net = await self.get_family_network(mid, max_depth=6)
                    seen_roots.update(net)
                    family_sizes.append((mid, len(net)))

        if not family_sizes:
            return await ctx.send("-# no active families in this server yet")

        family_sizes.sort(key=lambda x: x[1], reverse=True)

        lines = []
        for i, (uid, size) in enumerate(family_sizes[:10], 1):
            fam_name = await self.get_family_name(uid)
            if fam_name:
                fam_name = html.unescape(fam_name)
            name_str = f" (House of {fam_name})" if fam_name else ""
            lines.append(f"`{i}.` <@{uid}>{name_str} — `{size}` members")

        embed = discord.Embed(
            title="top server families ✦",
            description="\n".join(lines),
            color=get_embed_color(ctx.guild.id),
        )
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="orphans")
    @commands.cooldown(1, 15, commands.BucketType.user)
    @help_meta(
        usage="`.orphans`",
        desc="Detects and cleans up adoptions where parents are deleted Discord accounts (not just users who left the server).",
        section="Fun",
        perm_tier="public",
        examples=[".orphans"],
        params=[],
    )
    async def orphans(self, ctx: commands.Context):
        parents = await self.get_parents(ctx.author.id)
        children = await self.get_children(ctx.author.id)
        if not parents and not children:
            return await ctx.send("-# you have no parents or children to check")

        cleaned = []
        # Check parent side — deleted parent accounts only
        for p in parents:
            u = self.bot.get_user(p)
            if u is None:
                is_not_found = False
                try:
                    u = await self.bot.fetch_user(p)
                except discord.NotFound:
                    is_not_found = True
                except Exception:
                    continue
                if is_not_found:
                    cleaned.append(p)
        # Check child side — deleted child accounts only
        for c in children:
            u = self.bot.get_user(c)
            if u is None:
                is_not_found = False
                try:
                    u = await self.bot.fetch_user(c)
                except discord.NotFound:
                    is_not_found = True
                except Exception:
                    continue
                if is_not_found:
                    cleaned.append(c)

        if cleaned:
            await self.delete_orphans(ctx.author.id, cleaned)
            await ctx.send(f"-# cleaned up `{len(cleaned)}` orphaned adoption connection(s) from deleted accounts ✦")
        else:
            await ctx.send("-# all of your registered parents/children are active Discord accounts ✦")

    @commands.command(name="optout")
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.optout`",
        desc="Toggles opting out of receiving marriage and adoption proposals.",
        section="Fun",
        perm_tier="public",
        examples=[".optout"],
        params=[],
    )
    async def optout(self, ctx: commands.Context):
        current = await self.is_opted_out(ctx.author.id)
        new_state = not current
        await self.set_optout(ctx.author.id, new_state)
        status = "disabled (opted out)" if new_state else "enabled (opted in)"
        await ctx.send(f"-# social proposals are now **{status}** for your account ✦")

    @commands.command(name="familyname", aliases=["setfamilyname", "housename"])
    @commands.cooldown(1, 15, commands.BucketType.user)
    @help_meta(
        usage="`.familyname <name>`",
        desc="Sets a custom dynasty name / house name for your family lineage.",
        section="Fun",
        perm_tier="public",
        examples=[".familyname Phoenix", ".familyname Celestial"],
        params=[
            {"name": "name", "type": "str", "required": True, "desc": "Dynasty name (max 32 chars)."},
        ],
    )
    async def familyname(self, ctx: commands.Context, *, name: str = None):
        if not name:
            cur = await self.get_family_name(ctx.author.id)
            if cur:
                return await ctx.send(f"-# your current family house name is **House of {cur}**")
            return await ctx.send("-# usage: `.familyname <name>`")

        # Sanitize and cap (prevent overflow) — store raw, escape only at render if needed
        clean_name = name.strip().replace("\n", " ").replace("\r", " ").strip()
        clean_name = re.sub(r"\s+", " ", clean_name)
        clean_name = clean_name[:32].strip()
        if len(clean_name) < 2:
            return await ctx.send("-# name too short (min 2 chars)")
        if len(clean_name) > 32:
            return await ctx.send("-# name too long (max 32 chars)")
        # Store raw (no html.escape); rendering will escape if needed
        raw_name = clean_name
        await self.set_family_name(ctx.author.id, raw_name)
        # Escape for display to avoid markdown injection, but not html
        display_name = raw_name.replace("`", "ˋ").replace("*", "＊")
        await ctx.send(f"-# your family dynasty is now established as **House of {display_name}** ✦", allowed_mentions=discord.AllowedMentions.none())

    # ── 8ball ───────────────────────────────────────────────────────
    @commands.command(name="8ball", aliases=["eightball"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.8ball <question>`",
        desc="Consult the magic 8-ball for an answer.",
        section="Fun",
        perm_tier="public",
        examples=[".8ball will today be good", ".8ball should i sleep"],
        params=[{"name": "question", "type": "str", "required": True, "desc": "Question to ask the 8ball."}],
    )
    async def eightball(self, ctx: commands.Context, *, question: str = None):
        if not question:
            return await ctx.send("-# ask a question")
        ans = random.choice(EIGHTBALL_RESPONSES)
        await ctx.send(f"-# {ans}")

    # ── Choose ──────────────────────────────────────────────────────
    @commands.command(name="choose", aliases=["pick"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.choose <option1>, <option2>, ...`",
        desc="Randomly chooses between comma-separated options.",
        section="Fun",
        perm_tier="public",
        examples=[".choose coffee, tea, boba", ".choose play valorant, watch anime"],
        params=[{"name": "options", "type": "str", "required": True, "desc": "Comma-separated list of choices."}],
    )
    async def choose(self, ctx: commands.Context, *, choices_str: str = None):
        if not choices_str:
            return await ctx.send("-# usage: `.choose <opt1>, <opt2>, ...`")
        if "," in choices_str:
            opts = [c.strip() for c in choices_str.split(",") if c.strip()]
        else:
            opts = [c.strip() for c in choices_str.split(" or ") if c.strip()]
        if len(opts) < 2:
            return await ctx.send("-# give me at least 2 choices separated by commas")
        pick = random.choice(opts)
        await ctx.send(f"-# i choose **{pick}**")

    # ── Rock Paper Scissors ─────────────────────────────────────────
    @commands.command(name="rps")
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.rps [@user]`",
        desc="Play an interactive game of Rock-Paper-Scissors against the bot or another member.",
        section="Fun",
        perm_tier="public",
        examples=[".rps", ".rps @someone"],
        params=[{"name": "user", "type": "user", "required": False, "desc": "Opponent to play against. Omit to play vs bot."}],
    )
    async def rps(self, ctx: commands.Context, opponent: discord.Member = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if opponent and opponent.id == ctx.author.id:
            return await ctx.send("-# you can't play against yourself")
        if opponent and opponent.bot:
            return await ctx.send("-# play against me by omitting the mention: `.rps`")

        view = RPSView(ctx.author, opponent)
        await send_panel(ctx, view)

    # ── Trivia ──────────────────────────────────────────────────────
    @commands.command(name="trivia")
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.trivia`",
        desc="Generates a multiple choice trivia challenge.",
        section="Fun",
        perm_tier="public",
        examples=[".trivia"],
        params=[],
    )
    async def trivia(self, ctx: commands.Context):
        url = "https://opentdb.com/api.php?amount=1&type=multiple"
        try:
            session = await self._ensure_http_session()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    if r.status != 200:
                        return await ctx.send("-# trivia api unavailable")
                    data = await r.json()
                    results = data.get("results", [])
                    if not results:
                        return await ctx.send("-# could not load question")
                    q_data = results[0]
        except Exception:
            return await ctx.send("-# trivia api unavailable")

        question = html.unescape(q_data.get("question", ""))
        correct = html.unescape(q_data.get("correct_answer", ""))
        incorrects = [html.unescape(a) for a in q_data.get("incorrect_answers", [])]
        category = html.unescape(q_data.get("category", "General"))
        difficulty = q_data.get("difficulty", "medium")

        options = [correct] + incorrects
        random.shuffle(options)

        view = TriviaView(
            ctx.author,
            correct,
            options,
            question=question,
            category=category,
            difficulty=difficulty,
        )
        await send_panel(ctx, view)

    # ── Would You Rather ────────────────────────────────────────────
    @commands.command(name="wyr", aliases=["wouldyourather"])
    @commands.cooldown(1, 8, commands.BucketType.channel)
    @help_meta(
        usage="`.wyr`",
        desc="Posts a Would You Rather dilemma with live community voting buttons.",
        section="Fun",
        perm_tier="public",
        examples=[".wyr"],
        params=[],
    )
    async def wyr(self, ctx: commands.Context):
        opt1, opt2 = random.choice(WYR_QUESTIONS)
        view = WYRView(opt1, opt2, guild_id=ctx.guild.id if ctx.guild else None)
        await send_panel(ctx, view)

    async def _can_audit_social(self, ctx: commands.Context) -> bool:
        author = getattr(ctx, "author", None)
        if author is None:
            return False
        if is_creator(getattr(author, "id", None)):
            return True
        is_owner_fn = getattr(self.bot, "is_owner", None) if self.bot is not None else None
        if callable(is_owner_fn):
            res = is_owner_fn(author)
            if inspect.isawaitable(res):
                try:
                    return bool(await res)
                except Exception:
                    return False
            if isinstance(res, bool):
                return res
        return False

    async def _had_prior_marriage_unlocked(self, p1: int, p2: int, later_adopted_at: str | None = None) -> bool:
        if not self.db:
            return False
        a, b = _ordered_pair(p1, p2)
        try:
            async with self.db.execute(
                "SELECT married_at, divorced_at FROM marriage_history "
                "WHERE (user1_id=? AND user2_id=?) OR (user1_id=? AND user2_id=?)",
                (a, b, b, a),
            ) as cur:
                rows = await cur.fetchall()
        except Exception:
            return False
        if not rows:
            return False
        if not later_adopted_at:
            return True
        try:
            adopted_dt = datetime.fromisoformat(later_adopted_at)
            if adopted_dt.tzinfo is None:
                adopted_dt = adopted_dt.replace(tzinfo=timezone.utc)
        except Exception:
            return True
        for m_at, d_at in rows:
            try:
                m_dt = datetime.fromisoformat(m_at)
                d_dt = datetime.fromisoformat(d_at)
                if m_dt.tzinfo is None:
                    m_dt = m_dt.replace(tzinfo=timezone.utc)
                if d_dt.tzinfo is None:
                    d_dt = d_dt.replace(tzinfo=timezone.utc)
                if m_dt <= adopted_dt <= d_dt:
                    return True
            except Exception:
                return True
        return False

    @commands.command(name="socialaudit")
    @commands.check(lambda ctx: is_creator(getattr(getattr(ctx, "author", None), "id", None)) or ctx.bot.is_owner(ctx.author))
    @help_meta(
        usage="`.socialaudit [flag]`",
        desc="audits social database for illegal adoptions, unmarried co-parents, and cycles",
        section="Fun",
        owner=True,
        perm_tier="creator",
        examples=[".socialaudit", ".socialaudit --fix"],
        params=[
            {"name": "flag", "type": "string", "required": False, "desc": "pass --fix to apply repairs"},
        ],
        note="Creator / Bot Owner only.",
    )
    async def socialaudit(self, ctx: commands.Context, fix_flag: str = None):
        if not await self._can_audit_social(ctx):
            return await ctx.send("-# only the bot creator or owner can run socialaudit")
        if not self.db:
            return await ctx.send("-# database not connected")

        should_fix = (fix_flag == "--fix")
        issues = []
        fixed_actions = []

        async with self._db_lock:
            if should_fix:
                await self.db.execute("BEGIN IMMEDIATE")
            try:
                # 1. Check children with >2 parents
                async with self.db.execute("SELECT child_id, COUNT(*) as c FROM adoptions GROUP BY child_id HAVING c > 2") as cur:
                    over_parents = await cur.fetchall()

                for row in over_parents:
                    cid = row[0]
                    cnt = row[1]
                    async with self.db.execute("SELECT parent_id, adopted_at FROM adoptions WHERE child_id=? ORDER BY adopted_at ASC", (cid,)) as cur:
                        p_rows = await cur.fetchall()
                    issues.append(f"[PARENT CAP] Child {cid} has {cnt} parents: {[p[0] for p in p_rows]}")
                    if should_fix:
                        excess = p_rows[2:]
                        for p in excess:
                            await self.db.execute("DELETE FROM adoptions WHERE parent_id=? AND child_id=?", (p[0], cid))
                            fixed_actions.append(f"Removed excess parent {p[0]} from child {cid}")

                # 2. Check children with 2 parents who are NOT currently married (preserve divorced co-parents)
                async with self.db.execute("SELECT child_id FROM adoptions GROUP BY child_id HAVING COUNT(*) = 2") as cur:
                    two_parent_kids = [r[0] for r in await cur.fetchall()]

                for cid in two_parent_kids:
                    async with self.db.execute("SELECT parent_id, adopted_at FROM adoptions WHERE child_id=? ORDER BY adopted_at ASC", (cid,)) as cur:
                        parents = await cur.fetchall()
                    if len(parents) == 2:
                        p1, p2 = parents[0][0], parents[1][0]
                        later_adopted_at = parents[1][1]
                        m = await self.get_marriage(p1)
                        if not m or m[0] != p2:
                            if await self._had_prior_marriage_unlocked(p1, p2, later_adopted_at):
                                continue
                            issues.append(f"[UNMARRIED CO-PARENTS] Child {cid} has unmarried co-parents: {p1} and {p2}")
                            if should_fix:
                                await self.db.execute("DELETE FROM adoptions WHERE parent_id=? AND child_id=?", (p2, cid))
                                fixed_actions.append(f"Removed unmarried 2nd parent {p2} from child {cid}")

                # 3. Check direct ancestor/descendant cycles
                async with self.db.execute("SELECT parent_id, child_id FROM adoptions") as cur:
                    all_adoptions = await cur.fetchall()
                async with self.db.execute("SELECT user1_id, user2_id, married_at FROM marriages") as cur:
                    all_marriages = await cur.fetchall()
                async with self.db.execute("SELECT parent_id, child_id, adopted_at FROM adoptions") as cur:
                    all_adoptions_full = await cur.fetchall()
                graph = FamilyGraph(all_marriages, all_adoptions_full)

                seen_cycles = set()
                for pid, cid in all_adoptions:
                    if (cid, pid) in seen_cycles:
                        continue
                    if graph.is_ancestor(cid, pid):
                        seen_cycles.add((pid, cid))
                        issues.append(f"[CYCLE] Directed cycle between parent {pid} and child {cid}")
                        if should_fix:
                            await self.db.execute("DELETE FROM adoptions WHERE parent_id=? AND child_id=?", (pid, cid))
                            fixed_actions.append(f"Broken cycle: deleted adoption edge {pid} -> {cid}")

                if should_fix and fixed_actions:
                    await self.db.commit()
                    self._invalidate_kinship_cache()
                elif should_fix:
                    await self.db.execute("ROLLBACK")
            except Exception:
                if should_fix:
                    try:
                        await self.db.execute("ROLLBACK")
                    except Exception:
                        pass
                raise

        report_lines = []
        report_lines.append(f"Social DB Audit Report ({'FIX APPLIED' if should_fix else 'SCAN ONLY'}):")
        report_lines.append(f"Issues Found: {len(issues)}")
        if issues:
            report_lines.extend(issues)
        if should_fix:
            report_lines.append(f"Fixes Applied: {len(fixed_actions)}")
            report_lines.extend(fixed_actions)
        elif issues:
            report_lines.append("\nTo apply repairs, run: .socialaudit --fix")

        full_report = "\n".join(report_lines)
        if len(full_report) <= 1900:
            await ctx.send(f"```text\n{full_report}\n```")
        else:
            summary = f"-# audit found **{len(issues)}** issue(s). report attached as file."
            if should_fix:
                summary += f" **{len(fixed_actions)}** repair(s) applied."
            else:
                summary += " run with `--fix` to apply repairs."
            f = discord.File(io.BytesIO(full_report.encode("utf-8")), filename="socialaudit.txt")
            await ctx.send(content=summary, file=f)


async def setup(bot: commands.Bot):
    await bot.add_cog(Social(bot))
