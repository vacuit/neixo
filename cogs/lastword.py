"""
cogs/lastword.py — Last Word chain game
"""

import asyncio
import io
import logging
import random
import re
import string
import time
from pathlib import Path

import aiohttp
import discord
from discord.ext import commands
from PIL import Image, ImageDraw

from discord import ui
from utils import CREATOR_ID, DATA_DIR, get_embed_color, help_meta, is_creator, load_json, save_json
from word_index import get_word_index

try:
    import neixo_fast as _neixo_fast
except ImportError:
    _neixo_fast = None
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

COG_META = {
    "category": "minigames",
    "label": "Mini-Games",
    "desc": "Word-chain survival — last letter becomes next first, timer ticks, last standing wins.",
}

CHECK = "<:pinklotus:1263556545686405170>"
FAIL = "<:redlotus:1263556248310386800>"

WORDS_PATH = Path(__file__).parent.parent / "assets/words_en.txt"
STATS_FILE = f"{DATA_DIR}/lwstats.json"

# ── helpers ──

def _clean_word(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.strip().lower())


def _status_layout(text: str, guild_id: int | None = None) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(panel(guild_id, ui.TextDisplay(text)))
    return view


async def _safe_send(channel, content: str, **kwargs):
    """Send that never raises — game state must advance even if Discord doesn't cooperate."""
    try:
        return await channel.send(content, **kwargs)
    except discord.HTTPException:
        return None


def _lives_str(n: int, total: int = 3) -> str:
    n = max(0, n)
    return "♥ " * n + "♡ " * max(0, total - n)


# placement medal keys & stop configs
MEDAL_KEYS = ["wins", "silver", "bronze"]

GOLD_STOPS = [
    (0.00, (255, 235, 160)),
    (0.35, (226, 174, 56)),
    (0.68, (158, 104, 20)),
    (1.00, (245, 210, 124)),
]

SILVER_STOPS = [
    (0.00, (245, 248, 255)),
    (0.35, (198, 205, 218)),
    (0.68, (138, 145, 160)),
    (1.00, (220, 226, 238)),
]

BRONZE_STOPS = [
    (0.00, (245, 205, 165)),
    (0.35, (200, 138, 85)),
    (0.68, (140, 85, 42)),
    (1.00, (228, 175, 130)),
]


def _create_metallic_gradient(w: int, h: int, stops: list[tuple[float, tuple[int, int, int]]]) -> Image.Image:
    if _neixo_fast is not None and w > 0 and h > 0:
        raw = _neixo_fast.create_metallic_gradient(w, h, stops)
        return Image.frombytes("RGBA", (w, h), raw)
    grad = Image.new("RGBA", (w, h))
    pixels = grad.load()
    for y in range(h):
        for x in range(w):
            t = (x / max(1, w - 1)) * 0.7 + (y / max(1, h - 1)) * 0.3
            t = max(0.0, min(1.0, t))
            for i in range(len(stops) - 1):
                p0, c0 = stops[i]
                p1, c1 = stops[i + 1]
                if p0 <= t <= p1:
                    ratio = (t - p0) / (p1 - p0)
                    r = int(c0[0] + (c1[0] - c0[0]) * ratio)
                    g = int(c0[1] + (c1[1] - c0[1]) * ratio)
                    b = int(c0[2] + (c1[2] - c0[2]) * ratio)
                    pixels[x, y] = (r, g, b, 255)
                    break
    return grad


def _draw_gradient_rounded_rect(base_img: Image.Image, box: list[int], radius: int, grad_img: Image.Image):
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    if bw <= 0 or bh <= 0:
        return
    cropped_grad = grad_img.resize((bw, bh), Image.Resampling.BILINEAR)
    mask = Image.new("L", (bw, bh), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, bw, bh], radius=radius, fill=255)
    cropped_grad.putalpha(mask)
    base_img.paste(cropped_grad, (x1, y1), cropped_grad)


def _draw_gradient_rounded_outline(base_img: Image.Image, box: list[int], radius: int, width: int, grad_img: Image.Image):
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    if bw <= 0 or bh <= 0:
        return
    cropped_grad = grad_img.resize((bw, bh), Image.Resampling.BILINEAR)
    mask = Image.new("L", (bw, bh), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, bw, bh], radius=radius, outline=255, width=width)
    cropped_grad.putalpha(mask)
    base_img.paste(cropped_grad, (x1, y1), cropped_grad)


def _draw_corner_ornament(draw_obj, x: int, y: int, dx: int, dy: int, length: int = 14, dot_off: int = 7, line_alpha: int = 75, dot_alpha: int = 140):
    draw_obj.line([(x, y), (x + dx * length, y)], fill=(255, 255, 255, line_alpha), width=1)
    draw_obj.line([(x, y), (x, y + dy * length)], fill=(255, 255, 255, line_alpha), width=1)
    px, py = x + dx * dot_off, y + dy * dot_off
    draw_obj.polygon([(px, py - 2), (px + 2, py), (px, py + 2), (px - 2, py)], fill=(255, 255, 255, dot_alpha))


def _truncate_text(font, text: str, max_width: int) -> str:
    if font.getlength(text) <= max_width:
        return text
    ell = "..."
    ell_w = font.getlength(ell)
    if ell_w >= max_width:
        return text[:1] if text else ""
    for i in range(len(text) - 1, 0, -1):
        sub = text[:i]
        if font.getlength(sub) + ell_w <= max_width:
            return sub + ell
    return (text[:1] if text else "") + ell


