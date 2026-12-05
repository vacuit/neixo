from __future__ import annotations

import asyncio
import io
import logging
import os
import random
import re as _re
import tempfile
from urllib.parse import urlparse

import discord
from bs4 import BeautifulSoup
try:
    from curl_cffi import requests as req
except ImportError:
    req = None
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont, ImageSequence

from utils import check_gif_cooldown, gif_cooldown_msg, help_meta, is_safe_url, safe_fetch_bytes

log = logging.getLogger(__name__)

MAX_MEDIA_BYTES = 8 * 1024 * 1024
MAX_INPUT_PIXELS = 25_000_000

# ── Font paths (Ubuntu 22 compatible) ──────────────────────────────
_FONT_REG_PATHS = [
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]
_FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/opentype/jetbrains/JetBrainsMono-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

def _load_font(size: int, bold: bool = False):
    for p in (_FONT_BOLD_PATHS if bold else _FONT_REG_PATHS):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


_SHIFTING_FONTS_CACHE: list[ImageFont.FreeTypeFont] | None = None

def _get_shifting_fonts(size: int = 40) -> list[ImageFont.FreeTypeFont]:
    global _SHIFTING_FONTS_CACHE
    if _SHIFTING_FONTS_CACHE is not None:
        return _SHIFTING_FONTS_CACHE

    candidate_paths: list[str] = list(_FONT_REG_PATHS) + list(_FONT_BOLD_PATHS)
    font_dirs = [
        "/usr/share/fonts",
        "/usr/local/share/fonts",
        os.path.expanduser("~/.fonts"),
        os.path.expanduser("~/.local/share/fonts"),
        os.path.join(os.path.dirname(__file__), "..", "assets"),
    ]
    for d in font_dirs:
        if os.path.isdir(d):
            for root, _, files in os.walk(d):
                for f in files:
                    if f.lower().endswith((".ttf", ".otf", ".ttc")):
                        candidate_paths.append(os.path.join(root, f))
                if len(candidate_paths) >= 100:
                    break
        if len(candidate_paths) >= 100:
            break

    loaded: list[ImageFont.FreeTypeFont] = []
    seen_names: set[str] = set()
    for p in candidate_paths:
        try:
            f = ImageFont.truetype(p, size)
            name = getattr(f, "font", None)
            family = getattr(name, "family", p) if name else p
            if family not in seen_names:
                seen_names.add(family)
                loaded.append(f)
        except Exception:
            continue
        if len(loaded) >= 30:
            break

    if not loaded:
        loaded.append(ImageFont.load_default())

    _SHIFTING_FONTS_CACHE = loaded
    return loaded


def generate_textgif_sync(text: str, speed: float = 0.3, repetition: int = 20) -> io.BytesIO:
    """Synchronous CPU-bound image generation creating a font-shifting GIF."""
    loaded_fonts = _get_shifting_fonts(40)
    padding = 24
    dummy_img = Image.new("RGBA", (1, 1))
    draw_temp = ImageDraw.Draw(dummy_img)

    max_w = 0
    max_h = 0
    for font in loaded_fonts:
        bbox = draw_temp.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        if w > max_w:
            max_w = w
        if h > max_h:
            max_h = h

    canvas_width = max(max_w + (padding * 2), 120)
    canvas_height = max(max_h + (padding * 2), 60)

    chosen_fonts = [random.choice(loaded_fonts) for _ in range(repetition)]
    if len(loaded_fonts) > 1:
        for i in range(1, len(chosen_fonts)):
            if chosen_fonts[i] == chosen_fonts[i - 1]:
                candidates = [f for f in loaded_fonts if f != chosen_fonts[i - 1]]
                if candidates:
                    chosen_fonts[i] = random.choice(candidates)

    frames = []
    for font in chosen_fonts:
        img = Image.new("RGBA", (canvas_width, canvas_height), color=(15, 15, 15, 255))
        draw = ImageDraw.Draw(img)

        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]

        x = (canvas_width - text_w) // 2 - bbox[0]
        y = (canvas_height - text_h) // 2 - bbox[1]

        draw.text((x, y), text, font=font, fill=(255, 255, 255, 255))
        frames.append(img)

    buffer = io.BytesIO()
    duration_ms = max(int(speed * 1000), 50)
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=False,
    )
    buffer.seek(0)
    return buffer

# ── cogs/gif_editor.py ──────────────────────────────────────────
COG_META = {
    "category": "image",
    "label": "Image",
    "desc": "Image and GIF manipulation commands.",
}

# cache pov mask
_POV_MASK_CACHE: Image.Image | None = None

def _get_pov_mask() -> Image.Image | None:
    global _POV_MASK_CACHE
    if _POV_MASK_CACHE is not None:
        return _POV_MASK_CACHE.copy()
    # try multiple locations
    candidates = [os.path.join("assets", "pov.gif"), os.path.join(os.path.dirname(__file__), "..", "assets", "pov.gif")]
    for path in candidates:
        try:
            with Image.open(path) as im:
                im.seek(0)
                _POV_MASK_CACHE = im.copy().convert("RGBA")
                return _POV_MASK_CACHE.copy()
        except FileNotFoundError:
            continue
        except Exception as e:
            log.warning(f"pov gif load error {path}: {e}")
            continue
    log.warning("pov.gif asset not found")
    return None


# ─────────────────────────────────────────────────────────────
# TENOR FETCH
# ─────────────────────────────────────────────────────────────

