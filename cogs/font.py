"""
cogs/font.py — unicode font styles and text transformations
"""

from typing import Optional

try:
    import discord
    from discord.ext import commands
    from utils import get_embed_color, help_meta
except ImportError:
    class _MockDiscord:
        class AllowedMentions:
            @staticmethod
            def none():
                return None

    discord = _MockDiscord()

    class _MockCommand:
        def __init__(self, func, **kwargs):
            self.func = func
            self.__dict__.update(kwargs)
            self.cog = None

        def __call__(self, *args, **kwargs):
            return self.func(*args, **kwargs)

        def __get__(self, instance, owner):
            if instance is None:
                return self
            class _BoundMockCommand:
                def __init__(b_self):
                    b_self.cog = instance
                def __call__(b_self, *args, **kwargs):
                    return self.func(instance, *args, **kwargs)
                def __getattr__(b_self, item):
                    return getattr(self, item)
            return _BoundMockCommand()

    class _MockCommands:
        class Cog:
            def __init_subclass__(cls, **kwargs):
                pass

        BucketType = type("BucketType", (), {"user": 1})

        @staticmethod
        def command(*args, **kwargs):
            return lambda f: _MockCommand(f, **kwargs)

        @staticmethod
        def cooldown(*args, **kwargs):
            return lambda f: f

    commands = _MockCommands()

    def help_meta(**kwargs):
        def decorator(func):
            return func
        return decorator

    def get_embed_color(guild_id: int | None = None) -> int:
        return 0x000000



COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Text font styling and unicode transformation.",
}

# ── Base Alphabets ───────────────────────────────────────────────────
_ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"
_ASCII_DIGITS = "0123456789"


def _make_table(upper: str, lower: str, digits: str = "", extra: dict = None) -> dict[int, str]:
    """Helper to build a str.maketrans mapping dictionary."""
    mapping = {}
    for src, dst in zip(_ASCII_UPPER, upper):
        mapping[ord(src)] = dst
    for src, dst in zip(_ASCII_LOWER, lower):
        mapping[ord(src)] = dst
    if digits:
        for src, dst in zip(_ASCII_DIGITS, digits):
            mapping[ord(src)] = dst
    if extra:
        for k, v in extra.items():
            mapping[ord(k) if isinstance(k, str) else k] = v
    return mapping


# ── Fullwidth (0xFF01..0xFF5E, Space U+3000) ─────────────────────────
_FULLWIDTH_TABLE = {
    ord(chr(cp)): chr(cp + 0xFEE0) for cp in range(0x21, 0x7F)
}
_FULLWIDTH_TABLE[ord(" ")] = "\u3000"

# ── Smallcaps ────────────────────────────────────────────────────────
_SMALLCAPS_MAP = {
    "a": "\u1d00", "b": "\u0299", "c": "\u1d04", "d": "\u1d05", "e": "\u1d07",
    "f": "\ua730", "g": "\u0262", "h": "\u029c", "i": "\u026a", "j": "\u1d0a",
    "k": "\u1d0b", "l": "\u029f", "m": "\u1d0d", "n": "\u0274", "o": "\u1d0f",
    "p": "\u1d18", "q": "\ua7af", "r": "\u0280", "s": "\ua731", "t": "\u1d1b",
    "u": "\u1d1c", "v": "\u1d20", "w": "\u1d21", "x": "x",      "y": "\u028f",
    "z": "\u1d22"
}
_SMALLCAPS_TABLE = {ord(k): v for k, v in _SMALLCAPS_MAP.items()}
for k, v in _SMALLCAPS_MAP.items():
    _SMALLCAPS_TABLE[ord(k.upper())] = v

# ── Monospace ────────────────────────────────────────────────────────
_MONOSPACE_TABLE = _make_table(
    upper="".join(chr(0x1D670 + i) for i in range(26)),
    lower="".join(chr(0x1D68A + i) for i in range(26)),
    digits="".join(chr(0x1D7F6 + i) for i in range(10)),
)

# ── Bold ─────────────────────────────────────────────────────────────
_BOLD_TABLE = _make_table(
    upper="".join(chr(0x1D400 + i) for i in range(26)),
    lower="".join(chr(0x1D41A + i) for i in range(26)),
    digits="".join(chr(0x1D7CE + i) for i in range(10)),
)

# ── Italic (with 'h' hole override U+210E) ────────────────────────────
_ITALIC_TABLE = _make_table(
    upper="".join(chr(0x1D434 + i) for i in range(26)),
    lower="".join(chr(0x1D44E + i) for i in range(26)),
    extra={"h": "\u210e"},
)

# ── Bold Italic ──────────────────────────────────────────────────────
_BOLDITALIC_TABLE = _make_table(
    upper="".join(chr(0x1D468 + i) for i in range(26)),
    lower="".join(chr(0x1D482 + i) for i in range(26)),
)

