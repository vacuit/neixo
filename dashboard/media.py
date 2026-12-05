# dashboard/media.py
import re
from urllib.parse import urlparse

from utils import fetch_safe_url, is_safe_url, safe_fetch_bytes

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_TENOR_MEDIA_RE = re.compile(
    r'https://(?:media\d*\.tenor\.com|c\.tenor\.com)/[^\s"\'<>]+\.gif[^\s"\'<>]*'
)


def _is_tenor_host(hostname: str | None) -> bool:
    host = (hostname or "").rstrip(".").lower()
    return host == "tenor.com" or host.endswith(".tenor.com")


async def fetch_image(url: str, max_bytes: int = MAX_IMAGE_BYTES) -> bytes | None:
    """Download an image from a verified external URL (max 8 MiB, magic-byte checked)."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    try:
        data, content_type = await fetch_safe_url(url, max_bytes=max_bytes, timeout=15)
        ct_base = content_type.split(";")[0].strip().lower()
        if not (ct_base.startswith("image/") or ct_base == "application/octet-stream"):
            return None
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return data
        if data[:3] == b"\xff\xd8\xff":
            return data
        if data[:4] == b"GIF8":
            return data
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return data
        return None
    except Exception:
        return None


async def resolve_tenor_media(url: str) -> str | None:
    """Resolve a Tenor page or media URL into a direct, SSRF-validated GIF URL."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if not _is_tenor_host(parsed.hostname):
            return None
        if not await is_safe_url(url):
            return None

        raw = await safe_fetch_bytes(
            url,
            max_bytes=MAX_IMAGE_BYTES,
            timeout=10,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        text = raw.decode("utf-8", errors="ignore")
        match = _TENOR_MEDIA_RE.search(text)
        if match:
            candidate = match.group(0)
            cand_parsed = urlparse(candidate)
            if _is_tenor_host(cand_parsed.hostname) and await is_safe_url(candidate):
                return candidate
            return None

        if raw[:4] == b"GIF8":
            return url
        return None
    except Exception:
        return None
