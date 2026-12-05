from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
import time
from urllib.parse import urlparse

import aiohttp
import discord
from PIL import Image, ImageDraw, ImageFilter
from spotify_scraper import SpotifyClient as SpotifyScraper

from neixoconfig import Neixoemojis
from utils import get_embed_color, safe_fetch_bytes

log = logging.getLogger(__name__)

def _load_font(size: int, bold: bool = False):
    from cogs.serverstats import _load_font as _serverstats_load_font

    return _serverstats_load_font(size, bold=bold)

# ── CONSTANTS ─────────────────────────────────────────────────

SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")
if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
    log.warning("Spotify credentials not configured — Spotify commands will fail with friendly error")
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"

SPOTIFY_TRACK_RE = re.compile(r"spotify\.com/track/([A-Za-z0-9]+)")
SPOTIFY_PLAYLIST_RE = re.compile(r"spotify\.com/playlist/([A-Za-z0-9]+)")
SPOTIFY_ALBUM_RE = re.compile(r"spotify\.com/album/([A-Za-z0-9]+)")
SOUNDCLOUD_RE = re.compile(r"soundcloud\.com/")
BANDCAMP_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)?bandcamp\.com/(?:track|album)/", re.IGNORECASE)
SPOTIFY_URL_RE = re.compile(r"spotify\.com/(?:track|album|playlist)/[A-Za-z0-9]+", re.IGNORECASE)  # kept for compat

# GENIUS_API deprecated fallback (kept for backwards compat, not used)
GENIUS_ACCESS_TOKEN = os.getenv("GENIUS_ACCESS_TOKEN", "")
GENIUS_API_BASE = "https://api.genius.com"

SPOTIFY_PLAYLIST_CAP = 100
MAX_TRACK_DURATION_MS = 30 * 60 * 1000
SPOTIFY_BATCH_SIZE = 5
SEARCH_RETRIES = 2
SEARCH_RETRY_DELAY = 0.5

GENRE_MAP = {
    "phonk": "37i9dQZF1DWWY64wDtewQt",
    "hindi_romantic": "0zc6Hq9OIAengtGG6a3lfs",
    "hindi_sad": "45Jl6Uuj7HVwYrpFwQM0Zs",
    "english": "37i9dQZF1DXcBWIGoYBM5M",
    "viral": "37i9dQZF1DX82GYyH4GL4U",
}

# ── HELPERS ───────────────────────────────────────────────────

def _color_for(source) -> int:
    try:
        if isinstance(source, int):
            return get_embed_color(source)
        gid = getattr(source, "guild_id", None)
        if gid:
            return get_embed_color(gid)
        guild = getattr(source, "guild", None)
        if guild is not None:
            return get_embed_color(guild.id)
    except Exception:
        pass
    return get_embed_color(None)


def _crop_sync(raw_bytes: bytes) -> io.BytesIO:
    with Image.open(io.BytesIO(raw_bytes)) as im:
        im = im.convert("RGB")
        w, h = im.size
        min_dim = min(w, h)
        left = (w - min_dim) // 2
        top = (h - min_dim) // 2
        cropped = im.crop((left, top, left + min_dim, top + min_dim))
        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        buf.seek(0)
        return buf


async def process_thumbnail_to_square(raw_bytes: bytes) -> io.BytesIO | None:
    if not raw_bytes or len(raw_bytes) > 8 * 1024 * 1024:
        return None
    try:
        return await asyncio.to_thread(_crop_sync, raw_bytes)
    except Exception as e:
        log.warning("process_thumbnail_to_square failed: %s", e)
        return None


def _ok_embed(desc: str, source=None) -> discord.Embed:
    return discord.Embed(
        description=f"-# {Neixoemojis.get('check')} | {desc}",
        color=_color_for(source),
    )

def _err_embed(desc: str, source=None) -> discord.Embed:
    return discord.Embed(
        description=f"-# {Neixoemojis.get('error')} | {desc}",
        color=_color_for(source),
    )

