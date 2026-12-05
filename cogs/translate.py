"""
cogs/translate.py  —  translation via NVIDIA riva-translate-4b-instruct-v2
"""

import asyncio
import logging
import os
import time

import aiohttp
import discord
from discord.ext import commands

from utils import get_embed_color, help_meta

log = logging.getLogger(__name__)

TRANSLATE_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
TRANSLATE_MODEL = "nvidia/riva-translate-4b-instruct-v2"
GROQ_TRANSLATE_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_TRANSLATE_MODEL = "qwen/qwen3.8-27b"

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Language translation tools via Groq LPU and NVIDIA Riva.",
}

# riva language codes (en <-> 36 others)
LANG_CODES = {
    "en": "en",
    "english": "en",
    "cs": "cs",
    "czech": "cs",
    "da": "da",
    "danish": "da",
    "de": "de",
    "german": "de",
    "el": "el",
    "greek": "el",
    "es": "es-ES",
    "es-es": "es-ES",
    "spanish": "es-ES",
    "european spanish": "es-ES",
    "es-us": "es-US",
    "latin spanish": "es-US",
    "latin american spanish": "es-US",
    "fi": "fi",
    "finnish": "fi",
    "fr": "fr",
    "french": "fr",
    "hu": "hu",
    "hungarian": "hu",
    "it": "it",
    "italian": "it",
    "lt": "lt",
    "lithuanian": "lt",
    "lv": "lv",
    "latvian": "lv",
    "nl": "nl",
    "dutch": "nl",
    "no": "no",
    "norwegian": "no",
    "pl": "pl",
    "polish": "pl",
    "pt": "pt-PT",
    "pt-pt": "pt-PT",
    "portuguese": "pt-PT",
    "european portuguese": "pt-PT",
    "pt-br": "pt-BR",
    "brazilian portuguese": "pt-BR",
    "ro": "ro",
    "romanian": "ro",
    "ru": "ru",
    "russian": "ru",
    "sk": "sk",
    "slovak": "sk",
    "sv": "sv",
    "swedish": "sv",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "chinese": "zh-CN",
    "simplified chinese": "zh-CN",
    "zh-tw": "zh-TW",
    "traditional chinese": "zh-TW",
    "ja": "ja",
    "japanese": "ja",
    "hi": "hi",
    "hindi": "hi",
    "ko": "ko",
    "korean": "ko",
    "et": "et",
    "estonian": "et",
    "sl": "sl",
    "slovenian": "sl",
    "bg": "bg",
    "bulgarian": "bg",
    "uk": "uk",
    "ukrainian": "uk",
    "hr": "hr",
    "croatian": "hr",
    "ar": "ar",
    "arabic": "ar",
    "vi": "vi",
    "vietnamese": "vi",
    "tr": "tr",
    "turkish": "tr",
    "id": "id",
    "indonesian": "id",
    "th": "th",
    "thai": "th",
}

DISPLAY = {
    "en": "english", "cs": "czech", "da": "danish", "de": "german",
    "el": "greek", "es-ES": "spanish", "es-US": "latin spanish",
    "fi": "finnish", "fr": "french", "hu": "hungarian", "it": "italian",
    "lt": "lithuanian", "lv": "latvian", "nl": "dutch", "no": "norwegian",
    "pl": "polish", "pt-PT": "portuguese", "pt-BR": "brazilian portuguese",
    "ro": "romanian", "ru": "russian", "sk": "slovak", "sv": "swedish",
    "zh-CN": "simplified chinese", "zh-TW": "traditional chinese",
    "ja": "japanese", "hi": "hindi", "ko": "korean", "et": "estonian",
    "sl": "slovenian", "bg": "bulgarian", "uk": "ukrainian", "hr": "croatian",
    "ar": "arabic", "vi": "vietnamese", "tr": "turkish", "id": "indonesian",
    "th": "thai",
}

DETECT_MODEL = "deepseek-ai/deepseek-v4-flash-0731"

