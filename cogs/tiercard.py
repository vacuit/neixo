"""
cogs/tiercard.py — gradient tier card generator (.tiercard / .tc)
Card engine ported from the original nextcord script; also shared with
the Last Word game for winner cards.
"""

import io
import logging
import re

import aiohttp
import discord
import numpy as np
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from utils import help_meta

log = logging.getLogger(__name__)

COG_META = {
    "category": "fun",
    "label": "Tier Card",
    "desc": "Gradient tier cards — your avatar, big styled title, any theme.",
}

FONT_PATHS = [
    "assets/BarberChop.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]

COLOR_PRESETS = {
    "pink": ((255, 160, 190), (215, 38, 96)),
    "red": ((255, 100, 100), (180, 0, 30)),
    "purple": ((210, 140, 255), (110, 20, 180)),
    "blue": ((130, 200, 255), (20, 80, 220)),
    "cyan": ((150, 255, 240), (0, 160, 170)),
    "gold": ((255, 225, 130), (210, 130, 0)),
    "green": ((160, 255, 160), (30, 150, 50)),
    "sunset": ((255, 120, 80), (160, 20, 90)),
    "ocean": ((0, 210, 255), (10, 30, 90)),
    "neon": ((180, 255, 0), (0, 120, 60)),
    "violet": ((170, 120, 255), (60, 10, 110)),
    "peach": ((255, 180, 140), (220, 70, 60)),
    "mint": ((130, 255, 190), (10, 120, 110)),
    "amber": ((255, 190, 60), (180, 60, 0)),
    "rose": ((255, 130, 170), (130, 20, 70)),
    "midnight": ((120, 140, 220), (15, 20, 50)),
    "lavender": ((220, 180, 255), (90, 60, 150)),
}


def _load_font(size: int):
    for path in FONT_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def center_crop_1to1(img: Image.Image) -> Image.Image:
    """Center-crops an image to a 1:1 square ratio."""
    width, height = img.size
    if width == height:
        return img
    min_dim = min(width, height)
    left = (width - min_dim) // 2
    top = (height - min_dim) // 2
    return img.crop((left, top, left + min_dim, top + min_dim))


def get_fitted_font(text: str, max_width: int, initial_size: int = 90):
    """Dynamically scales down font size until text fits within max_width."""
    dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    font_size = initial_size
    while font_size > 10:
        font = _load_font(font_size)
        bbox = dummy_draw.textbbox((0, 0), text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if w <= max_width:
            return font, w, h
        font_size -= 4
    font = _load_font(10)
    bbox = dummy_draw.textbbox((0, 0), text, font=font)
    return font, bbox[2] - bbox[0], bbox[3] - bbox[1]


def generate_gradient_card(
    base_img_bytes: bytes, title: str, name: str, preset_name: str = "pink"
) -> io.BytesIO:
    """Generates profile card with auto-scaling font sizes to prevent border overflow."""
    color_mid, color_bottom = COLOR_PRESETS.get(
        preset_name.lower(), COLOR_PRESETS["pink"]
    )
    color_top_left = (255, 255, 255)

    raw_img = Image.open(io.BytesIO(base_img_bytes)).convert("RGBA")
    base_img = center_crop_1to1(raw_img)

    title_str = title.upper()
    name_str = name.upper()

    side_margin = int(base_img.width * 0.09)
    max_text_width = base_img.width - (side_margin * 2)

    font_title, w1, h1 = get_fitted_font(title_str, max_text_width, initial_size=90)
    font_name, w2, h2 = get_fitted_font(name_str, max_text_width, initial_size=90)

    padding_x = side_margin
    padding_y = 40
    max_w = max(w1, w2)
    overlap_offset = -10
    total_text_h = h1 + h2 - overlap_offset

    width = int(max_w + padding_x * 2)
    height = int(total_text_h + padding_y * 2)

    top_y = padding_y + (h1 // 2)
    bottom_y = top_y + (h1 // 2) + (h2 // 2) - overlap_offset

    x_grid, y_grid = np.meshgrid(np.linspace(0, 1, width), np.linspace(0, 1, height))
    raw_diag = (x_grid + y_grid) / 2.0

    gamma = 2.2
    diag_ratio = np.power(raw_diag, gamma)
    diag_ratio = np.clip(diag_ratio, 0.0, 1.0)[:, :, None]

    c_top = np.array(color_top_left, dtype=np.float32)
    c_mid = np.array(color_mid, dtype=np.float32)
    c_bot = np.array(color_bottom, dtype=np.float32)

    gradient_rgb = np.zeros((height, width, 3), dtype=np.float32)
    mask_upper = diag_ratio < 0.35
    r_upper = diag_ratio / 0.35
    gradient_rgb += mask_upper * ((1 - r_upper) * c_top + r_upper * c_mid)
    mask_lower = diag_ratio >= 0.35
    r_lower = np.clip((diag_ratio - 0.35) / 0.65, 0.0, 1.0)
    gradient_rgb += mask_lower * ((1 - r_lower) * c_mid + r_lower * c_bot)

    gradient_img = Image.fromarray(gradient_rgb.astype(np.uint8), mode="RGB")

    title_mask = Image.new("L", (width, height), 0)
    draw_tmask = ImageDraw.Draw(title_mask)
    draw_tmask.text((width // 2, top_y), title_str, font=font_title, fill=255, anchor="mm")
    gradient_img.putalpha(title_mask)

    name_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_name = ImageDraw.Draw(name_layer)
    draw_name.text((width // 2, bottom_y), name_str, font=font_name, fill=(250, 245, 250, 255), anchor="mm")

    shadow_mask = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_shadow = ImageDraw.Draw(shadow_mask)
    draw_shadow.text(
        (width // 2, top_y), title_str, font=font_title,
        fill=(0, 0, 0, 240), anchor="mm", stroke_width=5, stroke_fill=(0, 0, 0, 255),
    )
    draw_shadow.text(
        (width // 2, bottom_y), name_str, font=font_name,
        fill=(0, 0, 0, 240), anchor="mm", stroke_width=5, stroke_fill=(0, 0, 0, 255),
    )
    shadow_layer = shadow_mask.filter(ImageFilter.GaussianBlur(radius=5))

    pos_x = (base_img.width - width) // 2
    pos_y = base_img.height - height - int(base_img.height * 0.05)

    base_img.alpha_composite(shadow_layer, (pos_x, pos_y + 5))
    base_img.alpha_composite(gradient_img, (pos_x, pos_y))
    base_img.alpha_composite(name_layer, (pos_x, pos_y))

    buffer = io.BytesIO()
    base_img.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


async def _fetch_image(url: str) -> bytes | None:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as sess:
            async with sess.get(url) as resp:
                if resp.status != 200:
                    return None
                return await resp.read()
    except Exception:
        return None


class TierCard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="tiercard", aliases=["tc"])
    @help_meta(
        usage="`.tc [TITLE | theme]` or `.tc TITLE | NAME | THEME`",
        desc="Gradient tier card — avatar + big styled title. Reply to someone or mention them to card them; attach an image to use it as the background.",
        section="Fun",
        examples=[".tc", ".tc GOATED | sunset", ".tc SEOULITIAN | fw_u | gold"],
        params=[
            {"name": "args", "type": "str", "required": False, "desc": "TITLE | NAME | THEME — theme is one of the color presets (pink, sunset, ocean, ...)."},
        ],
        note="Reply with the command to card the replied user. Attach an image to override the background.",
    )
    @commands.cooldown(2, 20, commands.BucketType.user)
    async def tiercard_cmd(self, ctx: commands.Context, *, args: str = None):
        target_user = None
        image_url = None

        # 1. mentions first
        if ctx.message.mentions:
            target_user = ctx.message.mentions[0]

        # 2. replied message (author + optional image attachment)
        elif ctx.message.reference and ctx.message.reference.message_id:
            try:
                replied = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                target_user = replied.author
                if replied.attachments:
                    att = replied.attachments[0]
                    if att.content_type and "image" in att.content_type:
                        image_url = att.url
            except Exception:
                pass

        # 3. default to author
        if not target_user:
            target_user = ctx.author

        # 4. direct attachment on the command message
        if ctx.message.attachments:
            att = ctx.message.attachments[0]
            if att.content_type and "image" in att.content_type:
                image_url = att.url

        title = "SEOULITIAN"
        target_name = target_user.display_name
        theme = "blue"

        # 5. argument parsing: TITLE | NAME | THEME
        clean_args = args or ""
        if ctx.message.mentions:
            clean_args = re.sub(r"<@!?\d+>", "", clean_args).strip()

        if clean_args:
            parts = [p.strip() for p in clean_args.split("|")]
            if len(parts) == 1:
                if parts[0]:
                    title = parts[0]
            elif len(parts) == 2:
                if parts[0]:
                    title = parts[0]
                if parts[1]:
                    if parts[1].lower() in COLOR_PRESETS:
                        theme = parts[1]
                    else:
                        target_name = parts[1]
            elif len(parts) >= 3:
                if parts[0]:
                    title = parts[0]
                if parts[1]:
                    target_name = parts[1]
                if parts[2]:
                    theme = parts[2]

        # 6. fall back to target avatar
        if not image_url:
            image_url = target_user.display_avatar.url

        async with ctx.typing():
            img_bytes = await _fetch_image(image_url)
            if not img_bytes:
                await ctx.send("-# couldn't download that image.")
                return
            buf = await self.bot.loop.run_in_executor(
                None, generate_gradient_card, img_bytes, title, target_name, theme
            )
            await ctx.send(file=discord.File(fp=buf, filename="tiercard.png"))


async def setup(bot: commands.Bot):
    await bot.add_cog(TierCard(bot))
