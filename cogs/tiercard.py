"""
cogs/tiercard.py — gradient tier card generator (.tiercard / .tc)
Card engine ported from the original nextcord script; also shared with
the Last Word game for winner cards.
"""

import asyncio
import io
import logging
import re

import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from utils import help_meta, safe_fetch_bytes

try:
    import neixo_fast as _neixo_fast
except ImportError:
    _neixo_fast = None

MAX_INPUT_PIXELS = 16_000_000
MAX_TEXT_LEN = 48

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
    """Center-crops an image to a 1:1 square ratio and resizes to (240, 240)."""
    width, height = img.size
    if width != height:
        min_dim = min(width, height)
        left = (width - min_dim) // 2
        top = (height - min_dim) // 2
        img = img.crop((left, top, left + min_dim, top + min_dim))
    if img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA")
    return img.resize((240, 240), Image.Resampling.LANCZOS)


def get_fitted_font(text: str, max_width: int, initial_size: int = 90):
    """Dynamically scales down font size until text fits within max_width."""
    dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    font_size = initial_size
    while font_size > 6:
        font = _load_font(font_size)
        bbox = dummy_draw.textbbox((0, 0), text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if w <= max_width:
            return font, w, h
        font_size -= 4 if font_size > 16 else 2
    font = _load_font(6)
    bbox = dummy_draw.textbbox((0, 0), text, font=font)
    return font, bbox[2] - bbox[0], bbox[3] - bbox[1]


def _clean_card_text(value: str, fallback: str) -> str:
    cleaned = re.sub(r"\s+", " ", (value or "")).strip()
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > MAX_TEXT_LEN:
        cleaned = cleaned[: MAX_TEXT_LEN - 1].rstrip() + "…"
    return cleaned.upper()


def _fit_text_and_font(text: str, max_width: int, initial_size: int = 90):
    """Fit font size and truncate with ellipsis if even min font exceeds max_width."""
    font, w, h = get_fitted_font(text, max_width, initial_size=initial_size)
    if w <= max_width or len(text) <= 1:
        return text, font, w, h
    dummy_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    trimmed = text
    while len(trimmed) > 1:
        trimmed = trimmed[:-1].rstrip()
        candidate = trimmed + "…"
        bbox = dummy_draw.textbbox((0, 0), candidate, font=font)
        cw, ch = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if cw <= max_width:
            return candidate, font, cw, ch
    return text[:1], font, min(w, max_width), h


def _build_diagonal_gradient(
    width: int,
    height: int,
    c_top: tuple[int, int, int],
    c_mid: tuple[int, int, int],
    c_bot: tuple[int, int, int],
) -> Image.Image:
    """Pure-Pillow diagonal gamma=2.2 three-stop RGB gradient."""
    if width <= 0 or height <= 0:
        return Image.new("RGB", (max(1, width), max(1, height)), c_top)

    if _neixo_fast is not None:
        buf = _neixo_fast.build_diagonal_gradient(width, height, c_top, c_mid, c_bot)
        return Image.frombytes("RGB", (width, height), buf)

    lut_size = 1024
    lut: list[bytes] = []
    for idx in range(lut_size + 1):
        t = (idx / lut_size) ** 2.2
        if t < 0.35:
            u = t / 0.35
            one_u = 1.0 - u
            r = int(one_u * c_top[0] + u * c_mid[0])
            g = int(one_u * c_top[1] + u * c_mid[1])
            b = int(one_u * c_top[2] + u * c_mid[2])
        else:
            u = min(1.0, (t - 0.35) / 0.65)
            one_u = 1.0 - u
            r = int(one_u * c_mid[0] + u * c_bot[0])
            g = int(one_u * c_mid[1] + u * c_bot[1])
            b = int(one_u * c_mid[2] + u * c_bot[2])
        lut.append(bytes((
            max(0, min(255, r)),
            max(0, min(255, g)),
            max(0, min(255, b)),
        )))

    denom_x = max(1, width - 1)
    denom_y = max(1, height - 1)
    xs = [x / denom_x * 0.5 for x in range(width)]
    ys = [y / denom_y * 0.5 for y in range(height)]
    buf = b"".join(
        lut[min(lut_size, int((xh + yh) * lut_size))]
        for yh in ys
        for xh in xs
    )
    return Image.frombytes("RGB", (width, height), buf)


def generate_gradient_card(
    base_img_bytes: bytes, title: str, name: str, preset_name: str = "pink"
) -> io.BytesIO:
    """Generates profile card with auto-scaling font sizes to prevent border overflow."""
    if not base_img_bytes:
        raise ValueError("empty image bytes")

    color_mid, color_bottom = COLOR_PRESETS.get(
        preset_name.lower(), COLOR_PRESETS["pink"]
    )
    color_top_left = (255, 255, 255)

    with Image.open(io.BytesIO(base_img_bytes)) as raw_img:
        iw, ih = raw_img.size
        if iw <= 0 or ih <= 0 or (iw * ih) > MAX_INPUT_PIXELS:
            raise ValueError("image dimensions exceed safe limits")
        base_img = center_crop_1to1(raw_img).convert("RGBA")

    title_str = _clean_card_text(title, "SEOULITIAN")
    name_str = _clean_card_text(name, "USER")

    side_margin = int(base_img.width * 0.09)
    max_text_width = max(1, base_img.width - (side_margin * 2))
    bottom_margin = int(base_img.height * 0.05)
    max_overlay_height = base_img.height - bottom_margin - 5

    padding_x = side_margin
    padding_y = 40
    overlap_offset = -10

    init_size = 90
    while True:
        title_fit, font_title, w1, h1 = _fit_text_and_font(title_str, max_text_width, initial_size=init_size)
        name_fit, font_name, w2, h2 = _fit_text_and_font(name_str, max_text_width, initial_size=init_size)
        total_text_h = h1 + h2 - overlap_offset
        if total_text_h + (padding_y * 2) <= max_overlay_height or init_size <= 16:
            break
        init_size -= 8

    title_str = title_fit
    name_str = name_fit
    if total_text_h + (padding_y * 2) > max_overlay_height:
        padding_y = max(8, (max_overlay_height - total_text_h) // 2)

    max_w = min(max(w1, w2), max_text_width)
    width = min(base_img.width, max(1, int(max_w + padding_x * 2)))
    height = min(base_img.height, max(1, int(total_text_h + padding_y * 2)))

    top_y = padding_y + (h1 // 2)
    bottom_y = top_y + (h1 // 2) + (h2 // 2) - overlap_offset

    gradient_img = _build_diagonal_gradient(width, height, color_top_left, color_mid, color_bottom)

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

    pos_x = max(0, min((base_img.width - width) // 2, base_img.width - width))
    pos_y = max(0, min(base_img.height - height - bottom_margin, base_img.height - height))
    shadow_y = min(pos_y + 5, base_img.height - height)

    base_img.alpha_composite(shadow_layer, (pos_x, shadow_y))
    base_img.alpha_composite(gradient_img, (pos_x, pos_y))
    base_img.alpha_composite(name_layer, (pos_x, pos_y))

    buffer = io.BytesIO()
    base_img.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


async def _fetch_image(url: str) -> bytes | None:
    try:
        return await safe_fetch_bytes(url, max_bytes=8 * 1024 * 1024, timeout=15)
    except Exception:
        return None


class TierCard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pil_sem = asyncio.Semaphore(2)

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
            try:
                async with self._pil_sem:
                    buf = await asyncio.to_thread(
                        generate_gradient_card, img_bytes, title, target_name, theme
                    )
            except Exception as e:
                log.warning("tiercard render failed: %s", e)
                await ctx.send("-# couldn't render that image.")
                return
            await ctx.send(file=discord.File(fp=buf, filename="tiercard.png"))


async def setup(bot: commands.Bot):
    await bot.add_cog(TierCard(bot))