# ── Sans-Serif ───────────────────────────────────────────────────────
_SANS_TABLE = _make_table(
    upper="".join(chr(0x1D5A0 + i) for i in range(26)),
    lower="".join(chr(0x1D5BA + i) for i in range(26)),
    digits="".join(chr(0x1D7E2 + i) for i in range(10)),
)

# ── Sans-Serif Bold ──────────────────────────────────────────────────
_SANSBOLD_TABLE = _make_table(
    upper="".join(chr(0x1D5D4 + i) for i in range(26)),
    lower="".join(chr(0x1D5EE + i) for i in range(26)),
    digits="".join(chr(0x1D7EC + i) for i in range(10)),
)

# ── Script (with Letterlike Symbols holes) ─────────────────────────────
_SCRIPT_EXTRA = {
    "B": "\u212c", "E": "\u2130", "F": "\u2131", "H": "\u210b",
    "I": "\u2110", "L": "\u2112", "M": "\u2133", "R": "\u211b",
    "e": "\u212f", "g": "\u210a", "o": "\u2134",
}
_SCRIPT_TABLE = _make_table(
    upper="".join(chr(0x1D49C + i) for i in range(26)),
    lower="".join(chr(0x1D4B6 + i) for i in range(26)),
    extra=_SCRIPT_EXTRA,
)

# ── Bold Script (no holes in unicode) ─────────────────────────────────
_BOLDSCRIPT_TABLE = _make_table(
    upper="".join(chr(0x1D4D0 + i) for i in range(26)),
    lower="".join(chr(0x1D4EA + i) for i in range(26)),
)

# ── Fraktur (with Letterlike Symbols holes) ───────────────────────────
_FRAKTUR_EXTRA = {
    "C": "\u212d", "H": "\u210c", "I": "\u2111", "R": "\u211c", "Z": "\u2128",
}
_FRAKTUR_TABLE = _make_table(
    upper="".join(chr(0x1D504 + i) for i in range(26)),
    lower="".join(chr(0x1D51E + i) for i in range(26)),
    extra=_FRAKTUR_EXTRA,
)

# ── Bold Fraktur (no holes in unicode) ────────────────────────────────
_BOLDFRAKTUR_TABLE = _make_table(
    upper="".join(chr(0x1D56C + i) for i in range(26)),
    lower="".join(chr(0x1D586 + i) for i in range(26)),
)

# ── Double-Struck (with Letterlike Symbols holes) ──────────────────────
_DOUBLE_EXTRA = {
    "C": "\u2102", "H": "\u210d", "N": "\u2115", "P": "\u2119",
    "Q": "\u211a", "R": "\u211d", "Z": "\u2124",
}
_DOUBLE_TABLE = _make_table(
    upper="".join(chr(0x1D538 + i) for i in range(26)),
    lower="".join(chr(0x1D552 + i) for i in range(26)),
    digits="".join(chr(0x1D7D8 + i) for i in range(10)),
    extra=_DOUBLE_EXTRA,
)

# ── Bubble / Circled ──────────────────────────────────────────────────
_BUBBLE_DIGITS = "\u24ea" + "".join(chr(0x2460 + i) for i in range(9))
_BUBBLE_TABLE = _make_table(
    upper="".join(chr(0x24B6 + i) for i in range(26)),
    lower="".join(chr(0x24D0 + i) for i in range(26)),
    digits=_BUBBLE_DIGITS,
)

# ── Square (Latin Capitals U+1F130..U+1F149) ─────────────────────────
_SQUARE_CHARS = "".join(chr(0x1F130 + i) for i in range(26))
_SQUARE_TABLE = {}
for i, c in enumerate(_ASCII_UPPER):
    _SQUARE_TABLE[ord(c)] = _SQUARE_CHARS[i]
for i, c in enumerate(_ASCII_LOWER):
    _SQUARE_TABLE[ord(c)] = _SQUARE_CHARS[i]

# ── Upsidedown / Flipped ──────────────────────────────────────────────
_FLIP_MAP = {
    "a": "ɐ", "b": "q", "c": "ɔ", "d": "p", "e": "ǝ", "f": "ɟ", "g": "ƃ",
    "h": "ɥ", "i": "ᴉ", "j": "ɾ", "k": "ʞ", "l": "l", "m": "ɯ", "n": "u",
    "o": "o", "p": "d", "q": "b", "r": "ɹ", "s": "s", "t": "ʇ", "u": "n",
    "v": "ʌ", "w": "ʍ", "x": "x", "y": "ʎ", "z": "z",
    "A": "∀", "B": "𐐒", "C": "Ɔ", "D": "ᗡ", "E": "Ǝ", "F": "Ⅎ", "G": "⅁",
    "H": "H", "I": "I", "J": "ſ", "K": "ʞ", "L": "˥", "M": "W", "N": "N",
    "O": "O", "P": "Ԁ", "Q": "Ό", "R": "ᴚ", "S": "S", "T": "⊥", "U": "∩",
    "V": "Λ", "W": "M", "X": "X", "Y": "⅄", "Z": "Z",
    "0": "0", "1": "Ɩ", "2": "ᄅ", "3": "Ɛ", "4": "ㄣ", "5": "ϛ", "6": "9",
    "7": "ㄥ", "8": "8", "9": "6",
    ".": "˙", ",": "'", "?": "¿", "!": "¡", "'": ",", "\"": "„",
    "(": ")", ")": "(", "[": "]", "]": "[", "{": "}", "}": "{",
    "<": ">", ">": "<", "&": "⅋", "_": "‾",
}