def _fmt_time(ms: int) -> str:
    s = ms // 1000
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"

def _progress_bar(position: int, length: int, width: int = 20) -> str:
    if not length:
        return "░" * width
    filled = int((position / length) * width)
    filled = max(0, min(width, filled))
    return "█" * filled + "░" * (width - filled)

async def _edit_progress(msg: discord.Message, done: int, total: int, label: str):
    bar = _progress_bar(done, total)
    try:
        await msg.edit(content=f"-# `{bar}` {done}/{total} — {label}")
    except discord.HTTPException:
        pass

def _is_track_allowed(track) -> tuple[bool, str]:
    if track is None:
        return False, "no track."
    if getattr(track, "is_stream", False):
        return False, "live streams aren't supported."
    length = getattr(track, "length", 0) or 0
    if length <= 0:
        return False, "track has no duration metadata."
    if length > MAX_TRACK_DURATION_MS:
        return False, (
            f"track is too long ({_fmt_time(length)}). "
            f"max is {_fmt_time(MAX_TRACK_DURATION_MS)}."
        )
    return True, ""


def _is_bandcamp_url(value: str) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path.lower()
    try:
        port = parsed.port
    except ValueError:
        return False
    # allow http as bandcamp redirects, but reject non-standard ports except 80/443
    if parsed.scheme not in ("http", "https"):
        return False
    if port is not None and port not in (80, 443):
        return False
    return (
        (host == "bandcamp.com" or host.endswith(".bandcamp.com"))
        and (path.startswith("/track/") or path.startswith("/album/"))
        and parsed.username is None
        and parsed.password is None
    )


def _is_spotify_url(value: str) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path.lower()
    try:
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if port is not None and port not in (80, 443):
        return False
    return (
        (host == "spotify.com" or host.endswith(".spotify.com"))
        and (
            path.startswith("/track/")
            or path.startswith("/album/")
            or path.startswith("/playlist/")
        )
        and parsed.username is None
        and parsed.password is None
        and port is None
    )


_bandcamp_cache: dict[str, tuple[float, str | None]] = {}
_BANDCAMP_TTL = 3600
_BANDCAMP_MAX_CACHE = 256


def _set_bandcamp_cache(query: str, now: float, val: str | None) -> None:
    if len(_bandcamp_cache) >= _BANDCAMP_MAX_CACHE:
        expired = [k for k, (ts, _) in _bandcamp_cache.items() if now - ts >= _BANDCAMP_TTL]
        for k in expired:
            _bandcamp_cache.pop(k, None)
        while len(_bandcamp_cache) >= _BANDCAMP_MAX_CACHE:
            _bandcamp_cache.pop(next(iter(_bandcamp_cache)), None)
    _bandcamp_cache[query] = (now, val)


async def _search_bandcamp(query: str) -> str | None:
    query = " ".join((query or "").split())[:200]
    if not query:
        return None
    # cache check
    now = time.monotonic()
    if query in _bandcamp_cache:
        ts, val = _bandcamp_cache[query]
        if now - ts < _BANDCAMP_TTL:
            return val
    search_query = f"site:bandcamp.com/track OR site:bandcamp.com/album {query}"
    try:
        def _do_ddgs():
            from ddgs import DDGS
            return list(DDGS(timeout=8).text(search_query, max_results=5))
        results = await asyncio.to_thread(_do_ddgs)
    except Exception as e:
        log.warning("Bandcamp search failed: %s", e)
        _set_bandcamp_cache(query, now, None)
        return None

    for result in results:
        if not isinstance(result, dict):
            continue
        for key in ("href", "url"):
            candidate = result.get(key)
            if _is_bandcamp_url(candidate):
                val = candidate.split("#", 1)[0]
                _set_bandcamp_cache(query, now, val)
                return val
    _set_bandcamp_cache(query, now, None)
    return None