# iso 639-1 -> riva code (detection returns the short code)
_ISO_TO_RIVA = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-tw": "zh-TW",
    "pt": "pt-PT",
    "pt-pt": "pt-PT",
    "pt-br": "pt-BR",
    "es": "es-ES",
    "es-es": "es-ES",
    "es-us": "es-US",
    "en": "en",
    "cs": "cs",
    "da": "da",
    "de": "de",
    "el": "el",
    "fi": "fi",
    "fr": "fr",
    "hu": "hu",
    "it": "it",
    "lt": "lt",
    "lv": "lv",
    "nl": "nl",
    "no": "no",
    "pl": "pl",
    "ro": "ro",
    "ru": "ru",
    "sk": "sk",
    "sv": "sv",
    "ja": "ja",
    "hi": "hi",
    "ko": "ko",
    "et": "et",
    "sl": "sl",
    "bg": "bg",
    "uk": "uk",
    "hr": "hr",
    "ar": "ar",
    "vi": "vi",
    "tr": "tr",
    "id": "id",
    "th": "th",
}

_KEYS = None
_KEY_INDEX = 0


def _load_keys():
    global _KEYS
    if _KEYS is None:
        _KEYS = [
            k for k in (
                os.getenv("NVIDIA_API_KEY_1"),
                os.getenv("NVIDIA_API_KEY_2"),
                os.getenv("NVIDIA_API_KEY_3"),
            )
            if k
        ]
    return _KEYS


def _get_key() -> str | None:
    keys = _load_keys()
    if not keys:
        return None
    return keys[_KEY_INDEX % len(keys)]


def _rotate_key():
    global _KEY_INDEX
    keys = _load_keys()
    if keys:
        _KEY_INDEX = (_KEY_INDEX + 1) % len(keys)


def _get_all_keys() -> list[str]:
    return list(_load_keys())