def _transform_upsidedown(text: str) -> str:
    return "".join(_FLIP_MAP.get(c, c) for c in text[::-1])


def _transform_strike(text: str) -> str:
    return "".join(c + "\u0336" for c in text)


def _transform_underline(text: str) -> str:
    return "".join(c + "\u0332" for c in text)


# Style registry
FONT_STYLES = {
    "fullwidth": lambda t: t.translate(_FULLWIDTH_TABLE),
    "smallcaps": lambda t: t.translate(_SMALLCAPS_TABLE),
    "monospace": lambda t: t.translate(_MONOSPACE_TABLE),
    "bold": lambda t: t.translate(_BOLD_TABLE),
    "italic": lambda t: t.translate(_ITALIC_TABLE),
    "bolditalic": lambda t: t.translate(_BOLDITALIC_TABLE),
    "sans": lambda t: t.translate(_SANS_TABLE),
    "sansbold": lambda t: t.translate(_SANSBOLD_TABLE),
    "script": lambda t: t.translate(_SCRIPT_TABLE),
    "boldscript": lambda t: t.translate(_BOLDSCRIPT_TABLE),
    "fraktur": lambda t: t.translate(_FRAKTUR_TABLE),
    "boldfraktur": lambda t: t.translate(_BOLDFRAKTUR_TABLE),
    "double": lambda t: t.translate(_DOUBLE_TABLE),
    "bubble": lambda t: t.translate(_BUBBLE_TABLE),
    "square": lambda t: t.translate(_SQUARE_TABLE),
    "upsidedown": _transform_upsidedown,
    "strike": _transform_strike,
    "underline": _transform_underline,
}

_STYLE_ALIASES = {
    "gothic": "fraktur",
    "cursive": "script",
    "blackboard": "double",
    "doublestruck": "double",
    "circle": "bubble",
    "circled": "bubble",
    "flip": "upsidedown",
    "flipped": "upsidedown",
    "strikethrough": "strike",
}


def transform_text(style: str, text: str) -> Optional[str]:
    """Transforms input text using the requested font style."""
    if not style or not text:
        return None
    key = style.lower().strip()
    resolved = _STYLE_ALIASES.get(key, key)
    transformer = FONT_STYLES.get(resolved)
    if not transformer:
        return None
    return transformer(text)


class FontCog(commands.Cog, name="Font"):
    """Text font transformation commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="font", aliases=["fancy", "textfont"])
    @commands.cooldown(3, 5, commands.BucketType.user)
    @help_meta(
        usage=".font <style> <text>",
        desc="converts text into various unicode font styles",
        section="Utility",
        perm_tier="public",
        examples=[
            ".font fullwidth hello world",
            ".font smallcaps neat aesthetic text",
            ".font fraktur dark fantasy",
        ],
        params=[
            {"name": "style", "type": "str", "required": False, "desc": "font style name (omit or 'list' to see all)"},
            {"name": "text", "type": "str", "required": False, "desc": "the text to transform"},
        ],
        note="run `.font` or `.font list` to view all available font styles.",
    )
    async def font(self, ctx: commands.Context, style: str = None, *, text: str = None):
        try:
            from cogs.fun import is_hard_locked
            if getattr(ctx, "guild", None) and getattr(ctx, "author", None) and getattr(ctx, "channel", None):
                if is_hard_locked(ctx.author, ctx.channel):
                    return await ctx.send("-# you're hard-uwulocked")
        except Exception:
            pass

        styles_list = ", ".join(sorted(FONT_STYLES.keys()))
        if not style or style.lower() in ("list", "help", "styles"):
            return await ctx.send(f"-# available styles: {styles_list}")

        if not text:
            return await ctx.send("-# usage: `.font <style> <text>`")

        if len(text) > 2000:
            return await ctx.send("-# text too long (max 2000 chars)")

        transformed = transform_text(style, text)
        if transformed is None:
            return await ctx.send(f"-# unknown style. available: {styles_list}")

        if len(transformed) > 2000:
            return await ctx.send("-# transformed text exceeds 2000 characters")

        await ctx.send(transformed, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FontCog(bot))