# ── SPOTIFY CLIENT ────────────────────────────────────────────

class SpotifyClient:
    def __init__(self) -> None:
        self._token: str | None = None
        self._expires: float = 0.0
        self._session: aiohttp.ClientSession | None = None
        self._lock = asyncio.Lock()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _ensure_token(self) -> None:
        if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
            raise RuntimeError("Spotify not configured — set SPOTIFY_CLIENT_ID/SECRET")
        async with self._lock:
            if self._token and time.monotonic() < self._expires - 5:  # 5s skew margin
                return
            # double-check after acquiring lock in case another task refreshed
            if self._token and time.monotonic() < self._expires - 5:
                return
            session = await self._get_session()
            creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode()).decode()
            headers = {
                "Authorization": f"Basic {creds}",
                "Content-Type": "application/x-www-form-urlencoded",
            }
            data = {"grant_type": "client_credentials"}
            async with session.post(SPOTIFY_TOKEN_URL, headers=headers, data=data) as r:
                if r.status != 200:
                    raise RuntimeError(f"Spotify token fetch failed: {r.status}")
                body = await r.json()
                self._token = body["access_token"]
                self._expires = time.monotonic() + body["expires_in"] - 30

    async def _get(self, path: str) -> dict:
        await self._ensure_token()
        session = await self._get_session()
        headers = {"Authorization": f"Bearer {self._token}"}
        async with session.get(f"{SPOTIFY_API_BASE}{path}", headers=headers) as r:
            if r.status != 200:
                raise RuntimeError(f"Spotify API error {r.status}: {path}")
            return await r.json()

    async def get_track(self, track_id: str) -> list[str]:
        data = await self._get(f"/tracks/{track_id}")
        name = data["name"]
        artists = ", ".join(a["name"] for a in data["artists"])
        return [f"{artists} - {name}"]

    async def get_album_tracks(self, album_id: str) -> list[str]:
        album_data = await self._get(f"/albums/{album_id}")
        album_artists = ", ".join(a["name"] for a in album_data.get("artists", []))
        tracks = []
        offset = 0
        while len(tracks) < SPOTIFY_PLAYLIST_CAP:
            page = await self._get(
                f"/albums/{album_id}/tracks?limit=50&offset={offset}"
            )
            items = page.get("items", [])
            if not items:
                break
            for item in items:
                artist = ", ".join(a["name"] for a in item.get("artists", [])) or album_artists
                tracks.append(f"{artist} - {item['name']}")
            if len(items) < 50:
                break
            offset += len(items)
        return tracks[:SPOTIFY_PLAYLIST_CAP]

    async def get_playlist_tracks(self, playlist_id: str) -> list[str]:
        # Spotify Feb 2026: playlist items only available for owner/collaborator
        # when using client credentials in Development Mode.
        # Try the deprecated /tracks endpoint (still works for Extended Quota),
        # then fall back to the playlist object which may have items embedded.
        tracks: list[str] = []
        offset = 0
        limit = 50  # new max for /items endpoint
        while len(tracks) < SPOTIFY_PLAYLIST_CAP:
            try:
                data = await self._get(
                    f"/playlists/{playlist_id}/tracks"
                    f"?fields=items(track(name,artists(name)))"
                    f"&limit={limit}&offset={offset}"
                )
            except RuntimeError:
                # /tracks endpoint restricted (Development Mode) — try playlist object with pagination
                # fallback to scraping instead of broken playlist-object offset pagination
                try:
                    scraped = await _scrape_spotify_playlist(f"https://open.spotify.com/playlist/{playlist_id}")
                    if scraped:
                        tracks.extend(scraped)
                        break
                except Exception:
                    pass
                fb_offset = 0
                while len(tracks) < SPOTIFY_PLAYLIST_CAP:
                    data = await self._get(
                        f"/playlists/{playlist_id}/tracks"
                        f"?market=US&fields=items(track(name,artists(name)))"
                        f"&limit={limit}&offset={fb_offset}"
                    )
                    tracks_obj = data.get("tracks") or {}
                    items = tracks_obj.get("items", [])
                    if not items:
                        if fb_offset == 0:
                            log.warning(
                                "Spotify playlist tracks unavailable — app is in Development Mode "
                                "and is not the playlist owner/collaborator. Upgrade to Extended "
                                "Quota Mode at developer.spotify.com to restore playlist support."
                            )
                        break
                    for item in items:
                        t = item.get("track") or item.get("item")
                        if not t:
                            continue
                        name = t.get("name", "")
                        artists = ", ".join(a["name"] for a in t.get("artists", []))
                        if name and artists:
                            tracks.append(f"{artists} - {name}")
                        elif name:
                            tracks.append(name)
                    if len(items) < limit:
                        break
                    fb_offset += limit
                break

            items = data.get("items", [])
            if not items:
                break
            for item in items:
                t = item.get("track")
                if not t:
                    continue
                name = t.get("name", "")
                artists = ", ".join(a["name"] for a in t.get("artists", []))
                if name and artists:
                    tracks.append(f"{artists} - {name}")
                elif name:
                    tracks.append(name)
            if len(items) < limit:
                break
            offset += limit
        return tracks[:SPOTIFY_PLAYLIST_CAP]

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