def _is_tenor_https_url(url: str) -> bool:
    """Validate that url uses HTTPS and points exclusively to tenor.com."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    return host == "tenor.com" or host.endswith(".tenor.com")


def _tenor_safe_get(url: str, *, headers: dict, timeout: int):
    """Fetch a Tenor URL without open/cross-host redirects and enforce size bounds."""
    if req is None or not _is_tenor_https_url(url):
        return None
    cur = url
    for _ in range(4):
        if not _is_tenor_https_url(cur):
            return None
        resp = req.get(
            url=cur,
            headers=headers,
            impersonate="chrome110",
            timeout=timeout,
            allow_redirects=False,
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or resp.headers.get("Location")
            if not loc:
                return None
            if loc.startswith("/"):
                parsed = urlparse(cur)
                cur = f"https://{parsed.netloc}{loc}"
            else:
                cur = loc
            continue
        if len(resp.content) > MAX_MEDIA_BYTES:
            return None
        return resp
    return None


def tenor_fetch(link: str) -> str | None:
    """Scrape a tenor page link and download the GIF. Returns local path or None."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate, br",
        "DNT": "1",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }
    media_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0",
        "Referer": "https://tenor.com/",
    }
    if not _is_tenor_https_url(link):
        return None
    try:
        resp = _tenor_safe_get(link, headers=headers, timeout=15)
        if resp is None:
            return None
        log.debug(f"tenor_fetch: got {resp.status_code} for {link}")
        if resp.status_code != 200:
            return None

        # strategy 1: find media urls directly in page source
        matches = _re.findall(
            r'https://(?:media\d*\.tenor\.com|c\.tenor\.com)/[^\s"\'<>]+\.gif[^\s"\'<>]*',
            resp.text
        )
        full = [m for m in matches if 'AAAAM' in m or 'full' in m.lower()]
        gif_url = full[0] if full else (matches[0] if matches else None)
        log.debug(f"tenor_fetch: strategy1 gif_url={gif_url}")

        # strategy 2: og:image meta tag
        if not gif_url:
            soup = BeautifulSoup(resp.text, "html.parser")
            og = soup.find("meta", property="og:image")
            if og:
                gif_url = og.get("content")
                log.debug(f"tenor_fetch: strategy2 og:image gif_url={gif_url}")

        if not gif_url:
            log.debug("tenor_fetch: no gif url found in page")
            return None

        gif_url = gif_url.split("?")[0]
        if not _is_tenor_https_url(gif_url):
            return None

        gif_resp = _tenor_safe_get(gif_url, headers=media_headers, timeout=20)
        if gif_resp is None:
            return None
        log.debug(f"tenor_fetch: media fetch {gif_resp.status_code}, size={len(gif_resp.content)}")
        if gif_resp.status_code == 200 and 5000 < len(gif_resp.content) <= MAX_MEDIA_BYTES:
            tmp = tempfile.NamedTemporaryFile(suffix=".gif", delete=False)
            tmp.write(gif_resp.content)
            tmp.close()
            return tmp.name
    except Exception as e:
        import traceback
        log.warning(f"tenor_fetch error: {e}")
        log.debug(traceback.format_exc())
    return None


# ─────────────────────────────────────────────────────────────
# IMAGE FROM CONTEXT HELPER
# ─────────────────────────────────────────────────────────────

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff")


def _is_image_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    return content_type.startswith("image/") or content_type in {"image/gif", "image/webp"}


def _is_image_attachment(att) -> bool:
    checker = globals().get("_is_image_content_type")
    if callable(checker) and checker(getattr(att, "content_type", None)):
        return True
    name = (getattr(att, "filename", "") or "").lower()
    name = name.split("?")[0]
    return any(name.endswith(s) for s in _IMAGE_SUFFIXES)


async def _read_attachment_capped(att, max_bytes: int = MAX_MEDIA_BYTES) -> bytes | None:
    size = getattr(att, "size", None)
    if isinstance(size, int) and size > max_bytes:
        return None
    data = await att.read()
    if not isinstance(data, (bytes, bytearray)) or len(data) > max_bytes:
        return None
    return bytes(data)


async def get_image_from_ctx(ctx, all_images: bool = False):
    """
    Resolve one or more images from the trigger message.

    Resolution order:
      1. Attachments on the trigger message (first takes precedence when
         ``all_images=False``; otherwise every image attachment is returned).
      2. A reply — its first image attachment, or the first embed image.

    Returns:
      - ``all_images=False`` (default): a single ``(img_bytes, is_gif)`` tuple,
        or ``(None, False)`` when nothing was found.
      - ``all_images=True``: a list of ``(img_bytes, is_gif)`` tuples (empty list
        when nothing was found).
    """
    img_attachments = [a for a in ctx.message.attachments if _is_image_attachment(a)]

    if img_attachments:
        if all_images:
            images = []
            for att in img_attachments:
                data = await _read_attachment_capped(att)
                if data is not None:
                    images.append((data, _attachment_is_gif(att)))
            return images
        att = img_attachments[0]
        data = await _read_attachment_capped(att)
        if data is None:
            return None, False
        return data, _attachment_is_gif(att)

    if ctx.message.reference:
        try:
            replied_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            replied_msg = None

        if replied_msg:
            # Try image attachments on the replied message first
            replied_images = [a for a in replied_msg.attachments if _is_image_attachment(a)]
            if replied_images:
                if all_images:
                    images = []
                    for att in replied_images:
                        data = await _read_attachment_capped(att)
                        if data is not None:
                            images.append((data, _attachment_is_gif(att)))
                    return images
                att = replied_images[0]
                data = await _read_attachment_capped(att)
                if data is None:
                    return None, False
                return data, _attachment_is_gif(att)

            # Then try embeds on the replied message
            if replied_msg.embeds:
                images = [(await _pull_from_embed(replied_msg.embeds[0]))]
                images = [i for i in images if i[0] is not None]
                if images:
                    return images if all_images else images[0]
                if not all_images:
                    return None, False
                return []

    if all_images:
        return []
    return None, False


def _attachment_is_gif(att) -> bool:
    ct = (getattr(att, "content_type", "") or "").lower()
    if "gif" in ct:
        return True
    name = (getattr(att, "filename", "") or "").lower().split("?")[0]
    return name.endswith(".gif")