class Translate(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._guild_sem = asyncio.Semaphore(3)
        self._cooldown_until: dict[str, float] = {}

    def _in_cooldown(self, provider: str) -> bool:
        return time.monotonic() < self._cooldown_until.get(provider, 0.0)

    def _trip_cooldown(self, provider: str, retry_after: str | None = None, default_secs: float = 30.0):
        secs = default_secs
        if retry_after:
            try:
                secs = max(5.0, min(120.0, float(retry_after)))
            except (TypeError, ValueError):
                pass
        until = time.monotonic() + secs
        if until > self._cooldown_until.get(provider, 0.0):
            self._cooldown_until[provider] = until
            log.warning("translate %s 429 cooldown tripped for %.1fs", provider, secs)

    async def cog_load(self):
        self._session = aiohttp.ClientSession()

    async def cog_unload(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    @commands.command(name="translate", aliases=["trans", "tl"])
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.translate <language> <text>`  ·  reply to a message + `.translate [language]`",
        desc="Translates text (English to 36 languages). Replying to a message translates it.",
        section="General",
        examples=[".translate japanese hello there", ".translate from ja this is japanese text"],
        params=[
            {"name": "args", "type": "str", "required": True, "desc": "`<language> <text>` (source is English), `from <language> <text>` (to English), or reply to a message and use `.translate [language]` to translate it (any language → English by default). `.translate langs` for the list."},
        ],
        note="Replying with no args translates the replied message to English. Reply plus `.translate <lang>` goes to that language (source auto-detected).",
    )
    async def translate(self, ctx: commands.Context, *, args: str = None):
        key = _get_key()
        groq_key = os.getenv("GROQ_API_KEY")
        if not key and not groq_key:
            return await ctx.send("-# no translation api key set. can't translate rn")

        # ── replying to a message: translate THAT message ──
        # resolved BEFORE the usage guard so bare `.translate` on a reply works
        replied = await self._resolved_reply_content(ctx.message)
        if replied:
            if not args:
                async with ctx.typing():
                    detected = await self._detect_lang(replied)
                if not detected:
                    return await ctx.send("-# couldn't detect the source language, try `.translate from <lang>`")
                src, tgt, text = detected, "en", replied
            elif args.strip().lower().startswith("from "):
                lang = LANG_CODES.get(args.strip()[5:].strip().lower())
                if not lang:
                    return await ctx.send(f"-# don't know that language. `.translate langs` for the list.")
                src, tgt, text = lang, "en", replied
            else:
                lang = LANG_CODES.get(args.strip().lower())
                if not lang:
                    return await ctx.send(
                        f"-# when replying, the optional arg is the target language (e.g. `.translate japanese`). `.translate langs` for the list."
                    )
                async with ctx.typing():
                    detected = await self._detect_lang(replied)
                if not detected:
                    return await ctx.send("-# couldn't detect the source language, try `.translate from <lang>`")
                src, tgt, text = detected, lang, replied
            direction = f"{src} -> {tgt}"
            async with ctx.typing():
                result = await self._call_translate(src, tgt, text)
            if result is None:
                return await ctx.send("-# translate call failed. try again in a sec")
            # truncate to avoid embed limit
            if len(result) > 4000:
                result = result[:4000]
            embed = discord.Embed(
                description=result,
                color=get_embed_color(ctx.guild.id if ctx.guild else None),
            )
            embed.set_author(name=direction)
            footer = replied[:120] + ("…" if len(replied) > 120 else "")
            embed.set_footer(text=footer)
            return await ctx.send(embed=embed)

        if not args:
            return await ctx.send("-# usage: `.translate <language> <text>` · `.translate from <language> <text>` · or reply to a message + `.translate`")

        if args.strip().lower() == "langs":
            names = ", ".join(sorted(set(DISPLAY.values())))
            return await ctx.send(f"-# supported: {names}")

        # ── normal text translation ──
        parts = args.strip().split(None, 1)
        if parts[0].lower() == "from" and len(parts) > 1:
            inner = parts[1].strip().split(None, 1)
            if len(inner) < 2:
                return await ctx.send("-# usage: `.translate from <language> <text>`")
            lang = LANG_CODES.get(inner[0].lower())
            if not lang:
                return await ctx.send(f"-# don't know `{inner[0]}`. `.translate langs` for the list.")
            src, tgt = lang, "en"
            text = inner[1].strip()
        else:
            lang = LANG_CODES.get(parts[0].lower())
            if not lang:
                return await ctx.send(f"-# don't know `{parts[0]}`. `.translate langs` for the list.")
            if len(parts) < 2 or not parts[1].strip():
                return await ctx.send("-# nothing to translate. `.translate <language> <text>`")
            src, tgt = "en", lang
            text = parts[1].strip()

        if len(text) > 1500:
            text = text[:1499] + "…"
        if len(text) < 1:
            return await ctx.send("-# nothing to translate")

        async with ctx.typing():
            result = await self._call_translate(src, tgt, text)
        if result is None:
            return await ctx.send("-# translate call failed. try again in a sec")

        if len(result) > 4000:
            result = result[:4000]
        embed = discord.Embed(
            description=result,
            color=get_embed_color(ctx.guild.id if ctx.guild else None),
        )
        embed.set_author(name=f"{DISPLAY.get(src, src)} -> {DISPLAY.get(tgt, tgt)}")
        if len(text) > 120:
            footer = text[:120] + "…"
        else:
            footer = text
        embed.set_footer(text=footer)
        await ctx.send(embed=embed)

    async def _detect_lang(self, text: str) -> str | None:
        """Detect the language code of a text snippet (fast Groq call with NVIDIA fallback)."""
        groq_key = os.getenv("GROQ_API_KEY")
        if groq_key and not self._in_cooldown("groq"):
            try:
                session = self._get_session()
                headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
                payload = {
                    "model": GROQ_TRANSLATE_MODEL,
                    "messages": [
                        {"role": "user", "content": f"Reply with ONLY the ISO 639-1 code of the language this text is in. No other text, no punctuation.\nText: {text[:400]}"}
                    ],
                    "max_tokens": 5,
                    "temperature": 0.0,
                }
                async with self._guild_sem:
                    async with session.post(GROQ_TRANSLATE_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                        if resp.status == 429:
                            self._trip_cooldown("groq", resp.headers.get("Retry-After"))
                        elif resp.status == 200:
                            data = await resp.json()
                            code = data["choices"][0]["message"]["content"].strip().lower()[:5]
                            norm = code.strip().lower()
                            mapped = _ISO_TO_RIVA.get(norm)
                            if mapped:
                                return mapped
                            base = norm.split("-")[0].split("_")[0]
                            mapped2 = _ISO_TO_RIVA.get(base)
                            if mapped2:
                                return mapped2
                            if norm in DISPLAY or norm in LANG_CODES.values():
                                return norm
                            if base in DISPLAY or base in LANG_CODES.values():
                                return base
            except Exception as e:
                log.warning("groq detect failed, falling back to nvidia: %s", e)

        keys = _get_all_keys()
        if not keys or self._in_cooldown("nvidia"):
            return None
        payload = {
            "model": DETECT_MODEL,
            "messages": [
                {"role": "user", "content": (
                    "Reply with ONLY the ISO 639-1 code of the language this text is in. "
                    "No other text, no punctuation.\nText: " + text[:400]
                )},
            ],
            "max_tokens": 5,
            "temperature": 0.0,
        }
        last_exc = None
        saw_429 = False
        last_retry_after: str | None = None
        async with self._guild_sem:
            for attempt, key in enumerate(keys):
                headers = {
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                }
                try:
                    session = self._get_session()
                    async with session.post(TRANSLATE_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        if resp.status == 429:
                            saw_429 = True
                            last_retry_after = resp.headers.get("Retry-After")
                            log.warning("translate detect 429 on key %d, rotating", attempt)
                            body = (await resp.read())[:200]
                            log.warning("detect 429 body: %s", body)
                            continue
                        if resp.status != 200:
                            body = (await resp.read())[:200]
                            log.warning("detect failed status=%s body=%s", resp.status, body)
                            continue
                        data = await resp.json()
                    code = data["choices"][0]["message"]["content"].strip().lower()[:5]
                    norm = code.strip().lower()
                    mapped = _ISO_TO_RIVA.get(norm)
                    if mapped:
                        return mapped
                    base = norm.split("-")[0].split("_")[0]
                    mapped2 = _ISO_TO_RIVA.get(base)
                    if mapped2:
                        return mapped2
                    if norm in DISPLAY or norm in LANG_CODES.values():
                        return norm
                    if base in DISPLAY or base in LANG_CODES.values():
                        return base
                    return _ISO_TO_RIVA.get(base, base)
                except Exception as e:
                    last_exc = e
                    log.warning("detect error attempt %d: %s", attempt, e)
                    continue
        if saw_429:
            self._trip_cooldown("nvidia", last_retry_after)
        if last_exc:
            log.warning("detect all keys failed: %s", last_exc)
        return None

    async def _resolved_reply_content(self, message: discord.Message) -> str | None:
        if not message.reference:
            return None
        ref = message.reference.resolved
        if isinstance(ref, discord.Message):
            if ref.content and ref.content.strip():
                return ref.content.strip()[:1500]
            if getattr(ref, "attachments", None):
                if ref.attachments:
                    pass
            if getattr(ref, "embeds", None) and ref.embeds:
                for e in ref.embeds:
                    if e.description and e.description.strip():
                        return e.description.strip()[:1500]
                    if e.title and e.title.strip():
                        return e.title.strip()[:1500]
        if message.reference.message_id and message.guild:
            try:
                ref = await message.channel.fetch_message(message.reference.message_id)
                if ref.content and ref.content.strip():
                    return ref.content.strip()[:1500]
                if getattr(ref, "embeds", None) and ref.embeds:
                    for e in ref.embeds:
                        if e.description and e.description.strip():
                            return e.description.strip()[:1500]
                        if e.title and e.title.strip():
                            return e.title.strip()[:1500]
            except discord.HTTPException:
                pass
        return None

    async def _call_translate(self, src: str, tgt: str, text: str) -> str | None:
        groq_key = os.getenv("GROQ_API_KEY")
        if groq_key and not self._in_cooldown("groq"):
            try:
                session = self._get_session()
                headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
                target_name = DISPLAY.get(tgt, tgt)
                payload = {
                    "model": GROQ_TRANSLATE_MODEL,
                    "messages": [
                        {
                            "role": "system",
                            "content": f"You are a professional, idiomatic translator. Translate the text into natural, fluent {target_name}. Output ONLY the direct translation. Do not include quotes, markdown notes, or explanations.",
                        },
                        {"role": "user", "content": text},
                    ],
                    "max_tokens": 1024,
                    "temperature": 0.2,
                }
                async with self._guild_sem:
                    async with session.post(GROQ_TRANSLATE_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        if resp.status == 429:
                            self._trip_cooldown("groq", resp.headers.get("Retry-After"))
                        elif resp.status == 200:
                            data = await resp.json()
                            translated = data["choices"][0]["message"]["content"].strip()
                            if translated:
                                return translated
                        else:
                            log.warning("groq translate returned status %s, falling back to nvidia", resp.status)
            except Exception as e:
                log.warning("groq translate error, falling back to nvidia: %s", e)

        keys = _get_all_keys()
        if not keys or self._in_cooldown("nvidia"):
            return None
        payload = {
            "model": TRANSLATE_MODEL,
            "messages": [
                {"role": "system", "content": f"{src}-{tgt}"},
                {"role": "user", "content": text},
            ],
            "max_tokens": 2048,
            "temperature": 0.0,
        }
        saw_429 = False
        last_retry_after: str | None = None
        async with self._guild_sem:
            for attempt, key in enumerate(keys):
                headers = {
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                }
                try:
                    session = self._get_session()
                    async with session.post(TRANSLATE_URL, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                        if resp.status == 429:
                            saw_429 = True
                            last_retry_after = resp.headers.get("Retry-After")
                            log.warning("translate 429 on key %d, rotating", attempt)
                            body = (await resp.read())[:200]
                            log.warning("translate 429 body: %s", body)
                            # try next key
                            if attempt < len(keys) - 1:
                                await asyncio.sleep(0.5 * (attempt + 1))
                                continue
                            else:
                                self._trip_cooldown("nvidia", last_retry_after)
                                return None
                        if resp.status != 200:
                            log.warning("translate failed: status=%s body=%s", resp.status, (await resp.read())[:200])
                            # try next key on 5xx?
                            if 500 <= resp.status < 600 and attempt < len(keys) - 1:
                                continue
                            return None
                        data = await resp.json()
                    result = data["choices"][0]["message"]["content"].strip()
                    if result and attempt > 0:
                        # remember successful key for future
                        global _KEY_INDEX
                        _KEY_INDEX = keys.index(key) if key in keys else _KEY_INDEX
                    return result
                except asyncio.TimeoutError as e:
                    log.warning("translate timeout attempt %d: %s", attempt, e)
                    if attempt < len(keys) - 1:
                        continue
                    if saw_429:
                        self._trip_cooldown("nvidia", last_retry_after)
                    return None
                except Exception as e:
                    log.warning("translate error attempt %d: %s", attempt, e)
                    if attempt < len(keys) - 1:
                        continue
                    if saw_429:
                        self._trip_cooldown("nvidia", last_retry_after)
                    return None
        if saw_429:
            self._trip_cooldown("nvidia", last_retry_after)
        return None


async def setup(bot: commands.Bot):
    await bot.add_cog(Translate(bot))