_spotify = SpotifyClient()

# ── SPOTIFY SCRAPER (playlist fallback) ──────────────────────

async def _scrape_spotify_playlist(url: str) -> list[str]:
    def sync_scrape():
        client = SpotifyScraper()
        try:
            info = client.get_playlist_info(url)
            tracks = []
            for item in info.get("tracks", []):
                name = item.get("name")
                artists = ", ".join(a.get("name", "") for a in item.get("artists", []))
                if name and artists:
                    tracks.append(f"{artists} - {name}")
                elif name:
                    tracks.append(name)
            return tracks
        finally:
            if hasattr(client, "close"):
                client.close()
    return await asyncio.to_thread(sync_scrape)

# ── MUSIC CARD GENERATOR ─────────────────────────────────────

async def _gen_music_card(
    title: str,
    author: str,
    artwork_url: str | None,
    duration: str,
    progress: float = 0.15,
    position_str: str = "",
    session: aiohttp.ClientSession | None = None,
) -> discord.File:
    img_bytes = None
    if artwork_url and isinstance(artwork_url, str):
        clean_url = artwork_url.strip()
        if clean_url.startswith(("http://", "https://")):
            try:
                img_bytes = await safe_fetch_bytes(
                    clean_url,
                    session=session,
                    max_bytes=8 * 1024 * 1024,
                    timeout=10,
                )
            except Exception as e:
                log.warning("Artwork fetch failed: %s, using fallback", e)
                img_bytes = None
    if not img_bytes:
        fallback = Image.new("RGB", (320, 320), (40, 40, 50))
        buf = io.BytesIO()
        fallback.save(buf, format="PNG")
        img_bytes = buf.getvalue()
    # load fonts in main thread to avoid cmap cache race
    try:
        title_font = _load_font(44, bold=True)
        subtitle_font = _load_font(28)
        dur_font = _load_font(24)
    except Exception:
        from cogs.serverstats import _FontSet
        from PIL import ImageFont
        title_font = _FontSet(ImageFont.load_default(), "", [])
        subtitle_font = _FontSet(ImageFont.load_default(), "", [])
        dur_font = _FontSet(ImageFont.load_default(), "", [])
    def _process_image(raw_bytes: bytes) -> io.BytesIO:
        W, H = 1280, 400

        from PIL import ImageOps, ImageEnhance
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                w, h = opened.size
                if w <= 0 or h <= 0 or (w * h) > 25_000_000:
                    raise ValueError("image dimensions out of safe range")
                opened.thumbnail((640, 640))
                art_orig = opened.convert("RGB")
        except Exception:
            art_orig = Image.new("RGB", (320, 320), (40, 40, 50))

        art_bw = ImageOps.grayscale(art_orig).convert("RGB")
        art_bw = ImageEnhance.Brightness(art_bw).enhance(0.70)
        art_bw = ImageEnhance.Contrast(art_bw).enhance(1.15)
        bg = ImageOps.fit(art_bw, (W, H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
        bg = bg.filter(ImageFilter.GaussianBlur(35))
        bg = Image.blend(bg, Image.new("RGB", (W, H), (5, 6, 8)), 0.60)

        grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        grad_draw = ImageDraw.Draw(grad)
        for y in range(H):
            grad_draw.line([(0, y), (W, y)], fill=(0, 0, 0, int(80 * (y / H))))
        bg = Image.alpha_composite(bg.convert("RGBA"), grad)

        art_size = 320
        art2 = art_orig.resize((art_size, art_size)).convert("RGBA")
        mask = Image.new("L", (art_size, art_size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, art_size, art_size), radius=25, fill=255)
        art2.putalpha(mask)
        art_x = W - art_size - 50
        art_y = (H - art_size) // 2
        bg.paste(art2, (art_x, art_y), art2)

        card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        card_draw = ImageDraw.Draw(card)
        gl, gt, gr, gb = 40, 40, art_x - 30, H - 40
        card_draw.rounded_rectangle([gl, gt, gr, gb], radius=35, fill=(0, 0, 0, 110))
        card_draw.rounded_rectangle([gl, gt, gr, gb], radius=35, outline=(255, 255, 255, 45), width=1)
        bg = Image.alpha_composite(bg, card)
        draw = ImageDraw.Draw(bg)

        max_w = gr - 80 - 40

        def trunc(text: str, font) -> str:
            if font.getlength(text) <= max_w:
                return text
            while text:
                if font.getlength(text + "...") <= max_w:
                    return text + "..."
                text = text[:-1]
            return "..."

        title_font.draw(draw, (80, 90), trunc(title, title_font), fill=(255, 255, 255, 250))
        subtitle_font.draw(draw, (80, 150), trunc(author, subtitle_font), fill=(255, 255, 255, 180))
        dur_font.draw(draw, (80, 280), f"{position_str} / {duration}" if position_str else f"duration: {duration}", fill=(255, 255, 255, 160))

        bx, by, bw, bh = 80, 330, max_w, 4
        draw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=2, fill=(255, 255, 255, 50))
        fw = int(bw * max(0.0, min(1.0, progress)))
        draw.rounded_rectangle([bx, by, bx + fw, by + bh], radius=2, fill=(255, 255, 255, 200))
        dx, dy, dr = bx + fw, by + bh // 2, 8
        draw.ellipse([dx - dr + 1, dy - dr + 1, dx + dr + 1, dy + dr + 1], fill=(0, 0, 0, 60))
        draw.ellipse([dx - dr, dy - dr, dx + dr, dy + dr], fill=(255, 255, 255, 255))

        buf = io.BytesIO()
        bg.convert("RGB").save(buf, format="PNG")
        buf.seek(0)
        return buf

    processed_buf = await asyncio.to_thread(_process_image, img_bytes)
    return discord.File(fp=processed_buf, filename="neixomusiccard.png")

# ── LRC PARSER ───────────────────────────────────────────────

_LRC_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]\s*(.*)")

def _parse_lrc(text: str) -> list[tuple[int, str]] | None:
    lines = text.strip().splitlines()
    parsed = []
    total = 0
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        total += 1
        m = _LRC_RE.match(raw)
        if m:
            mins, secs, frac, txt = m.groups()
            ms = int(mins) * 60000 + int(secs) * 1000
            if frac:
                ms += int(frac.ljust(3, "0")[:3])
            parsed.append((ms, txt.strip()))
    if total == 0 or len(parsed) / total < 0.7:
        return None
    parsed.sort(key=lambda x: x[0])
    return parsed