async def _pull_from_embed(embed) -> tuple[bytes | None, bool]:
    """Best-effort fetch of an image from a single embed. Returns (None, False) on failure."""
    image_url = None
    if embed.image:
        image_url = embed.image.url
    elif embed.thumbnail:
        image_url = embed.thumbnail.url
    elif embed.type == "image":
        image_url = embed.url

    if not image_url or not await is_safe_url(image_url):
        return None, False

    try:
        _parsed = urlparse(image_url)
        _host = (_parsed.hostname or "").lower().rstrip(".")
    except Exception:
        _host = ""
    is_tenor = bool(_host) and (_host == "tenor.com" or _host.endswith(".tenor.com"))

    if is_tenor:
        clean_path = image_url.lower().split("?")[0]
        if any(clean_path.endswith(ext) for ext in ('.gif', '.png', '.jpg', '.webp', '.mp4')):
            gif_attempt = _re.sub(r'\.(png|webp|jpg)$', '.gif', image_url)
            gif_attempt = _re.sub(r'AAAA[a-zA-Z]+', 'AAAAM', gif_attempt)
            if await is_safe_url(gif_attempt):
                try:
                    data = await safe_fetch_bytes(gif_attempt, max_bytes=MAX_MEDIA_BYTES, timeout=15)
                    return data, True
                except Exception:
                    pass
            try:
                data = await safe_fetch_bytes(image_url, max_bytes=MAX_MEDIA_BYTES, timeout=15)
                is_gif = clean_path.endswith('.gif') or data[:6] in (b"GIF87a", b"GIF89a")
                return data, is_gif
            except Exception:
                return None, False
        else:
            gif_path = await asyncio.to_thread(tenor_fetch, image_url)
            if gif_path:
                try:
                    if os.path.getsize(gif_path) <= MAX_MEDIA_BYTES:
                        with open(gif_path, "rb") as f:
                            data = f.read()
                        return data, True
                finally:
                    try:
                        os.unlink(gif_path)
                    except Exception:
                        pass
    else:
        try:
            data = await safe_fetch_bytes(image_url, max_bytes=MAX_MEDIA_BYTES, timeout=15)
            is_gif = (
                image_url.lower().split("?")[0].endswith('.gif')
                or data[:6] in (b"GIF87a", b"GIF89a")
            )
            return data, is_gif
        except Exception:
            return None, False
    return None, False


# ─────────────────────────────────────────────────────────────
# GIF CREATION HELPER
# ─────────────────────────────────────────────────────────────

def create_gif(frames: list, duration: int = 100, loop: int = 0, filename: str = "output.gif") -> discord.File:
    b = io.BytesIO()
    frames[0].save(
        b,
        format='GIF',
        save_all=True,
        append_images=frames[1:],
        duration=duration,
        loop=loop,
        optimize=True,
    )
    b.seek(0)
    return discord.File(fp=b, filename=filename)