def _render_result_card(
    backdrop_bytes: bytes | None,
    guild_name: str,
    duration_s: int,
    total_words: int,
    longest_word: str,
    best_streak: int,
    rows: list[dict],
) -> io.BytesIO:
    """Digest-style result card with metallic gradients, winner hero spotlight, and standings."""
    from cogs.serverstats import _circle_avatar, _load_font, _make_glass_backdrop

    W = 920
    winner = rows[0] if rows else None
    runners = rows[1:] if len(rows) > 1 else []

    header_h = 135
    stats_bar_h = 80
    winner_card_h = 145 if winner else 0
    runner_row_h = 62
    runners_block_h = (len(runners) * runner_row_h + 38) if runners else 0
    footer_h = 55

    H = header_h + stats_bar_h + (winner_card_h + 20 if winner else 0) + runners_block_h + footer_h + 25
    H = max(700, H)

    # 1. Frosted Glass Backdrop
    bg_source = backdrop_bytes or (winner.get("avatar_bytes") if winner else None)
    bg = _make_glass_backdrop(bg_source, W, H, dark_tint=0.58, blur_radius=32)

    # 2. Main Outer Card Container matching bot transparency levels
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 32
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=26, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=26, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)

    _draw_corner_ornament(cd, pad + 14, pad + 14, 1, 1, length=12, dot_off=6, line_alpha=75, dot_alpha=140)
    _draw_corner_ornament(cd, W - pad - 14, pad + 14, -1, 1, length=12, dot_off=6, line_alpha=75, dot_alpha=140)
    _draw_corner_ornament(cd, pad + 14, H - pad - 14, 1, -1, length=12, dot_off=6, line_alpha=75, dot_alpha=140)
    _draw_corner_ornament(cd, W - pad - 14, H - pad - 14, -1, -1, length=12, dot_off=6, line_alpha=75, dot_alpha=140)

    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    gold_grad = _create_metallic_gradient(240, 160, GOLD_STOPS)
    silver_grad = _create_metallic_gradient(160, 80, SILVER_STOPS)
    bronze_grad = _create_metallic_gradient(160, 80, BRONZE_STOPS)

    title_font = _load_font(34, bold=True)
    sub_font = _load_font(18, bold=False)
    name_font = _load_font(24, bold=True)
    runner_name_font = _load_font(20, bold=True)
    stat_val_font = _load_font(20, bold=True)
    stat_lbl_font = _load_font(13, bold=False)
    badge_font = _load_font(13, bold=True)
    small_font = _load_font(16, bold=False)
    small_bold = _load_font(16, bold=True)

    # ── Header ──
    tag_text = "LAST WORD · MATCH SUMMARY"
    tag_w = int(badge_font.getlength(tag_text))
    tag_x, tag_y = pad + 28, pad + 24
    draw.rounded_rectangle([tag_x, tag_y, tag_x + tag_w + 20, tag_y + 26], radius=13, fill=(12, 15, 22, 235), outline=(255, 255, 255, 45), width=1)
    badge_font.draw(draw, (tag_x + 10, tag_y + 5), tag_text, fill=(240, 245, 255, 255))

    title_font.draw(draw, (pad + 28, tag_y + 34), "game summary", fill=(255, 255, 255, 255))
    m, s = divmod(max(0, duration_s), 60)
    dur_str = f"{m}m {s:02d}s" if m else f"{s}s"
    sub_text = f"{guild_name} · {dur_str} · {len(rows)} players"
    sub_font.draw(draw, (pad + 28, tag_y + 76), sub_text, fill=(175, 180, 195, 210))

    div_y = pad + 130
    draw.line([(pad + 28, div_y), (W - pad - 28, div_y)], fill=(255, 255, 255, 30), width=1)

    # ── Quick Match Stats Bar (3 glass tiles) ──
    sb_y = div_y + 16
    lw_disp = f'"{longest_word}"' if longest_word else "—"
    stat_cols = [
        ("WORDS PLAYED", f"{total_words:,}"),
        ("LONGEST WORD", lw_disp),
        ("BEST CHAIN", f"{best_streak} in a row"),
    ]
    card_w = (W - (pad * 2) - 56 - 24) // 3
    for idx, (lbl, val) in enumerate(stat_cols):
        cx = pad + 28 + idx * (card_w + 12)
        draw.rounded_rectangle([cx, sb_y, cx + card_w, sb_y + 58], radius=14, fill=(12, 16, 24, 230), outline=(255, 255, 255, 35), width=1)
        stat_lbl_font.draw(draw, (cx + 14, sb_y + 9), lbl, fill=(160, 165, 178, 190))
        val_str = _truncate_text(stat_val_font, val, card_w - 28)
        stat_val_font.draw(draw, (cx + 14, sb_y + 28), val_str, fill=(245, 248, 255, 250))

    curr_y = sb_y + 76

    # ── Winner Spotlight Hero Card (Metallic Gold Accent) ──
    if winner:
        w_box_h = 132
        draw.rounded_rectangle([pad + 28, curr_y, W - pad - 28, curr_y + w_box_h], radius=20, fill=(14, 16, 22, 240))
        _draw_gradient_rounded_outline(bg, [pad + 28, curr_y, W - pad - 28, curr_y + w_box_h], radius=20, width=2, grad_img=gold_grad)

        av_size = 90
        av_x = pad + 48
        av_y = curr_y + (w_box_h - av_size) // 2
        winner_bytes = winner.get("avatar_bytes")
        if winner_bytes:
            try:
                c_av = _circle_avatar(winner_bytes, av_size)
                bg.paste(c_av, (av_x, av_y), c_av)
            except Exception:
                pass
        else:
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], fill=(30, 35, 45, 255))

        # Gold gradient avatar halo
        ring_mask = Image.new("L", (av_size + 8, av_size + 8), 0)
        rmd = ImageDraw.Draw(ring_mask)
        rmd.ellipse([0, 0, av_size + 8, av_size + 8], outline=255, width=2)
        ring_crop = gold_grad.resize((av_size + 8, av_size + 8))
        ring_crop.putalpha(ring_mask)
        bg.paste(ring_crop, (av_x - 4, av_y - 4), ring_crop)

        # 1ST Badge
        badge_box = [av_x + av_size - 32, av_y + av_size - 18, av_x + av_size + 14, av_y + av_size + 6]
        _draw_gradient_rounded_rect(bg, badge_box, radius=6, grad_img=gold_grad)
        badge_font.draw(draw, (badge_box[0] + 7, badge_box[1] + 3), "★ 1ST", fill=(16, 18, 24, 255))

        wx = av_x + av_size + 28
        name_font.draw(draw, (wx, curr_y + 18), winner["name"], fill=(255, 255, 255, 255))
        
        statline = winner.get("statline", "")
        small_font.draw(draw, (wx, curr_y + 52), statline, fill=(205, 210, 222, 230))

        cx = wx
        chips = winner.get("chips", [])
        for label, is_gold in chips:
            tw = int(badge_font.getlength(label))
            chip_box = [cx, curr_y + 84, cx + tw + 22, curr_y + 112]
            if is_gold:
                _draw_gradient_rounded_rect(bg, chip_box, radius=14, grad_img=gold_grad)
                badge_font.draw(draw, (cx + 11, curr_y + 90), label, fill=(16, 18, 24, 255))
            else:
                draw.rounded_rectangle(chip_box, radius=14, fill=(18, 22, 32, 235), outline=(255, 255, 255, 45), width=1)
                badge_font.draw(draw, (cx + 11, curr_y + 90), label, fill=(240, 245, 255, 255))
            cx += tw + 30

        curr_y += w_box_h + 20

    # ── Runners-Up Standings ──
    if runners:
        small_bold.draw(draw, (pad + 30, curr_y), "STANDINGS & PLACEMENTS", fill=(160, 165, 180, 190))
        curr_y += 26

        for r in runners:
            place = r["place"]
            row_y = curr_y
            draw.rounded_rectangle([pad + 28, row_y, W - pad - 28, row_y + 54], radius=14, fill=(12, 15, 22, 215), outline=(255, 255, 255, 25), width=1)

            rx = pad + 42
            if place == 1:
                rank_lbl = "2ND"
                rw = int(badge_font.getlength(rank_lbl)) + 18
                _draw_gradient_rounded_rect(bg, [rx, row_y + 13, rx + rw, row_y + 41], radius=8, grad_img=silver_grad)
                badge_font.draw(draw, (rx + 9, row_y + 18), rank_lbl, fill=(16, 18, 24, 255))
            elif place == 2:
                rank_lbl = "3RD"
                rw = int(badge_font.getlength(rank_lbl)) + 18
                _draw_gradient_rounded_rect(bg, [rx, row_y + 13, rx + rw, row_y + 41], radius=8, grad_img=bronze_grad)
                badge_font.draw(draw, (rx + 9, row_y + 18), rank_lbl, fill=(16, 18, 24, 255))
            else:
                rank_lbl = f"#{place + 1}"
                rw = int(badge_font.getlength(rank_lbl)) + 16
                draw.rounded_rectangle([rx, row_y + 13, rx + rw, row_y + 41], radius=8, fill=(20, 24, 34, 235), outline=(255, 255, 255, 35), width=1)
                badge_font.draw(draw, (rx + 8, row_y + 18), rank_lbl, fill=(195, 200, 215, 240))

            av_x = rx + rw + 14
            av_sz = 34
            av_y = row_y + 10
            r_bytes = r.get("avatar_bytes")
            if r_bytes:
                try:
                    c_av = _circle_avatar(r_bytes, av_sz)
                    bg.paste(c_av, (av_x, av_y), c_av)
                    if place == 1:
                        _draw_gradient_rounded_outline(bg, [av_x, av_y, av_x + av_sz, av_y + av_sz], radius=av_sz // 2, width=1, grad_img=silver_grad)
                    elif place == 2:
                        _draw_gradient_rounded_outline(bg, [av_x, av_y, av_x + av_sz, av_y + av_sz], radius=av_sz // 2, width=1, grad_img=bronze_grad)
                    else:
                        draw.ellipse([av_x, av_y, av_x + av_sz, av_y + av_sz], outline=(255, 255, 255, 50), width=1)
                except Exception:
                    pass
                name_x = av_x + av_sz + 14
            else:
                name_x = av_x

            runner_name_font.draw(draw, (name_x, row_y + 16), r["name"], fill=(245, 248, 255, 250))

            r_stats = r.get("statline", "")
            if r_stats:
                rw_stats = int(small_font.getlength(r_stats))
                small_font.draw(draw, (W - pad - 46 - rw_stats, row_y + 18), r_stats, fill=(185, 190, 205, 230))

            curr_y += runner_row_h

    # ── Footer ──
    foot_y = H - pad - 30
    draw.line([(pad + 28, foot_y), (W - pad - 28, foot_y)], fill=(255, 255, 255, 25), width=1)
    small_font.draw(draw, (pad + 28, foot_y + 9), "last word · match report", fill=(140, 145, 158, 170))
    neixo_w = int(small_font.getlength("neixo"))
    small_font.draw(draw, (W - pad - 28 - neixo_w, foot_y + 9), "neixo", fill=(140, 145, 158, 170))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf


_make_win_card = _render_result_card


class LastWordSession:
    """Session tracker for Last Word games."""

    def __init__(self, channel_id: int = 0, players: list = None, host_id: int = None, guild_id: int = 0):
        self.channel_id = channel_id
        self.guild_id = guild_id
        self.players = list(players or [])
        self.alive = list(players or [])
        self._eliminated_order: list[int] = []
        self.host_id = host_id

    def remove_player(self, uid: int):
        p = next((x for x in self.alive if (getattr(x, "id", None) == uid or x == uid)), None)
        if p is not None or uid in self.alive:
            if p is not None:
                self.alive.remove(p)
            elif uid in self.alive:
                self.alive.remove(uid)
            raw_id = getattr(p, "id", uid)
            if raw_id not in self._eliminated_order:
                self._eliminated_order.append(raw_id)


def _pick_chain_len(words_played: int) -> int:
    """Weighted-random prefix length — trends longer as the chain grows, never pins."""
    if words_played < 6:
        return 1
    r = random.random()
    if words_played < 15:
        return 2 if r < 0.30 else 1
    if words_played < 30:
        return 3 if r < 0.20 else (2 if r < 0.60 else 1)
    return random.choices((1, 2, 3), weights=(25, 45, 30))[0]


# ── Player ──

class Player:
    def __init__(self, user: discord.abc.User):
        self.user = user
        self.name = user.display_name
        self.id = user.id
        self.lifes = 3
        self.total_lives = 3
        self.strikes = 3
        self.penalty = 0
        self.passes = 1
        self.words = 0
        self.best_streak = 0
        self.longest_word = ""

    async def remove_life(self, channel: discord.TextChannel) -> bool:
        self.lifes -= 1
        if self.lifes <= 0:
            await _safe_send(channel, f"-# **{self.name}** is out")
            return True
        await _safe_send(channel, f"-# **{self.name}** lost a life · {_lives_str(self.lifes, self.total_lives)}")
        return False

    async def add_penalty(self, channel: discord.TextChannel) -> bool:
        self.penalty += 1
        if self.penalty >= self.strikes:
            self.penalty = 0
            return await self.remove_life(channel)
        return False


# ── Views ──

class LobbyView(ui.LayoutView):
    def __init__(self, cog, channel: discord.TextChannel):
        super().__init__(timeout=90)
        self.cog = cog
        self.channel = channel
        self.guild_id = channel.guild.id if getattr(channel, "guild", None) else 0
        # host config defaults
        self.lives = 3
        self.strikes = 3
        self.timer = 30
        self.passes = 1
        self._init_components()
        self.rebuild()

    def _init_components(self):
        self.lives_select = discord.ui.Select(
            placeholder="lives",
            options=[
                discord.SelectOption(label="1 life", value="1"),
                discord.SelectOption(label="2 lives", value="2"),
                discord.SelectOption(label="3 lives", value="3", default=True),
                discord.SelectOption(label="5 lives", value="5"),
            ],
        )
        self.lives_select.callback = self.lives_sel

        self.strikes_select = discord.ui.Select(
            placeholder="strikes per life",
            options=[
                discord.SelectOption(label="2 strikes", value="2"),
                discord.SelectOption(label="3 strikes", value="3", default=True),
                discord.SelectOption(label="4 strikes", value="4"),
            ],
        )
        self.strikes_select.callback = self.strikes_sel

        self.timer_select = discord.ui.Select(
            placeholder="timer",
            options=[
                discord.SelectOption(label="15s", value="15"),
                discord.SelectOption(label="30s", value="30", default=True),
                discord.SelectOption(label="45s", value="45"),
                discord.SelectOption(label="60s", value="60"),
            ],
        )
        self.timer_select.callback = self.timer_sel

        self.join_button = discord.ui.Button(label="join", style=discord.ButtonStyle.secondary)
        self.leave_button = discord.ui.Button(label="leave", style=discord.ButtonStyle.secondary)
        self.start_button = discord.ui.Button(label="start", style=discord.ButtonStyle.success)
        self.cancel_button = discord.ui.Button(label="cancel", style=discord.ButtonStyle.danger)

        self.join_button.callback = self.join_btn
        self.leave_button.callback = self.leave_btn
        self.start_button.callback = self.start_btn
        self.cancel_button.callback = self.cancel_btn

    def _make_embed(self):
        count = len(self.cog._lobby_players.get(self.channel.id, []))
        host_id = self.cog._lobby_host.get(self.channel.id)
        names = " · ".join(p.name for p in self.cog._lobby_players.get(self.channel.id, [])) or "—"
        desc = (
            f"**host**: <@{host_id}>\n"
            f"**players** ({count}/10): {names}\n"
            f"**rules**: {self.lives} {'life' if self.lives == 1 else 'lives'} · {self.strikes} strikes · {self.timer}s timer"
        )
        embed = discord.Embed(title="last word — lobby", description=desc, color=get_embed_color(self.guild_id) or 0x000000)
        host_user = self.cog.bot.get_user(host_id)
        if host_user:
            icon_url = host_user.display_avatar.url if hasattr(host_user, "display_avatar") else (host_user.avatar.url if host_user.avatar else None)
            embed.set_footer(text=f"hosted by {host_user.display_name} · auto-starts in 90s", icon_url=icon_url)
        else:
            embed.set_footer(text="auto-starts in 90s")
        return embed

    def rebuild(self) -> None:
        self.clear_items()
        count = len(self.cog._lobby_players.get(self.channel.id, []))
        host_id = self.cog._lobby_host.get(self.channel.id)
        names = " · ".join(p.name for p in self.cog._lobby_players.get(self.channel.id, [])) or "—"
        desc = (
            f"**host**: <@{host_id}>\n"
            f"**players** ({count}/10): {names}\n"
            f"**rules**: {self.lives} {'life' if self.lives == 1 else 'lives'} · {self.strikes} strikes · {self.timer}s timer"
        )
        self.add_item(
            panel(
                self.guild_id,
                title_row("**last word — lobby**"),
                sep(),
                ui.TextDisplay(desc + "\n-# auto-starts in 90s"),
                sep(),
                ui.ActionRow(self.lives_select),
                ui.ActionRow(self.strikes_select),
                ui.ActionRow(self.timer_select),
                ui.ActionRow(self.join_button, self.leave_button, self.start_button, self.cancel_button),
            )
        )

    async def on_timeout(self):
        cid = self.channel.id
        players = self.cog._lobby_players.pop(cid, [])
        host = self.cog._lobby_host.pop(cid, None)
        msg = self.cog._lobby_msg.pop(cid, None)
        self.cog._lobbies.pop(cid, None)
        if len(players) >= 2:
            await self.cog._start_from_lobby(cid, players=players, host_id=host, view=self, msg=msg)
            return
        if msg:
            try:
                await msg.edit(view=_status_layout("-# lobby expired — not enough players.", self.guild_id))
            except Exception:
                pass

    async def lives_sel(self, interaction: discord.Interaction):
        select = self.lives_select
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("-# host only.", ephemeral=True)
            return
        self.lives = int(select.values[0])
        for opt in select.options:
            opt.default = (opt.value == select.values[0])
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def strikes_sel(self, interaction: discord.Interaction):
        select = self.strikes_select
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("-# host only.", ephemeral=True)
            return
        self.strikes = int(select.values[0])
        for opt in select.options:
            opt.default = (opt.value == select.values[0])
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def timer_sel(self, interaction: discord.Interaction):
        select = self.timer_select
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("-# host only.", ephemeral=True)
            return
        self.timer = int(select.values[0])
        for opt in select.options:
            opt.default = (opt.value == select.values[0])
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def join_btn(self, interaction: discord.Interaction):
        cid = self.channel.id
        players = self.cog._lobby_players.setdefault(cid, [])
        if any(p.id == interaction.user.id for p in players):
            await interaction.response.send_message("-# already in.", ephemeral=True)
            return
        if len(players) >= 10:
            await interaction.response.send_message("-# lobby full.", ephemeral=True)
            return
        players.append(Player(interaction.user))
        await interaction.response.send_message("-# joined.", ephemeral=True)
        try:
            await self.cog._update_lobby_embed(cid)
        except Exception:
            pass

    async def leave_btn(self, interaction: discord.Interaction):
        cid = self.channel.id
        players = self.cog._lobby_players.get(cid, [])
        found = [p for p in players if p.id == interaction.user.id]
        if not found:
            await interaction.response.send_message("-# you are not in this lobby.", ephemeral=True)
            return
        if interaction.user.id == self.cog._lobby_host.get(cid):
            await interaction.response.send_message("-# host cannot leave — use cancel instead.", ephemeral=True)
            return
        for p in found:
            players.remove(p)
        await interaction.response.send_message("-# left lobby.", ephemeral=True)
        try:
            await self.cog._update_lobby_embed(cid)
        except Exception:
            pass

    async def start_btn(self, interaction: discord.Interaction):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("-# host only.", ephemeral=True)
            return
        cid = self.channel.id
        players = self.cog._lobby_players.pop(cid, [])
        if len(players) < 2:
            self.cog._lobby_players[cid] = players
            await interaction.response.send_message("-# need 2+ players.", ephemeral=True)
            return
        await interaction.response.defer()
        self.stop()
        await self.cog._start_from_lobby(
            cid,
            players=players,
            host_id=self.cog._lobby_host.pop(cid, None),
            view=self,
            msg=self.cog._lobby_msg.pop(cid, None),
        )

    async def cancel_btn(self, interaction: discord.Interaction):
        if interaction.user.id != self.cog._lobby_host.get(self.channel.id):
            await interaction.response.send_message("-# host only.", ephemeral=True)
            return
        cid = self.channel.id
        self.cog._lobbies.pop(cid, None)
        self.cog._lobby_players.pop(cid, None)
        self.cog._lobby_host.pop(cid, None)
        self.cog._lobby_msg.pop(cid, None)
        await interaction.response.edit_message(view=_status_layout("-# canceled.", self.guild_id))
        self.stop()


class LetterSelectView(OwnedLayoutView):
    def __init__(self, options: list[str], author_id: int, guild_id: int | None = None):
        self.options = options
        self.selected_letter: str | None = None
        self.guild_id = guild_id
        self.prompt_text = "choose the next starting letter:"
        self.buttons: list[discord.ui.Button] = []
        super().__init__(author_id=author_id, timeout=15)
        self._init_buttons()
        self.rebuild()

    def _init_buttons(self):
        self.buttons = []
        for letter in self.options:
            btn = discord.ui.Button(label=letter, style=discord.ButtonStyle.secondary, custom_id=f"letter_{letter}")
            btn.callback = self._make_cb(letter)
            self.buttons.append(btn)

    def rebuild(self) -> None:
        self.clear_items()
        content = f"-# picked **{self.selected_letter}**" if self.selected_letter else self.prompt_text
        self.add_item(
            panel(
                self.guild_id,
                title_row("**letter select**"),
                sep(),
                ui.TextDisplay(content),
                sep(),
                ui.ActionRow(*self.buttons),
            )
        )

    def _make_cb(self, letter: str):
        async def cb(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                await interaction.response.send_message("-# not your choice.", ephemeral=True)
                return
            self.selected_letter = letter
            self.disable_all()
            self.rebuild()
            await interaction.response.edit_message(view=self)
            self.stop()
        return cb


# ── Cog ──

class LastWord(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # channel_id -> GameState
        self._games: dict[int, dict] = {}
        # lobby state
        self._lobbies: dict[int, LobbyView] = {}
        self._lobby_players: dict[int, list[Player]] = {}
        self._lobby_host: dict[int, int] = {}
        self._lobby_msg: dict[int, discord.Message] = {}
        self._starting: set[int] = set()
        self._votekicks: dict[int, dict] = {}
        self.word_index = None
        self.word_set: set[str] | None = None
        self.prefix_map: dict[str, list[str]] | None = None

    async def _ensure_word_index(self) -> None:
        if self.word_index is None:
            self.word_index = await get_word_index(WORDS_PATH)
            if self.word_index:
                log.info("lastword dictionary: %d words (shared)", len(self.word_index))

    async def cog_load(self):
        await self._ensure_word_index()

    def _word_exists(self, word: str) -> bool:
        if self.word_set is not None:
            return word in self.word_set
        if self.word_index is not None:
            return word in self.word_index
        return False

    def _viable_single_letters(self, *, uppercase: bool = False) -> list[str]:
        if self.prefix_map is not None:
            letters = string.ascii_uppercase if uppercase else string.ascii_lowercase
            return [c for c in letters if len(self.prefix_map.get(c.lower(), [])) >= 50]
        if self.word_set is not None:
            letters = string.ascii_uppercase if uppercase else string.ascii_lowercase
            return [
                c for c in letters
                if sum(1 for w in self.word_set if len(w) >= 3 and w.startswith(c.lower())) >= 50
            ]
        if self.word_index is not None:
            return self.word_index.viable_single_prefixes(min_words=50, min_len=3, uppercase=uppercase)
        return []

    def _count_prefix_avail(self, prefix: str, used_words: set[str], exclude_word: str | None = None, *, limit: int | None = None) -> int:
        if self.prefix_map is not None:
            matches = self.prefix_map.get(prefix, [])
            if exclude_word is None:
                return sum(1 for w in matches if len(w) >= 3 and w not in used_words)
            return sum(1 for w in matches if len(w) >= 3 and w not in used_words and w != exclude_word)
        if self.word_set is not None:
            return sum(
                1 for w in self.word_set
                if len(w) >= 3 and w.startswith(prefix) and w not in used_words and w != exclude_word
            )
        if self.word_index is not None:
            excl = set(used_words)
            if exclude_word:
                excl.add(exclude_word)
            return self.word_index.count_prefix_available(prefix, min_len=3, exclude=excl, limit=limit)
        return 0

    async def cog_unload(self):
        """Kill every timer + view so a cog reload can't leave ghost games."""
        for g in list(self._games.values()):
            if g.get("timer_task"):
                g["timer_task"].cancel()
        self._games.clear()
        for v in list(self._lobbies.values()):
            v.stop()
        self._lobbies.clear()
        self._lobby_players.clear()
        self._lobby_host.clear()
        self._lobby_msg.clear()
        self._starting.clear()
        self._votekicks.clear()


    # ── helpers ──

    def _get_game(self, channel_id: int) -> dict | None:
        return self._games.get(channel_id)

    async def _update_lobby_embed(self, channel_id: int):
        view = self._lobbies.get(channel_id)
        msg = self._lobby_msg.get(channel_id)
        if view and msg:
            view.rebuild()
            try:
                await msg.edit(view=view)
            except Exception:
                pass

    async def _start_from_lobby(self, channel_id: int, *, players, host_id, view, msg=None):
        if channel_id in self._starting:
            return  # timeout + Start button raced — whoever got here first wins
        self._starting.add(channel_id)
        try:
            if view:
                view.stop()
            self._lobbies.pop(channel_id, None)
            self._lobby_players.pop(channel_id, None)
            self._lobby_host.pop(channel_id, None)
            self._lobby_msg.pop(channel_id, None)
            if len(players) < 2:
                ch = self.bot.get_channel(channel_id)
                if ch:
                    await _safe_send(ch, "-# Not enough players.")
                return

            # apply lobby config to players
            lives = view.lives if view else 3
            for p in players:
                p.lifes = lives
                p.total_lives = lives
                p.strikes = view.strikes if view else 3
                p.passes = view.passes if view else 1
            ch = self.bot.get_channel(channel_id)
            if not ch:
                return
            # disable lobby view
            if msg:
                try:
                    await msg.edit(view=_status_layout("-# game starting...", ch.guild.id if getattr(ch, "guild", None) else None))
                except Exception:
                    pass
            await self._ensure_word_index()
            # host picks the starting letter (falls back to random on timeout)
            chooser = next((p for p in players if p.id == host_id), players[0])
            letter = await self._get_first_letter(ch, chooser.id)
            if not letter:
                viable = self._viable_single_letters(uppercase=False)
                letter = random.choice(viable) if viable else "s"
                await _safe_send(ch, f"-# no pick — rolled **{letter.upper()}**")
            session = LastWordSession(
                channel_id=channel_id,
                players=players,
                host_id=host_id,
                guild_id=ch.guild.id if getattr(ch, "guild", None) else 0,
            )
            self._games[channel_id] = {
                "session": session,
                "players": players,
                "all_players": list(players),
                "order": {i: p for i, p in enumerate(players)},
                "idx": 0,
                "letter": letter.lower(),
                "used": set(),
                "last_word": None,
                "timer_task": None,
                "timer": view.timer if view else 30,
                "total_lives": lives,
                "host_id": host_id,
                "turn_id": 0,
                "picking": False,
                "elims": 0,
                "words_played": 0,
                "start_ts": time.time(),
                "clean_streak": 0,
                "best_streak": 0,
                "longest_word": "",
            }
            g = self._games[channel_id]
            g["current"] = g["order"][0]
            await self._update_board(channel_id)
            self._reset_timer(channel_id)
        finally:
            self._starting.discard(channel_id)

    def _pick_smart_prefix(self, word: str, words_played: int, used_words: set[str]) -> tuple[str, int]:
        """
        Intelligently selects the next starting prefix from the submitted word.
        Calibrated to guarantee that enough valid, playable words exist (>=8 for 3-letter, >=15 for 2-letter).
        Falls back to shorter suffixes (3 -> 2 -> 1) if an ending is impossible or too narrow.
        """
        target_len = _pick_chain_len(words_played)
        candidate_lens = [3, 2, 1] if target_len == 3 else ([2, 1] if target_len == 2 else [1])
        min_thresholds = {3: 8, 2: 15, 1: 5}

        for clen in candidate_lens:
            if len(word) >= clen:
                cand = word[-clen:]
                thresh = min_thresholds.get(clen, 5)
                avail = self._count_prefix_avail(cand, used_words, word, limit=thresh)
                if avail >= thresh:
                    return cand, clen

        # If strict threshold failed, check 1-letter suffix with at least 1 word
        if len(word) >= 1:
            cand = word[-1]
            if self._count_prefix_avail(cand, used_words, word, limit=1) >= 1:
                return cand, 1

        # Fallback to popular letter with 50+ words
        viable = self._viable_single_letters(uppercase=False)
        fallback = random.choice(viable) if viable else "s"
        return fallback, 1

    async def _get_first_letter(self, ctx, author_id: int) -> str | None:
        viable = self._viable_single_letters(uppercase=True)
        opts = random.sample(viable if len(viable) >= 3 else list(string.ascii_uppercase), 3)
        view = LetterSelectView(options=opts, author_id=author_id, guild_id=ctx.guild.id if ctx.guild else None)
        try:
            m = await send_panel(ctx, view)
        except Exception:
            return None
        await view.wait()
        if view.selected_letter is None:
            view.disable_all()
            try:
                await m.edit(view=_status_layout("-# no pick", view.guild_id))
            except Exception:
                pass
            return None
        return view.selected_letter

    def _validate(self, channel_id: int, word: str) -> tuple[bool, str]:
        clean = _clean_word(word)
        if not clean:
            return False, "empty"
        g = self._games.get(channel_id)
        if not g:
            return False, "no game"
        if len(clean) < 3:
            return False, "too short (min 3)"
        if clean in g["used"]:
            return False, "already used"
        if not clean.startswith(g["letter"]):
            return False, f"must start with {g['letter'].upper()}"
        if not self._word_exists(clean):
            return False, "not in dictionary — try `.lwcheck {}`".format(clean)
        return True, ""

    def _next_player(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        g["idx"] = (g["idx"] + 1) % len(g["order"])
        g["current"] = g["order"][g["idx"]]

    def _reset_timer(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        task = g.get("timer_task")
        if task and task is not asyncio.current_task():
            task.cancel()
        # generation token: any stale timer that already woke from sleep is a no-op
        g["turn_id"] = g.get("turn_id", 0) + 1
        my_turn = g["turn_id"]
        # sudden death: halve timer when 2 remain (only after a real elimination)
        secs = g["timer"] // 2 if len(g["order"]) == 2 and g.get("elims", 0) > 0 else g["timer"]
        g["timer_task"] = asyncio.create_task(self._timer_expired(channel_id, secs, my_turn))

    async def _timer_expired(self, channel_id: int, secs: int, my_turn: int):
        try:
            await asyncio.sleep(secs)
        except asyncio.CancelledError:
            return
        g = self._games.get(channel_id)
        # token check catches the last-second race: if a word arrived while this
        # task was waking up, turn_id already moved on and this timer is void
        if not g or g.get("turn_id") != my_turn or g.get("picking"):
            return
        ch = self.bot.get_channel(channel_id)
        if not ch:
            self._games.pop(channel_id, None)
            return
        # free the slot BEFORE awaits — _letter_pick must not cancel a running task
        g["timer_task"] = None
        player = g["current"]
        g["turn_id"] += 1  # invalidate ourselves before any await
        await _safe_send(ch, f"-# time's up {player.user.mention}")
        # a word may have landed while we were sending — re-verify
        g = self._games.get(channel_id)
        if not g or g.get("turn_id") != my_turn + 1:
            return
        eliminated = await player.remove_life(ch)
        g = self._games.get(channel_id)
        if not g or g.get("turn_id") != my_turn + 1:
            return
        if eliminated:
            await self._eliminate(channel_id, player, ch)
            if channel_id not in self._games:
                return
            await self._update_board(channel_id)
            self._reset_timer(channel_id)
            return
        # life lost: the loser picks the next letter
        await self._letter_pick(channel_id, player)

    async def _letter_pick(self, channel_id: int, player: Player):
        """After losing a life, the loser picks the next starting letter."""
        g = self._games.get(channel_id)
        if not g:
            return
        g["picking"] = True
        task = g.get("timer_task")
        if task and task is not asyncio.current_task():
            task.cancel()
        g["timer_task"] = None
        try:
            ch = self.bot.get_channel(channel_id)
            letter = await self._get_first_letter(ch, player.id)
            g = self._games.get(channel_id)
            if not g:
                return
            if letter:
                g["letter"] = letter.lower()
                g["chain_len"] = 1
                g["last_word"] = None  # board shows fresh letter, not stale word
            self._next_player(channel_id)
            await self._update_board(channel_id)
        finally:
            g = self._games.get(channel_id)
            if g:
                g["picking"] = False
            self._reset_timer(channel_id)

    async def _eliminate(self, channel_id: int, player: Player, ch: discord.TextChannel):
        g = self._games.get(channel_id)
        if not g or player not in g.get("players", []):
            return
        pos = g["players"].index(player)
        session = g.get("session")
        if session:
            session.remove_player(player.id)
        g["elims"] = g.get("elims", 0) + 1
        if player not in g.setdefault("fallen", []):
            g["fallen"].append(player)
        g["players"].remove(player)
        if len(g["players"]) <= 1:
            if len(g["players"]) == 1:
                self._save_stats(g)
                await self._send_result_card(ch, g)
            else:
                await _safe_send(ch, "-# game over — no one remains.")
            task = g.get("timer_task")
            if task and task is not asyncio.current_task():
                task.cancel()
            g["timer_task"] = None
            self._games.pop(channel_id, None)
            self._lobbies.pop(channel_id, None)
            self._lobby_players.pop(channel_id, None)
            self._lobby_host.pop(channel_id, None)
            self._lobby_msg.pop(channel_id, None)
            self._starting.discard(channel_id)
            self._votekicks.pop(channel_id, None)
            return

        if pos < g["idx"]:
            g["idx"] -= 1
        g["order"] = {i: p for i, p in enumerate(g["players"])}
        g["idx"] %= len(g["order"])
        g["current"] = g["order"][g["idx"]]

    def _save_stats(self, g: dict):
        """Persist per-player stats — medals for top 3, games/streaks for everyone."""
        try:
            data = load_json(STATS_FILE) or {}
            for p in g.get("all_players", []):
                uid = str(p.id)
                rec = data.setdefault(
                    uid,
                    {"wins": 0, "silver": 0, "bronze": 0, "games": 0, "best_streak": 0, "longest_word": ""},
                )
                rec.setdefault("silver", 0)
                rec.setdefault("bronze", 0)
                rec["games"] = rec.get("games", 0) + 1
                rec["best_streak"] = max(rec.get("best_streak", 0), p.best_streak)
                if len(getattr(p, "longest_word", "")) > len(rec.get("longest_word", "")):
                    rec["longest_word"] = p.longest_word
            # finish order: winner first, then last-eliminated is 2nd, etc.
            placements = list(g.get("players", [])) + list(reversed(g.get("fallen", [])))
            for place, p in enumerate(placements[:3]):
                wid = str(p.id)
                data.setdefault(
                    wid, {"wins": 0, "silver": 0, "bronze": 0, "games": 0, "best_streak": 0, "longest_word": ""}
                )
                data[wid][MEDAL_KEYS[place]] = data[wid].get(MEDAL_KEYS[place], 0) + 1
            save_json(STATS_FILE, data)
        except Exception:
            log.exception("failed to save lw stats")

    async def _send_result_card(self, ch: discord.TextChannel, g: dict):
        players = g.get("players", [])
        if not players:
            return
        placements = list(players) + list(reversed(g.get("fallen", [])))
        try:
            data = load_json(STATS_FILE) or {}
        except Exception:
            data = {}
        duration = int(time.time() - g["start_ts"])
        total_words = g.get("words_played", 0)
        longest_word = g.get("longest_word", "")
        best_streak = g.get("best_streak", 0)

        # Build basic row structures
        raw_rows = []
        for i, p in enumerate(placements[:10]):
            rec = data.get(str(p.id), {})
            medal_n = {k: rec.get(k, 0) for k in ("wins", "silver", "bronze")}
            if i == 0:
                lives_left = max(0, p.lifes)
                statline = (
                    f"won with {lives_left} {'life' if lives_left == 1 else 'lives'} left"
                    f" · {p.words} words played"
                    f" · now has {medal_n['wins']} wins"
                )
                chips = []
                if p.lifes == p.total_lives:
                    chips.append(("flawless victory", True))
                if p.lifes == 1:
                    chips.append(("clutch win", False))
                if p.longest_word:
                    chips.append((f'longest: "{p.longest_word}"', False))
            else:
                parts = [f"{medal_n['wins']} wins"]
                if medal_n["silver"]:
                    parts.append(f"{medal_n['silver']} silver")
                if medal_n["bronze"]:
                    parts.append(f"{medal_n['bronze']} bronze")
                statline = f"longest \"{p.longest_word or '—'}\" · " + " · ".join(parts)
                chips = []
            raw_rows.append({"player": p, "name": p.name, "place": i, "statline": statline, "chips": chips})

        # Fetch server banner/icon + player avatars concurrently
        backdrop_bytes = None
        guild = getattr(ch, "guild", None)
        backdrop_url = None
        if guild:
            if guild.banner:
                backdrop_url = guild.banner.url
            elif guild.icon:
                backdrop_url = guild.icon.url

        async def _fetch_url(session: aiohttp.ClientSession, url: str | None) -> bytes | None:
            if not url:
                return None
            try:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        return await resp.read()
            except Exception:
                pass
            return None

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as sess:
            fetch_tasks = [_fetch_url(sess, backdrop_url)]
            for r in raw_rows:
                u = r["player"].user
                av_url = u.display_avatar.url if hasattr(u, "display_avatar") else (u.avatar.url if u.avatar else None)
                fetch_tasks.append(_fetch_url(sess, av_url))
            results = await asyncio.gather(*fetch_tasks, return_exceptions=True)

        backdrop_bytes = results[0] if isinstance(results[0], bytes) else None
        rows = []
        for idx, r in enumerate(raw_rows):
            av_b = results[idx + 1] if isinstance(results[idx + 1], bytes) else None
            rows.append({
                "name": r["name"],
                "place": r["place"],
                "statline": r["statline"],
                "chips": r["chips"],
                "avatar_bytes": av_b,
            })

        try:
            buf = await asyncio.to_thread(
                _make_win_card,
                backdrop_bytes,
                guild.name if guild else "last word",
                duration,
                total_words,
                longest_word,
                best_streak,
                rows,
            )
            await ch.send(file=discord.File(fp=buf, filename="results.png"))
        except Exception:
            log.exception("result card failed")

    async def _update_board(self, channel_id: int):
        g = self._games.get(channel_id)
        if not g:
            return
        ch = self.bot.get_channel(channel_id)
        if not ch:
            return
        cur = g["current"]
        last = g.get("last_word")
        need = g["letter"].upper()
        # no delete+resend — every turn sends its own line, chat becomes the chain history
        if last:
            n = min(len(last), len(g["letter"]))
            shown = f'"{"**" if not last[:-n] else last[:-n]}**{last[-n:]}**"' if n else f'"{last}"'
            content = f"-# {cur.user.mention} {shown} → **{need}**"
        else:
            content = f"-# {cur.user.mention} → **{need}**"
        await _safe_send(ch, content, allowed_mentions=discord.AllowedMentions(users=[cur.user]))

    # ── commands ──

    @commands.command(name="lastword", aliases=["lw"])
    @help_meta(
        usage="`.lw`",
        desc="Starts a Last Word lobby — host picks lives/strikes/timer, players join, winner gets a card.",
        section="Mini-Games",
        examples=[".lw"],
        params=[],
    )
    async def lastword(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("-# guild only.")
            return
        if ctx.channel.id in self._games:
            await ctx.send("-# game's already running here")
            return
        if ctx.channel.id in self._lobbies:
            existing_lobby = self._lobbies.get(ctx.channel.id)
            if existing_lobby and not existing_lobby.is_finished():
                await ctx.send("-# lobby's already open here")
                return
            # Stale lobby cleanup
            self._lobbies.pop(ctx.channel.id, None)
            self._lobby_players.pop(ctx.channel.id, None)
            self._lobby_host.pop(ctx.channel.id, None)
            self._lobby_msg.pop(ctx.channel.id, None)

        view = LobbyView(self, ctx.channel)
        self._lobbies[ctx.channel.id] = view
        # host auto-joins — lobby opens at 1/10
        self._lobby_players[ctx.channel.id] = [Player(ctx.author)]
        self._lobby_host[ctx.channel.id] = ctx.author.id
        view.rebuild()
        msg = await send_panel(ctx, view)
        self._lobby_msg[ctx.channel.id] = msg

    @commands.command(name="lwstop")
    @help_meta(
        usage="`.lwstop`",
        desc="Stops the active Last Word game in this channel (host only).",
        section="Mini-Games",
        examples=[".lwstop"],
        params=[],
    )
    async def lwstop(self, ctx: commands.Context):
        g = self._games.get(ctx.channel.id)
        if not g:
            # also allow canceling lobby — host only
            if ctx.channel.id in self._lobbies:
                if self._lobby_host.get(ctx.channel.id) != ctx.author.id and not is_creator(ctx.author.id):
                    await ctx.send("-# host only.")
                    return
                self._lobbies.pop(ctx.channel.id, None)
                self._lobby_players.pop(ctx.channel.id, None)
                self._lobby_host.pop(ctx.channel.id, None)
                self._lobby_msg.pop(ctx.channel.id, None)
                await ctx.send("-# lobby canceled.")
                return
            await ctx.send("-# no game here.")
            return
        # host only (creator backdoor for stuck games)
        if ctx.author.id != g.get("host_id") and not is_creator(ctx.author.id):
            await ctx.send("-# host only.")
            return
        if g.get("timer_task"):
            g["timer_task"].cancel()
        self._games.pop(ctx.channel.id, None)
        await ctx.send("-# game stopped.")

    @commands.command(name="lwcheck")
    @help_meta(
        usage="`.lwcheck <word>`",
        desc="Checks if a word is valid for Last Word (dictionary + length).",
        section="Mini-Games",
        examples=[".lwcheck apple"],
        params=[{"name": "word", "type": "str", "required": True, "desc": "Word to check."}],
    )
    async def lwcheck(self, ctx: commands.Context, *, word: str = ""):
        await self._ensure_word_index()
        w = _clean_word(word)
        if not w:
            await ctx.send("-# give me a word.")
            return
        if len(w) < 3:
            await ctx.send(f"-# {w} — too short (min 3)")
            return
        if self._word_exists(w):
            await ctx.send(f"-# {w} — valid")
        else:
            await ctx.send(f"-# {w} — not in dictionary")

    @commands.command(name="lwstats")
    @help_meta(
        usage="`.lwstats [@user]`",
        desc="Shows Last Word stats — wins, silver, bronze, games, best streak, longest word.",
        section="Mini-Games",
        examples=[".lwstats", ".lwstats @someone"],
        params=[{"name": "user", "type": "user", "required": False, "desc": "User to check."}],
    )
    async def lwstats(self, ctx: commands.Context, user: discord.Member = None):
        target = user or ctx.author
        data = load_json(STATS_FILE) or {}
        rec = data.get(str(target.id))
        if not rec:
            await ctx.send(f"-# no stats for **{target.display_name}** yet.")
            return
        embed = discord.Embed(title=f"{target.display_name} — Last Word", color=get_embed_color(ctx.guild.id) if ctx.guild else 0x000000)
        embed.add_field(name="Wins", value=str(rec.get("wins", 0)))
        embed.add_field(name="Silver", value=str(rec.get("silver", 0)))
        embed.add_field(name="Bronze", value=str(rec.get("bronze", 0)))
        embed.add_field(name="Games", value=str(rec.get("games", 0)))
        embed.add_field(name="Best streak", value=str(rec.get("best_streak", 0)))
        lw = rec.get("longest_word", "")
        if lw:
            embed.add_field(name="Longest word", value=lw)
        await ctx.send(embed=embed)

    @commands.command(name="lwvotekick", aliases=["lwvk", "votekick", "vk"])
    @help_meta(
        usage="`.votekick @player`  ·  `.vk @player`",
        desc="vote to kick an inactive player from an active game",
        section="Mini-Games",
        examples=[".votekick @someone", ".vk @someone"],
        params=[{"name": "player", "type": "member", "required": True, "desc": "The player to vote kick"}],
    )
    async def lwvotekick_cmd(self, ctx: commands.Context, player: discord.Member):
        if ctx.guild is None:
            return await ctx.send("-# servers only.")
        g = self._games.get(ctx.channel.id)
        if not g:
            minigames_cog = self.bot.get_cog("MiniGames")
            if minigames_cog and ctx.channel.id in getattr(minigames_cog, "_games", {}):
                return await minigames_cog.bombvotekick_cmd(ctx, player)
            return await ctx.send("-# no active game here.")
        alive_players = g.get("players", [])
        voter = next((p for p in alive_players if p.id == ctx.author.id), None)
        if not voter:
            return await ctx.send("-# only active players in the game can vote.")
        target = next((p for p in alive_players if p.id == player.id), None)
        if not target:
            return await ctx.send("-# player is not alive in this game.")
        if target.id == ctx.author.id:
            return await ctx.send("-# you can't vote to kick yourself.")

        cid = ctx.channel.id
        now = time.time()
        vk = self._votekicks.get(cid)

        # Clear expired vote-kick (>30s)
        if vk and now - vk.get("start_time", 0) > 30:
            vk = None
            self._votekicks.pop(cid, None)

        # Single active vote per channel
        if vk and vk.get("target_id") != target.id:
            return await ctx.send("-# a votekick is already active for another player.")

        if not vk:
            vk = {
                "target_id": target.id,
                "votes": set(),
                "start_time": now,
            }
            self._votekicks[cid] = vk

        vk["votes"].add(ctx.author.id)
        other_alive = [p for p in alive_players if p.id != target.id]
        needed = (len(other_alive) // 2) + 1
        current_votes = len(vk["votes"])

        if current_votes >= needed:
            self._votekicks.pop(cid, None)
            if target not in g.get("players", []):
                return
            await _safe_send(ctx.channel, f"-# {target.user.mention} was vote-kicked ({current_votes}/{needed} votes).")
            if cid not in self._games or target not in g.get("players", []):
                return
            is_turn = (g.get("current") and g["current"].id == target.id)
            if is_turn:
                g["turn_id"] = g.get("turn_id", 0) + 1
                task = g.get("timer_task")
                if task and task is not asyncio.current_task():
                    task.cancel()
                g["timer_task"] = None
            await self._eliminate(cid, target, ctx.channel)
            if cid in self._games:
                await self._update_board(cid)
                if is_turn:
                    self._reset_timer(cid)
        else:
            await _safe_send(
                ctx.channel,
                f"-# vote to kick {target.user.mention} recorded ({current_votes}/{needed} votes needed, 30s expiry)."
            )

    # ── game input ──

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        g = self._games.get(message.channel.id)
        if not g:
            return
        # commands (dot prefix or bot mention prefix) never count as words
        mention_prefixes = ()
        if self.bot.user:
            mention_prefixes = (f"<@{self.bot.user.id}>", f"<@!{self.bot.user.id}>")
        if message.content.startswith((".", *mention_prefixes)):
            return
        # letter-pick in progress — nobody types words right now
        if g.get("picking"):
            return
        if message.author.id != g["current"].id:
            return
        content = message.content.strip()
        # pass handling
        if content.lower() in ("pass", "skip") and g["current"].passes > 0:
            g["turn_id"] = g.get("turn_id", 0) + 1  # void pending timer before any await
            g["current"].passes -= 1
            try:
                await message.add_reaction(CHECK)
            except Exception:
                log.warning("lw: reaction failed", exc_info=True)
            g = self._games.get(message.channel.id)
            if not g:
                return
            await _safe_send(
                message.channel,
                f"-# pass — {g['current'].passes} left",
            )
            self._next_player(message.channel.id)
            await self._update_board(message.channel.id)
            self._reset_timer(message.channel.id)
            return
        ok, reason = self._validate(message.channel.id, content)
        if ok:
            g["turn_id"] = g.get("turn_id", 0) + 1  # kill the timer BEFORE any await
            try:
                await message.add_reaction(CHECK)
            except Exception:
                log.warning("lw: reaction failed", exc_info=True)
            g = self._games.get(message.channel.id)
            if not g:
                return
            clean = _clean_word(content)
            g["used"].add(clean)
            g["last_word"] = clean
            cur = g["current"]
            cur.words += 1
            g["clean_streak"] += 1
            cur.best_streak = max(cur.best_streak, g["clean_streak"])
            if len(clean) > len(g["longest_word"]):
                g["longest_word"] = clean
            if len(clean) > len(cur.longest_word):
                cur.longest_word = clean
            g["best_streak"] = max(g["best_streak"], g["clean_streak"])
            # Smart difficulty ramp: choose longest viable suffix with >= 4 playable words
            g["words_played"] = g.get("words_played", 0) + 1
            next_prefix, chain_len = self._pick_smart_prefix(clean, g["words_played"], g["used"])
            g["chain_len"] = chain_len
            g["letter"] = next_prefix
            if message.channel.id in self._votekicks and self._votekicks[message.channel.id].get("target_id") == cur.id:
                self._votekicks.pop(message.channel.id, None)
            self._next_player(message.channel.id)
            await self._update_board(message.channel.id)
            self._reset_timer(message.channel.id)
        else:
            try:
                await message.add_reaction(FAIL)
            except Exception:
                log.warning("lw: reaction failed", exc_info=True)
            if reason:
                await _safe_send(message.channel, f"-# {reason}")
            g["clean_streak"] = 0
            if message.channel.id in self._votekicks and self._votekicks[message.channel.id].get("target_id") == g["current"].id:
                self._votekicks.pop(message.channel.id, None)
            will_lose_life = g["current"].penalty + 1 >= g["current"].strikes
            is_elim = await g["current"].add_penalty(message.channel)
            if message.channel.id not in self._games:
                return
            if is_elim:
                g["turn_id"] = g.get("turn_id", 0) + 1
                await self._eliminate(message.channel.id, g["current"], message.channel)
                if message.channel.id not in self._games:
                    return
                await self._update_board(message.channel.id)
                self._reset_timer(message.channel.id)
                return
            if will_lose_life:
                g["turn_id"] = g.get("turn_id", 0) + 1
                # life lost on a wrong word — loser picks the next letter
                await self._letter_pick(message.channel.id, g["current"])
                return
            await self._update_board(message.channel.id)


async def setup(bot: commands.Bot):
    await bot.add_cog(LastWord(bot))