def _open_safe_image(image_bytes: bytes, mode: str, thumb: tuple[int, int] | None = None) -> Image.Image:
    """Validate dimensions against pixel-bomb limits and resize BEFORE RGBA/RGB allocation."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        w, h = img.size
        if w <= 0 or h <= 0 or (w * h) > MAX_INPUT_PIXELS:
            raise ValueError("image dimensions exceed safe limits")
        if thumb is not None and (w > thumb[0] or h > thumb[1]):
            img.thumbnail(thumb, Image.Resampling.LANCZOS)
        return img.convert(mode)


def _process_static_gif(image_bytes: bytes) -> bytes:
    img_converted = _open_safe_image(image_bytes, "RGBA", (600, 600))
    frames = [img_converted.copy()] * 2
    b = io.BytesIO()
    frames[0].save(
        b,
        format='GIF',
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
        optimize=True,
        disposal=2,
    )
    b.seek(0)
    return b.getvalue()


def _process_fade_gif(image_bytes: bytes, target_color: tuple, steps: int = 20) -> bytes:
    img_obj = _open_safe_image(image_bytes, "RGBA", (600, 600))
    bg_layer = Image.new("RGBA", img_obj.size, target_color)
    final_frames = []
    for i in range(steps):
        alpha = i / (steps - 1)
        blended = Image.blend(bg_layer, img_obj, alpha)
        final_frames.append(blended.convert("RGB"))
    final_frames += [img_obj.convert("RGB")] * steps
    ioB = io.BytesIO()
    final_frames[0].save(
        ioB, format='GIF', save_all=True, append_images=final_frames[1:],
        duration=50, loop=0, optimize=True
    )
    ioB.seek(0)
    return ioB.getvalue()


def _process_spin_gif(image_bytes: bytes) -> bytes:
    img_obj = _open_safe_image(image_bytes, "RGBA", (600, 600))
    frames = []
    for angle in [0, 45, 90, 135, 180, 225, 270, 315]:
        rotated = img_obj.rotate(
            angle, expand=False,
            resample=Image.Resampling.BICUBIC,
            fillcolor=(255, 255, 255, 0)
        )
        frames.append(rotated.convert("RGB"))
    b = io.BytesIO()
    frames[0].save(
        b,
        format='GIF',
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
        optimize=True,
    )
    b.seek(0)
    return b.getvalue()


def _process_zoom_gif(img_bytes: bytes, direction: str, fade: str, bg_rgb: tuple) -> bytes:
    default_zoom, max_zoom, num_steps = 1.0, 1.2, 30
    step_size = (max_zoom - default_zoom) / num_steps
    so = _open_safe_image(img_bytes, "RGB", (600, 600))
    orig_w, orig_h = so.size

    zoom_frames = []
    for i in range(num_steps + 1):
        current_zoom = default_zoom + (i * step_size)
        new_w, new_h = int(orig_w * current_zoom), int(orig_h * current_zoom)
        resized = so.resize((new_w, new_h), Image.Resampling.LANCZOS)
        left, top = (new_w - orig_w) // 2, (new_h - orig_h) // 2
        zoom_frames.append(resized.crop((left, top, left + orig_w, top + orig_h)))

    if direction == "out":
        zoom_frames.reverse()

    bg_layer = Image.new("RGBA", (orig_w, orig_h), bg_rgb)
    total_frames = len(zoom_frames)
    final_sequence = []

    for i, frame in enumerate(zoom_frames):
        rgba_frame = frame.convert("RGBA")
        if fade in ("in", "fade"):
            alpha = i / (total_frames - 1)
        elif fade == "out":
            alpha = 1.0 - (i / (total_frames - 1))
        else:
            alpha = 1.0

        if alpha < 1.0:
            blended = Image.blend(bg_layer, rgba_frame, alpha)
            final_sequence.append(blended.convert("RGB"))
        else:
            final_sequence.append(frame)

    ioB = io.BytesIO()
    final_sequence[0].save(
        ioB, format='GIF', save_all=True, append_images=final_sequence[1:],
        duration=50, loop=0, optimize=True
    )
    ioB.seek(0)
    return ioB.getvalue()


def _process_bounce_gif(image_bytes: bytes) -> bytes:
    img_obj = _open_safe_image(image_bytes, "RGBA", (600, 600))

    w, h = img_obj.size
    bg = Image.new("RGBA", (w, h + 100), (255, 255, 255, 0))
    frames = []

    for i in range(20):
        progress = i / 19
        if progress < 0.5:
            offset = int(80 * (2 * progress) ** 2)
        else:
            offset = int(80 * (1 - (2 * progress - 1) ** 2))
        frame = bg.copy()
        frame.paste(img_obj, (0, offset), img_obj)
        frames.append(frame.crop((0, 0, w, h)).convert("RGB"))

    b = io.BytesIO()
    frames[0].save(
        b,
        format='GIF',
        save_all=True,
        append_images=frames[1:],
        duration=80,
        loop=0,
        optimize=True,
    )
    b.seek(0)
    return b.getvalue()


def _process_upscale(img_bytes: bytes, factor_int: int) -> bytes | None:
    with Image.open(io.BytesIO(img_bytes)) as raw:
        w, h = raw.size
        if w <= 0 or h <= 0 or (w * h) > MAX_INPUT_PIXELS:
            return None
        new_size = (w * factor_int, h * factor_int)
        if new_size[0] > 4000 or new_size[1] > 4000:
            return None
        img = raw.convert("RGB")
    upscaled = img.resize(new_size, Image.Resampling.LANCZOS)
    ioB = io.BytesIO()
    upscaled.save(ioB, format='PNG')
    ioB.seek(0)
    return ioB.getvalue()


def _process_downscale(img_bytes: bytes, factor_int: int) -> bytes:
    with Image.open(io.BytesIO(img_bytes)) as raw:
        w, h = raw.size
        if w <= 0 or h <= 0 or (w * h) > MAX_INPUT_PIXELS:
            raise ValueError("image dimensions exceed safe limits")
        new_size = (max(1, w // factor_int), max(1, h // factor_int))
        downscaled = raw.convert("RGB").resize(new_size, Image.Resampling.LANCZOS)
    ioB = io.BytesIO()
    downscaled.save(ioB, format='PNG')
    ioB.seek(0)
    return ioB.getvalue()


def _process_lowquality(img_bytes: bytes, factor_int: int) -> bytes:
    img = _open_safe_image(img_bytes, "RGB", (2048, 2048))
    orig_size = img.size
    small_size = (max(1, orig_size[0] // factor_int), max(1, orig_size[1] // factor_int))
    temp_small = img.resize(small_size, Image.Resampling.BILINEAR)
    final = temp_small.resize(orig_size, Image.Resampling.NEAREST)
    ioB = io.BytesIO()
    final.save(ioB, format='PNG')
    ioB.seek(0)
    return ioB.getvalue()


def _process_bar(img_bytes: bytes, hex_color: tuple, bar_size: int, type: str) -> bytes:
    img = _open_safe_image(img_bytes, "RGB", (2048, 2048))
    w, h = img.size
    if type == "horizontal":
        new_size = (w, h + (bar_size * 2))
        paste_coords = (0, bar_size)
    elif type == "vertical":
        new_size = (w + (bar_size * 2), h)
        paste_coords = (bar_size, 0)
    elif type == "top":
        new_size = (w, h + bar_size)
        paste_coords = (0, bar_size)
    elif type == "bottom":
        new_size = (w, h + bar_size)
        paste_coords = (0, 0)
    elif type == "left":
        new_size = (w + bar_size, h)
        paste_coords = (bar_size, 0)
    else:  # right
        new_size = (w + bar_size, h)
        paste_coords = (0, 0)
    if new_size[0] > 4096 or new_size[1] > 4096:
        raise ValueError("resulting image dimensions exceed safe limits")
    bg = Image.new("RGB", new_size, hex_color)
    bg.paste(img, paste_coords)
    ioB = io.BytesIO()
    bg.save(ioB, format='PNG')
    ioB.seek(0)
    return ioB.getvalue()


# ─────────────────────────────────────────────────────────────
# COG
# ─────────────────────────────────────────────────────────────

class GifEditorCog(commands.Cog, name="GifEditor"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pil_sem = asyncio.Semaphore(2)

    # ── shared cooldown check ──────────────────────────────
    async def _cooldown(self, ctx) -> bool:
        """Returns True if on cooldown (already responded). False if free to proceed."""
        cd = check_gif_cooldown(ctx.author.id)
        if cd:
            if cd != "silent":
                await ctx.send(gif_cooldown_msg(int(cd)))
            return True
        return False

    # ─────────────────────────────────────────────────────────
    # .gif — convert image to GIF
    # ─────────────────────────────────────────────────────────
    @commands.command(name='gif')
    @help_meta(
        usage="`.gif [name]`",
        desc="Converts every attached image to a GIF. Attach or reply with images.",
        section="Image",
        examples=[".gif", ".gif myanimation"],
        params=[
            {"name": "name", "type": "str", "required": False,
             "desc": "Optional base filename; appended with _2, _3, ... for more."},
        ],
        note="Works on images attached to this message OR replies. "
             "If multiple images are present, every image is converted and sent back. "
             "10s cooldown between uses.",
    )
    async def gif_cmd(self, ctx, name: str = "You_Should_Read_Grand_Blue_Dreaming"):
        if await self._cooldown(ctx):
            return

        images = await get_image_from_ctx(ctx, all_images=True)
        if not images:
            return await ctx.send("reply to an image to use this")

        async with ctx.typing():
            try:
                multi = len(images) > 1
                for idx, (image_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        data = await asyncio.to_thread(_process_static_gif, image_bytes)
                    if len(data) > 25 * 1024 * 1024:
                        await ctx.send("-# gif too large, try a smaller source image")
                        continue
                    b = io.BytesIO(data)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=b, filename=f"{name}{suffix}.gif")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images converted!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .fadegif — fade-in animation from background color
    # ─────────────────────────────────────────────────────────
    @commands.command(name='fadegif')
    @help_meta(
        usage="`.fadegif [color] [name]`",
        desc="Creates a fade-in animation from a solid colour to every attached image.",
        section="Image",
        examples=[".fadegif", ".fadegif #FF0000", ".fadegif black myfade"],
        params=[
            {"name": "color", "type": "str", "required": False,
             "desc": "Starting colour (hex or name). Defaults to black."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple GIFs "
             "(suffixed _2, _3, ...). 10s cooldown between uses.",
    )
    async def fadegif_cmd(self, ctx, color: str = "black", name: str = "You_Should_Read_Grand_Blue_Dreaming"):
        if await self._cooldown(ctx):
            return

        COLORS = {
            "black": (0, 0, 0, 255), "white": (255, 255, 255, 255),
            "red": (255, 0, 0, 255), "green": (0, 255, 0, 255),
            "blue": (0, 0, 255, 255), "yellow": (255, 255, 0, 255),
            "purple": (128, 0, 128, 255), "orange": (255, 165, 0, 255),
        }
        color_lower = color.lower()
        if color_lower in COLORS:
            target_color = COLORS[color_lower]
        else:
            try:
                from PIL import ImageColor
                c_str = color if color.startswith("#") else f"#{color}" if len(color) in (3, 6, 8) else color
                rgb = ImageColor.getrgb(c_str)
                target_color = (rgb[0], rgb[1], rgb[2], 255)
            except Exception:
                return await ctx.send("-# invalid color. use a hex code (#ff0000) or name (black, white, red, green, blue, yellow, purple, orange)")

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("-# attach or reply to an image to create a fade gif")

                multi = len(images) > 1
                for idx, (img_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        data = await asyncio.to_thread(_process_fade_gif, img_bytes, target_color)
                    if len(data) > 25 * 1024 * 1024:
                        await ctx.send("-# gif too large, try a smaller source image")
                        continue
                    ioB = io.BytesIO(data)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{name}{suffix}_{color}.gif")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .spingif — rotation animation
    # ─────────────────────────────────────────────────────────
    @commands.command(name='spingif')
    @help_meta(
        usage="`.spingif [name]`",
        desc="Creates a spinning animation from every attached image (45-degree steps).",
        section="Image",
        examples=[".spingif", ".spingif myspin"],
        params=[
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple GIFs "
             "(suffixed _2, _3, ...). 10s cooldown between uses.",
    )
    async def spingif_cmd(self, ctx, name: str = "spin"):
        if await self._cooldown(ctx):
            return

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("-# attach or reply to an image")

                multi = len(images) > 1
                for idx, (image_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        data = await asyncio.to_thread(_process_spin_gif, image_bytes)
                    if len(data) > 25 * 1024 * 1024:
                        await ctx.send("-# gif too large")
                        continue
                    ioB = io.BytesIO(data)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{name}{suffix}.gif")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .zoomgif — smooth zoom in/out
    # ─────────────────────────────────────────────────────────
    @commands.command(name='zoomgif')
    @help_meta(
        usage="`.zoomgif [in/out] [fade] [color] [name]`",
        desc="Creates a smooth zoom-in or zoom-out animation for every attached image.",
        section="Image",
        examples=[".zoomgif", ".zoomgif out", ".zoomgif in fade #000"],
        params=[
            {"name": "direction", "type": "str", "required": False, "desc": "`in` or `out`. Defaults to `in`."},
            {"name": "fade", "type": "str", "required": False, "desc": "Include `fade` to enable fade effect."},
            {"name": "color", "type": "str", "required": False, "desc": "Background colour (hex or name)."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple GIFs "
             "(suffixed _2, _3, ...). 10s cooldown between uses.",
    )
    async def zoomgif_cmd(self, ctx, *, args: str = ""):
        if await self._cooldown(ctx):
            return

        # Flexible parsing: handle ".zoomgif myname" correctly and ".zoomgif out fade"
        # args split via shlex to respect quotes
        import shlex
        try:
            tokens = shlex.split(args) if args else []
        except ValueError:
            tokens = args.split() if args else []

        # defaults
        direction = "in"
        fade = "none"
        fcolor = "black"
        gif_name = "You_Should_Read_Grand_Blue_Dreaming"

        # parse direction if first token is in/out
        idx = 0
        if tokens and tokens[0].lower() in ("in", "out"):
            direction = tokens[0].lower()
            idx = 1
        # check fade token
        if len(tokens) > idx and tokens[idx].lower() in ("fade", "in", "out", "none"):
            # if direction already consumed, next could be fade
            if tokens[idx].lower() == "fade":
                fade = "fade"
                # allow fade variants: fade in/out? simplify to "in" or check next
                idx += 1
                # if next token is in/out treat as fade type?
                if len(tokens) > idx and tokens[idx].lower() in ("in", "out"):
                    fade = tokens[idx].lower()
                    idx += 1
            elif tokens[idx].lower() in ("in", "out") and direction == "in" and idx == 0:
                pass  # already handled
            elif tokens[idx].lower() in ("in", "out") and len(tokens) > idx:
                # ambiguous: treat as fade if previous was fade
                pass

        # color detection: hex or known color names
        known_colors = {"black","white","red","green","blue","yellow","purple","orange","gray","grey","pink","cyan"}
        if len(tokens) > idx:
            cand = tokens[idx].lower()
            is_color = False
            if cand.startswith("#"):
                is_color = True
            elif cand in known_colors:
                is_color = True
            elif _re.fullmatch(r"[0-9a-fA-F]{3,6}", cand):
                is_color = True
            if is_color:
                fcolor = tokens[idx]
                idx += 1
            elif cand == "fade":
                fade = "fade"
                idx += 1
                if len(tokens) > idx:
                    cand2 = tokens[idx].lower()
                    if cand2.startswith("#") or cand2 in known_colors or _re.fullmatch(r"[0-9a-fA-F]{3,6}", cand2):
                        fcolor = tokens[idx]
                        idx += 1

        # remaining tokens form gif_name (join with _)
        if len(tokens) > idx:
            # if fade was "none" and token looks like fade, handle
            remaining = tokens[idx:]
            # if first remaining is fade literal and fade still none, treat as fade
            if remaining and remaining[0].lower() == "fade" and fade == "none":
                fade = "fade"
                remaining = remaining[1:]
                if remaining and remaining[0].lower() in ("in","out"):
                    fade = remaining[0].lower()
                    remaining = remaining[1:]
                # next may be color
                if remaining and (remaining[0].startswith("#") or remaining[0].lower() in known_colors):
                    fcolor = remaining[0]
                    remaining = remaining[1:]
            if remaining:
                gif_name = "_".join(remaining)
            # also handle case where original args had no direction but first token was name
            # If tokens length ==1 and direction=="in" and fade=="none" and that token not color/fade/in/out -> treat as gif_name
            if len(tokens) == 1 and tokens[0].lower() not in ("in","out","fade") and tokens[0].lower() not in known_colors and not tokens[0].startswith("#"):
                gif_name = tokens[0]
                direction = "in"
                fade = "none"
                fcolor = "black"

        # legacy compatibility: if caller used old positional style with 4 args, the shlex parsing above handles it
        # Ensure lowercase
        direction = direction.lower()
        fade = fade.lower()
        fcolor = fcolor.lower()

        async with ctx.typing():
            images = await get_image_from_ctx(ctx, all_images=True)
            if not images:
                return await ctx.send("Reply to an image to use this command.")

            default_zoom, max_zoom, num_steps = 1.0, 1.2, 30
            step_size = (max_zoom - default_zoom) / num_steps
            bg_rgb = (255, 255, 255, 255) if fcolor == "white" else (0, 0, 0, 255)
            # support hex fcolor
            if fcolor.startswith("#") or _re.fullmatch(r"[0-9a-fA-F]{6}", fcolor) or _re.fullmatch(r"[0-9a-fA-F]{3}", fcolor):
                try:
                    from PIL import ImageColor
                    c = fcolor if fcolor.startswith("#") else f"#{fcolor}"
                    rgb = ImageColor.getrgb(c)
                    bg_rgb = (rgb[0], rgb[1], rgb[2], 255)
                except Exception:
                    bg_rgb = (0,0,0,255)
            multi = len(images) > 1

            for idx, (img_bytes, _) in enumerate(images, start=1):
                async with self._pil_sem:
                    data = await asyncio.to_thread(_process_zoom_gif, img_bytes, direction, fade, bg_rgb)
                if len(data) > 25 * 1024 * 1024:
                    await ctx.send("-# gif too large, try a smaller source image")
                    continue
                ioB = io.BytesIO(data)
                suffix = "" if idx == 1 else f"_{idx}"
                file = discord.File(fp=ioB, filename=f"{gif_name}{suffix}.gif")
                if multi:
                    await ctx.send(file=file)
                else:
                    await ctx.reply(file=file)
            if multi:
                await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")

    # ─────────────────────────────────────────────────────────
    # .bouncegif — bounce with easing
    # ─────────────────────────────────────────────────────────
    @commands.command(name='bouncegif')
    @help_meta(
        usage="`.bouncegif [name]`",
        desc="Creates a bouncing animation with easing for every attached image.",
        section="Image",
        examples=[".bouncegif", ".bouncegif mybounce"],
        params=[
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple GIFs "
             "(suffixed _2, _3, ...). 10s cooldown between uses.",
    )
    async def bouncegif_cmd(self, ctx, name: str = "bounce"):
        if await self._cooldown(ctx):
            return

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("-# attach or reply to an image")

                multi = len(images) > 1
                for idx, (image_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        data = await asyncio.to_thread(_process_bounce_gif, image_bytes)
                    if len(data) > 25 * 1024 * 1024:
                        await ctx.send("-# gif too large")
                        continue
                    ioB = io.BytesIO(data)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{name}{suffix}.gif")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .textgif — font-shifting text animation
    # ─────────────────────────────────────────────────────────
    @commands.command(name='textgif')
    @help_meta(
        usage="`.textgif [speed] [repetition] <text>`",
        desc="creates a gif of text shifting fonts",
        section="Image",
        examples=[".textgif hello", ".textgif 0.2 15 grand blue dreaming"],
        params=[
            {"name": "speed", "type": "float", "required": False, "desc": "frame duration in s (0.05-2.0, default 0.3)"},
            {"name": "repetition", "type": "int", "required": False, "desc": "frame changes count (2-30, default 20)"},
            {"name": "text", "type": "str", "required": True, "desc": "text to animate (max 50 chars)"},
        ],
        note="generates a gif of text shifting across available fonts. 10s cooldown between uses.",
    )
    async def textgif_cmd(self, ctx, *, args: str = ""):
        if await self._cooldown(ctx):
            return

        import shlex as _shlex
        try:
            tokens = _shlex.split(args) if args else []
        except ValueError:
            tokens = args.split() if args else []

        speed = 0.3
        repetition = 20
        text = ""

        if len(tokens) >= 2:
            try:
                s = float(tokens[0])
                if 0.05 <= s <= 2.0:
                    if len(tokens) >= 3 and tokens[1].isdigit() and 2 <= int(tokens[1]) <= 30:
                        speed = s
                        repetition = int(tokens[1])
                        text = " ".join(tokens[2:])
                    else:
                        speed = s
                        text = " ".join(tokens[1:])
                else:
                    text = " ".join(tokens)
            except ValueError:
                text = " ".join(tokens)
        elif len(tokens) == 1:
            text = tokens[0]

        text = text.strip()
        if not text:
            return await ctx.send("provide some text to animate")

        text = text[:50]

        async with ctx.typing():
            try:
                async with self._pil_sem:
                    buffer = await asyncio.to_thread(
                        generate_textgif_sync, text, speed, repetition
                    )
                file = discord.File(fp=buffer, filename="you_should_read_grand_blue_dreaming.gif")
                await ctx.reply(file=file)
            except Exception as e:
                log.warning(f"textgif error: {e}")
                await ctx.send("failed to generate gif")

    # ─────────────────────────────────────────────────────────
    # .upscale — upscale image by factor
    # ─────────────────────────────────────────────────────────
    @commands.command(name='upscale')
    @help_meta(
        usage="`.upscale [factor] [name]`",
        desc="Upscales every attached image by a given factor (1x to 6x).",
        section="Image",
        examples=[".upscale", ".upscale 2", ".upscale 4 hq"],
        params=[
            {"name": "factor", "type": "int", "required": False, "desc": "Upscale factor (1-6, default 2)."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple outputs "
             "(suffixed _2, _3, ...). 10s cooldown between uses.",
    )
    async def upscale_cmd(self, ctx, *, args: str = ""):
        if await self._cooldown(ctx):
            return
        # flexible parsing: first token numeric -> factor, rest -> name ; if first token non-numeric -> treat as name with default factor
        import shlex as _shlex
        try:
            tokens = _shlex.split(args) if args else []
        except ValueError:
            tokens = args.split() if args else []
        factor_str = "2x"
        gif_name = "You_Should_Read_Grand_Blue_Dreaming"
        if tokens:
            first = tokens[0].lower().replace("x","")
            if first.isdigit():
                factor_str = tokens[0]
                if len(tokens) > 1:
                    gif_name = "_".join(tokens[1:])
            else:
                # first token is name, use default factor
                gif_name = "_".join(tokens)
                factor_str = "2x"

        try:
            factor_int = int(factor_str.lower().replace("x", ""))
        except ValueError:
            return await ctx.send("factor needs to be a number like `2x`.")
        if not 1 <= factor_int <= 6:
            return await ctx.send("Please use a factor between 1 and 6.")

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("Reply to an image to use this command.")

                multi = len(images) > 1
                for idx, (img_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        res_bytes = await asyncio.to_thread(_process_upscale, img_bytes, factor_int)
                    if res_bytes is None:
                        await ctx.send(f"Skipping image {idx}: too large for discord bro.")
                        continue
                    if len(res_bytes) > 25 * 1024 * 1024:
                        await ctx.send("-# result too large, try smaller factor")
                        continue
                    ioB = io.BytesIO(res_bytes)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{gif_name}{suffix}_{factor_int}x.png")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .downscale — shrink image by factor
    # ─────────────────────────────────────────────────────────
    @commands.command(name='downscale')
    @help_meta(
        usage="`.downscale [factor] [name]`",
        desc="Shrinks every attached image by a given factor.",
        section="Image",
        examples=[".downscale", ".downscale 2", ".downscale 3 small"],
        params=[
            {"name": "factor", "type": "int", "required": False, "desc": "Downscale divisor (default 2)."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple outputs. "
             "10s cooldown between uses.",
    )
    async def downscale_cmd(self, ctx, *, args: str = ""):
        if await self._cooldown(ctx):
            return
        import shlex as _shlex
        try:
            tokens = _shlex.split(args) if args else []
        except ValueError:
            tokens = args.split() if args else []
        factor_str = "2x"
        gif_name = "You_Should_Read_Grand_Blue_Dreaming"
        if tokens:
            first = tokens[0].lower().replace("x","")
            if first.isdigit():
                factor_str = tokens[0]
                if len(tokens) > 1:
                    gif_name = "_".join(tokens[1:])
            else:
                gif_name = "_".join(tokens)
                factor_str = "2x"

        try:
            factor_int = int(factor_str.lower().replace("x", ""))
        except ValueError:
            return await ctx.send("factor needs to be a number like `2x`.")
        if not 1 <= factor_int <= 6:
            return await ctx.send("Please use a factor between 1 and 6.")

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("Reply to an image to use this command.")

                multi = len(images) > 1
                for idx, (img_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        res_bytes = await asyncio.to_thread(_process_downscale, img_bytes, factor_int)
                    ioB = io.BytesIO(res_bytes)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{gif_name}{suffix}_{factor_int}x.png")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .lowquality — crunch quality (pixelated cursed look)
    # ─────────────────────────────────────────────────────────
    @commands.command(name='lowquality')
    @help_meta(
        usage="`.lowquality [factor] [name]`",
        desc="Drastically reduces image quality on every attached image for a cursed pixelated look.",
        section="Image",
        examples=[".lowquality", ".lowquality 10", ".lowquality 5 crunchy"],
        params=[
            {"name": "factor", "type": "int", "required": False,
             "desc": "Quality reduction factor (1-10, default 4). Higher = worse quality."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple outputs. "
             "10s cooldown between uses.",
    )
    async def lowquality_cmd(self, ctx, factor: str = "4x", gif_name: str = None):
        if await self._cooldown(ctx):
            return
        if not gif_name:
            gif_name = "You_Should_Read_Grand_Blue_Dreaming"

        try:
            factor_int = int(factor.lower().replace("x", ""))
        except ValueError:
            return await ctx.send("factor needs to be a number like `4x`.")
        if not 1 <= factor_int <= 10:
            return await ctx.send("Please use a factor between 1 and 10.")

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("Reply to an image to use this command.")

                multi = len(images) > 1
                for idx, (img_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        res_bytes = await asyncio.to_thread(_process_lowquality, img_bytes, factor_int)
                    ioB = io.BytesIO(res_bytes)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{gif_name}{suffix}_{factor_int}x.png")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .bar — add colored bar/border to image
    # ─────────────────────────────────────────────────────────
    @commands.command(name='bar')
    @help_meta(
        usage="`.bar [type] [color] [size] [name]`",
        desc="Adds a coloured bar or border to every attached image.",
        section="Image",
        examples=[".bar", ".bar top red", ".bar bottom #FF0000 50"],
        params=[
            {"name": "type", "type": "str", "required": False,
             "desc": "Bar position: `horizontal`, `vertical`, `top`, `bottom`, `left`, `right`. Defaults to horizontal."},
            {"name": "color", "type": "str", "required": False, "desc": "Colour (hex or name). Defaults to black."},
            {"name": "size", "type": "int", "required": False, "desc": "Bar thickness in pixels (default 40)."},
            {"name": "name", "type": "str", "required": False, "desc": "Optional base output filename."},
        ],
        note="Attach or reply with images. Multiple images produce multiple outputs.",
    )
    async def bar_cmd(self, ctx, type: str = "horizontal", color: str = "black",
                      bar_size: int = 40, gif_name: str = None):
        if not gif_name:
            gif_name = "You_Should_Read_Grand_Blue_Dreaming"

        type = type.lower()
        color = color.lower()

        VALID_TYPES = ["horizontal", "vertical", "top", "bottom", "right", "left"]
        # support hex colors as well as presets
        COLORS_DICT = {
            "red": "#FF0000", "green": "#00FF00", "blue": "#0000FF",
            "white": "#FFFFFF", "black": "#000000", "yellow": "#FFFF00",
            "cyan": "#00FFFF", "magenta": "#FF00FF",
        }

        if type not in VALID_TYPES:
            return await ctx.send(f"Invalid type! Use: {', '.join(VALID_TYPES)}")
        # flexible color check
        hex_color = None
        if color in COLORS_DICT:
            hex_color = COLORS_DICT[color]
        else:
            # try hex parsing: allow #FF0000, FF0000, #F00 etc
            try:
                from PIL import ImageColor
                c_str = color if color.startswith("#") else f"#{color}"
                # validate via ImageColor
                ImageColor.getrgb(c_str)
                hex_color = c_str
                if not hex_color.startswith("#"):
                    hex_color = f"#{hex_color}"
            except Exception:
                return await ctx.send(f"Invalid color! Use hex (#FF0000) or: {', '.join(COLORS_DICT.keys())}")
        if not 1 <= bar_size <= 500:
            return await ctx.send("Keep the bar size between 1 and 500.")

        async with ctx.typing():
            try:
                images = await get_image_from_ctx(ctx, all_images=True)
                if not images:
                    return await ctx.send("No image found in that message.")

                multi = len(images) > 1
                for idx, (img_bytes, _) in enumerate(images, start=1):
                    async with self._pil_sem:
                        res_bytes = await asyncio.to_thread(_process_bar, img_bytes, hex_color, bar_size, type)
                    ioB = io.BytesIO(res_bytes)
                    suffix = "" if idx == 1 else f"_{idx}"
                    file = discord.File(fp=ioB, filename=f"{gif_name}{suffix}.png")
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                if multi:
                    await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")
            except Exception as e:
                await ctx.send(f"-# error: {str(e)[:100]}")

    # ─────────────────────────────────────────────────────────
    # .thisu — POV overlay effect
    # ─────────────────────────────────────────────────────────
    @commands.command(name='thisu')
    @help_meta(
        usage="`.thisu`",
        desc="Applies a POV overlay effect to every attached image or GIF.",
        section="Image",
        examples=[".thisu"],
        params=[],
        note="Attach or reply with images. Multiple images produce multiple outputs "
             "(suffixed _2, _3, ...). Uses a first-person POV border effect. "
             "10s cooldown between uses.",
    )
    async def thisu_cmd(self, ctx):
        if await self._cooldown(ctx):
            return

        images = await get_image_from_ctx(ctx, all_images=True)
        if not images:
            return await ctx.send("You gotta give me an image or reply to one, fam.")

        multi = len(images) > 1
        async with ctx.typing():
            for idx, (img_bytes, is_gif) in enumerate(images, start=1):
                try:
                    async with self._pil_sem:
                        file = await asyncio.to_thread(self._process_thisu, img_bytes, is_gif)
                    if file is None:
                        await ctx.send(f"Failed to process image {idx}: POV asset missing.")
                        continue
                    if multi:
                        suffix = f"_{idx}"
                        name, ext = file.filename.rsplit(".", 1)
                        file.filename = f"{name}{suffix}.{ext}"
                    if multi:
                        await ctx.send(file=file)
                    else:
                        await ctx.reply(file=file)
                except Exception as e:
                    log.warning(f"thisu command error image {idx}: {e}")
                    await ctx.send(f"Something went wrong processing image {idx}.")
            if multi:
                await ctx.send(f"{ctx.author.mention} Done — {len(images)} images processed!")

    def _process_thisu(self, img_bytes: bytes, is_gif: bool) -> discord.File | None:
        """Synchronous CPU-bound processing for the POV mask overlay."""
        pov_mask = _get_pov_mask()
        if pov_mask is None:
            return None

        def apply_mask(frame: Image.Image) -> Image.Image:
            frame = frame.convert("RGBA")
            fw, fh = frame.size
            pw, ph = pov_mask.size
            scale = max(fw / pw, fh / ph)
            new_pw = int(pw * scale)
            new_ph = int(ph * scale)
            scaled_mask = pov_mask.resize((new_pw, new_ph), Image.Resampling.LANCZOS)
            x_offset = (new_pw - fw) // 2
            y_offset = (new_ph - fh) // 2
            # vectorized mask via PIL instead of per-pixel loops
            # crop scaled mask to frame size
            cropped = scaled_mask.crop((x_offset, y_offset, x_offset + fw, y_offset + fh))
            # binary mask: keep frame where cropped alpha == 255
            alpha = cropped.split()[3]
            # create binary: 255 where opaque else 0
            binary_mask = alpha.point(lambda p: 255 if p == 255 else 0, mode="L")
            # apply: paste frame onto transparent using binary mask
            result = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
            result.paste(frame, (0, 0), mask=binary_mask)
            # For edge where mask semi-transparent? original sets to transparent if <255, so binary is correct
            return result

        MAX_GIF_FRAMES = 60
        output_buffer = io.BytesIO()
        if is_gif:
            with Image.open(io.BytesIO(img_bytes)) as input_gif:
                frames = []
                durations = []
                w, h = input_gif.size
                if w <= 0 or h <= 0 or (w * h) > MAX_INPUT_PIXELS:
                    raise ValueError("image dimensions exceed safe limits")
                need_resize = max(w, h) > 360
                if need_resize:
                    scale = 360.0 / max(w, h)
                    target_size = (max(1, int(w * scale)), max(1, int(h * scale)))

                n_frames = getattr(input_gif, "n_frames", 1)
                if n_frames > MAX_GIF_FRAMES:
                    target_indices = [int(i * n_frames / MAX_GIF_FRAMES) for i in range(MAX_GIF_FRAMES)]
                    duration_factor = n_frames / float(MAX_GIF_FRAMES)
                    for idx in target_indices:
                        input_gif.seek(idx)
                        frame = input_gif.copy()
                        if need_resize:
                            frame = frame.resize(target_size, Image.Resampling.LANCZOS)
                        frame = frame.convert("RGBA")
                        orig_dur = input_gif.info.get("duration", 100) or 100
                        durations.append(max(20, int(orig_dur * duration_factor)))
                        frames.append(apply_mask(frame))
                else:
                    for frame in ImageSequence.Iterator(input_gif):
                        if need_resize:
                            frame = frame.resize(target_size, Image.Resampling.LANCZOS)
                        dur = frame.info.get("duration", 100) or 100
                        frame = frame.convert("RGBA")
                        durations.append(dur)
                        frames.append(apply_mask(frame))

            if len(frames) > 1:
                frames[0].save(
                    output_buffer, format="GIF", save_all=True,
                    append_images=frames[1:], duration=durations, loop=0, disposal=2,
                )
            else:
                frames[0].save(output_buffer, format="GIF", duration=durations[0], loop=0)
            filename = "this_u.gif"
        else:
            with Image.open(io.BytesIO(img_bytes)) as input_image:
                w, h = input_image.size
                if w <= 0 or h <= 0 or (w * h) > MAX_INPUT_PIXELS:
                    raise ValueError("image dimensions exceed safe limits")
                if max(w, h) > 360:
                    scale = 360.0 / max(w, h)
                    target_size = (max(1, int(w * scale)), max(1, int(h * scale)))
                    input_image = input_image.resize(target_size, Image.Resampling.LANCZOS)
                final_image = apply_mask(input_image)
            final_image.save(output_buffer, format="PNG")
            filename = "this_u.png"

        output_buffer.seek(0)
        return discord.File(output_buffer, filename=filename)


async def setup(bot: commands.Bot):
    await bot.add_cog(GifEditorCog(bot))
