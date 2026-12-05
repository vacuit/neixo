"""
cogs/utility_tools.py  —  utility tools: live interactive polls, safe calc, timezones, urban dictionary, weather
"""

import ast
import asyncio
import logging
import math
import operator as op
import os
import re
import urllib.parse
from datetime import datetime, timezone

import aiohttp
import aiosqlite
import discord
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta
from v2ui import OwnedLayoutView, panel, refresh, send_panel, sep, title_row

log = logging.getLogger(__name__)

TZ_DB_PATH = os.path.join(DATA_DIR, "timezones.db")

COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Utility tools, live polls, calculations, weather, and timezones.",
}


# ── Safe AST Math Evaluator ─────────────────────────────────────────
_SAFE_OPERATORS = {
    ast.Add: op.add,
    ast.Sub: op.sub,
    ast.Mult: op.mul,
    ast.Div: op.truediv,
    ast.FloorDiv: op.floordiv,
    ast.Mod: op.mod,
    ast.Pow: op.pow,
    ast.LShift: op.lshift,
    ast.RShift: op.rshift,
    ast.USub: op.neg,
    ast.UAdd: op.pos,
}

_SAFE_FUNCTIONS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "log": math.log,
    "log10": math.log10,
    "pi": math.pi,
    "e": math.e,
}


def _eval_ast(node):
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("unsupported literal")
    if isinstance(node, ast.BinOp):
        left = _eval_ast(node.left)
        right = _eval_ast(node.right)
        op_type = type(node.op)
        if op_type not in _SAFE_OPERATORS:
            raise ValueError("unsupported operator")
        if op_type is ast.Pow and (abs(left) > 100000 or abs(right) > 100):
            raise ValueError("exponent too large")
        if op_type in (ast.LShift, ast.RShift) and (abs(right) > 1000 or abs(left) > 10**12):
            raise ValueError("number too large")
        return _SAFE_OPERATORS[op_type](left, right)
    if isinstance(node, ast.UnaryOp):
        operand = _eval_ast(node.operand)
        op_type = type(node.op)
        if op_type not in _SAFE_OPERATORS:
            raise ValueError("unsupported operator")
        return _SAFE_OPERATORS[op_type](operand)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCTIONS:
            func = _SAFE_FUNCTIONS[node.func.id]
            # constants pi/e are not callable — reject calls with args
            if not callable(func):
                raise ValueError(f"'{node.func.id}' is a constant, not a function")
            args = [_eval_ast(a) for a in node.args]
            return func(*args)
        raise ValueError("unsupported function")
    if isinstance(node, ast.Name) and node.id in _SAFE_FUNCTIONS:
        val = _SAFE_FUNCTIONS[node.id]
        # return constant value directly; callable names without () should error? but allow for pi/e only
        if callable(val):
            raise ValueError(f"'{node.id}' is a function, use {node.id}()")
        return val
    raise ValueError("invalid expression")


def safe_eval(expr: str) -> float | int:
    clean = expr.replace("^", "**").replace("×", "*").replace("÷", "/")
    tree = ast.parse(clean, mode="eval")
    return _eval_ast(tree)


# ── Interactive Poll View ──────────────────────────────────────────
_POLL_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]


class PollView(OwnedLayoutView):
    def __init__(self, question: str, options: list[str], author_id: int, guild_id: int = 0):
        # Pass author_id=None so OwnedLayoutView allows any server member to vote.
        super().__init__(author_id=None, allowed_user_ids=None, timeout=86400.0)
        self.poll_author_id = author_id
        self.question = question
        self.options = options
        self.guild_id = guild_id
        # user_id -> option_index
        self.votes: dict[int, int] = {}
        self.closed = False
        self._lock = asyncio.Lock()
        self._edit_lock = asyncio.Lock()
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        total = len(self.votes)
        counts = [list(self.votes.values()).count(i) for i in range(len(self.options))]

        lines = []
        for i, opt in enumerate(self.options):
            cnt = counts[i]
            pct = round((cnt / total) * 100) if total > 0 else 0
            filled = round(pct / 10)
            bar = "█" * filled + "░" * (10 - filled)
            emoji = _POLL_EMOJIS[i] if i < len(_POLL_EMOJIS) else "•"
            lines.append(f"{emoji} **{opt.lower()}**\n`{bar}` `{pct}%` ({cnt})")

        status = "-# poll closed" if self.closed else f"-# {total} total votes · click a button to vote"
        buttons = []
        for i, opt in enumerate(self.options):
            btn = discord.ui.Button(
                label=opt[:80].lower(),
                emoji=_POLL_EMOJIS[i] if i < len(_POLL_EMOJIS) else None,
                style=discord.ButtonStyle.secondary,
                custom_id=f"poll_{i}",
                disabled=self.closed,
            )
            btn.callback = self._make_callback(i)
            buttons.append(btn)

        container = panel(
            self.guild_id or None,
            title_row(f"**{self.question[:250].lower()}**"),
            sep(),
            discord.ui.TextDisplay("\n\n".join(lines)),
            sep(),
            discord.ui.TextDisplay(status),
            discord.ui.ActionRow(*buttons),
        )
        self.add_item(container)

    def _make_callback(self, idx: int):
        async def callback(interaction: discord.Interaction):
            async with self._lock:
                if self.closed:
                    reply_msg = "-# this poll is closed"
                    closed = True
                else:
                    closed = False
                    uid = interaction.user.id
                    if self.votes.get(uid) == idx:
                        self.votes.pop(uid, None)
                        reply_msg = "-# vote removed"
                    else:
                        self.votes[uid] = idx
                        reply_msg = f"-# voted for **{self.options[idx].lower()}**"
                    self.guild_id = interaction.guild_id or self.guild_id

            await interaction.response.send_message(reply_msg, ephemeral=True)
            if closed:
                return

            async with self._edit_lock:
                async with self._lock:
                    if self.closed:
                        return
                    self.rebuild()
                msg = interaction.message or self.message
                if msg is None:
                    return
                try:
                    await msg.edit(view=self)
                except (discord.HTTPException, Exception):
                    pass

        return callback

    def build_embed(self, guild_id: int) -> discord.Embed:
        total = len(self.votes)
        counts = [list(self.votes.values()).count(i) for i in range(len(self.options))]

        lines = []
        for i, opt in enumerate(self.options):
            cnt = counts[i]
            pct = round((cnt / total) * 100) if total > 0 else 0
            filled = round(pct / 10)
            bar = "█" * filled + "░" * (10 - filled)
            emoji = _POLL_EMOJIS[i] if i < len(_POLL_EMOJIS) else "•"
            lines.append(f"{emoji} **{opt}**\n`{bar}` `{pct}%` ({cnt})")

        safe_q = self.question[:256]
        embed = discord.Embed(
            title=safe_q.lower(),
            description="\n\n".join(lines),
            color=get_embed_color(guild_id),
        )
        status = "closed" if self.closed else f"{total} total votes · click a button to vote"
        embed.set_footer(text=status)
        return embed

    async def on_timeout(self):
        async with self._lock:
            self.closed = True
            self.rebuild()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


# ── The Utility Cog ────────────────────────────────────────────────
class UtilityTools(commands.Cog, name="UtilityTools"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db: aiosqlite.Connection | None = None
        self._session: aiohttp.ClientSession | None = None

    async def cog_load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        # close existing if reload
        if self.db is not None:
            try:
                await self.db.close()
            except Exception:
                pass
            self.db = None
        self.db = await aiosqlite.connect(TZ_DB_PATH)
        await self.db.execute("PRAGMA journal_mode=WAL")
        await self.db.execute("PRAGMA synchronous=NORMAL")
        await self.db.execute("""
            CREATE TABLE IF NOT EXISTS timezones (
                user_id INTEGER PRIMARY KEY,
                tz_name TEXT NOT NULL,
                offset_hours REAL NOT NULL
            )
        """)
        await self.db.commit()
        # shared http session
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": "NeixoBot/1.0"})

    async def cog_unload(self):
        if self.db:
            try:
                await self.db.close()
            except Exception:
                pass
            self.db = None
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": "NeixoBot/1.0"})
        return self._session

    # ── Poll ────────────────────────────────────────────────────────
    @commands.command(name="poll")
    @commands.cooldown(1, 10, commands.BucketType.channel)
    @help_meta(
        usage='`.poll <"Question"> <"Option 1"> <"Option 2"> ...`',
        desc="creates an interactive button poll with live percentage breakdown",
        section="Utility",
        perm_tier="public",
        examples=[
            '.poll "Favorite game?" "Valorant" "Minecraft" "Genshin"',
            '.poll "Pizza or Burgers?" "Pizza" "Burgers"',
        ],
        params=[
            {"name": "question", "type": "str", "required": True, "desc": "The poll question (in quotes)."},
            {"name": "options", "type": "str", "required": True, "desc": "2 to 5 options (each in quotes)."},
        ],
        note="Supports up to 5 options. Live votes update dynamically on click.",
    )
    async def poll(self, ctx: commands.Context, *, raw_args: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not raw_args:
            return await ctx.send('-# usage: `.poll "Question" "Option 1" "Option 2"`')

        # Split quoted arguments
        import shlex
        try:
            tokens = shlex.split(raw_args)
        except ValueError as e:
            # fallback: give user helpful error instead of garbage split
            return await ctx.send(f"-# quote parsing failed: {str(e).lower()} — check your quotes: `.poll \"Question\" \"Option 1\" \"Option 2\"`")

        if len(tokens) < 3:
            return await ctx.send('-# provide a question and at least 2 options: `.poll "Question" "Option 1" "Option 2"`')

        question = tokens[0].strip()
        options = [o.strip() for o in tokens[1:6] if o.strip()]
        if len(tokens) > 6:
            await ctx.send("-# note: only first 5 options used, extra options ignored")
        # validate title length
        if len(question) > 250:
            question = question[:250]
        # validate options after truncation
        if len(options) < 2:
            return await ctx.send('-# provide at least 2 valid options')

        view = PollView(question, options, ctx.author.id, guild_id=ctx.guild.id)
        await send_panel(ctx, view)

    # ── Safe Calc ───────────────────────────────────────────────────
    @commands.command(name="calc", aliases=["math", "calculate"])
    @commands.cooldown(3, 5, commands.BucketType.user)
    @help_meta(
        usage="`.calc <expression>`",
        desc="evaluates mathematical expressions safely using an ast evaluator",
        section="Utility",
        perm_tier="public",
        examples=[".calc 2 + 2", ".calc sqrt(144) * 3", ".calc (50 * 1.15) / 2"],
        params=[{"name": "expression", "type": "str", "required": True, "desc": "Math expression to evaluate."}],
        note="Supports +, -, *, /, %, ^, sqrt, sin, cos, tan, abs, round, log.",
    )
    async def calc(self, ctx: commands.Context, *, expr: str = None):
        if not expr:
            return await ctx.send("-# usage: `.calc <expression>` — e.g. `.calc 15 * 8 + sqrt(144)`")
        try:
            res = safe_eval(expr)
            # guard inf/nan from overflow like 1e308*10
            if isinstance(res, float) and not math.isfinite(res):
                raise ValueError("result is infinite or not a number")
            # Format nicely
            if isinstance(res, float) and res.is_integer():
                res = int(res)
            elif isinstance(res, float):
                res = round(res, 6)
                if not math.isfinite(res):
                    raise ValueError("result overflow")
            await ctx.send(
                f"-# result: `{res:,}`" if isinstance(res, (int, float)) and abs(res) >= 1000 else f"-# result: `{res}`",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception as e:
            await ctx.send(f"-# math error: {str(e).lower()}", allowed_mentions=discord.AllowedMentions.none())

    # ── Timezone ────────────────────────────────────────────────────
    @commands.command(name="timezone", aliases=["tz", "settimezone"])
    @commands.cooldown(2, 5, commands.BucketType.user)
    @help_meta(
        usage="`.timezone [timezone_name|offset]`  ·  `.timezone @user`",
        desc="sets your timezone or checks another member's current local time",
        section="Utility",
        perm_tier="public",
        examples=[".timezone EST", ".timezone UTC+5:30", ".timezone America/New_York", ".timezone @someone"],
        params=[{"name": "timezone", "type": "str", "required": False, "desc": "Timezone abbreviation, offset (+5, -4), or @user."}],
    )
    async def timezone_cmd(self, ctx: commands.Context, *, target_or_tz: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")

        # Check if inspecting another user - only if mention is the sole content
        if ctx.message.mentions:
            # determine if the command is purely an inspect (e.g., ".timezone @user" or ".timezone <@123>")
            # avoid treating ".timezone EST @user" as inspect
            raw_stripped = (target_or_tz or "").strip()
            # build mention strings for first mention
            first = ctx.message.mentions[0]
            mention_variants = [f"<@{first.id}>", f"<@!{first.id}>", f"<@{first.id} >", f"<@!{first.id}>"]
            # if raw_stripped is exactly a mention (or empty) then it's inspect
            is_pure_mention = False
            if not raw_stripped:
                is_pure_mention = True
            else:
                # remove mention text and see what's left
                cleaned = raw_stripped
                for mv in [f"<@{first.id}>", f"<@!{first.id}>"]:
                    cleaned = cleaned.replace(mv, "")
                # also check username mention via discord's transform? fallback to contains
                if cleaned.strip() == "":
                    is_pure_mention = True
                # also if raw is just the mention string
                if raw_stripped in [f"<@{first.id}>", f"<@!{first.id}>"]:
                    is_pure_mention = True
            if is_pure_mention:
                target = first
                if not self.db:
                    return await ctx.send("-# database unavailable")
                async with self.db.execute("SELECT tz_name, offset_hours FROM timezones WHERE user_id = ?", (target.id,)) as cur:
                    row = await cur.fetchone()
                if not row:
                    return await ctx.send(f"-# {target.display_name} hasn't set their timezone yet")
                tz_name, offset = row
                now_utc = datetime.now(timezone.utc)
                from datetime import timedelta
                local_time = now_utc + timedelta(hours=offset)
                time_str = local_time.strftime("%I:%M %p (%a, %b %d)")
                return await ctx.send(f"-# it's currently **{time_str}** for {target.display_name} (`{tz_name}`)")

        if not target_or_tz:
            # Check own timezone
            if not self.db:
                return await ctx.send("-# database unavailable")
            async with self.db.execute("SELECT tz_name, offset_hours FROM timezones WHERE user_id = ?", (ctx.author.id,)) as cur:
                row = await cur.fetchone()
            if not row:
                return await ctx.send("-# you haven't set a timezone yet. usage: `.timezone EST` or `.timezone UTC+5:30`")
            tz_name, offset = row
            now_utc = datetime.now(timezone.utc)
            from datetime import timedelta
            local_time = now_utc + timedelta(hours=offset)
            time_str = local_time.strftime("%I:%M %p (%a, %b %d)")
            return await ctx.send(f"-# your local time: **{time_str}** (`{tz_name}`)")

        # Setting timezone
        raw = target_or_tz.strip().upper()
        offset = 0.0
        tz_label = target_or_tz.strip()
        # normalize label to uppercase for consistency
        normalized_label = tz_label.upper()

        _KNOWN_TZ = {
            "UTC": 0.0, "GMT": 0.0,
            "EST": -5.0, "EDT": -4.0,
            "CST": -6.0, "CDT": -5.0,
            "MST": -7.0, "MDT": -6.0,
            "PST": -8.0, "PDT": -7.0,
            "AKST": -9.0, "HST": -10.0,
            "BST": 1.0, "CET": 1.0, "CEST": 2.0,
            "EET": 2.0, "EEST": 3.0,
            "MSK": 3.0, "IST": 5.5,
            "ICT": 7.0, "SGT": 8.0, "CST_CHINA": 8.0,
            "JST": 9.0, "KST": 9.0, "AEST": 10.0, "AEDT": 11.0,
        }

        if raw in _KNOWN_TZ:
            offset = _KNOWN_TZ[raw]
            tz_label = normalized_label
        elif "UTC" in raw or "GMT" in raw or raw.startswith(("+", "-")):
            clean_off = raw.replace("UTC", "").replace("GMT", "").strip()
            try:
                if ":" in clean_off:
                    h_str, m_str = clean_off.split(":", 1)
                    if not m_str.isdigit():
                        raise ValueError("invalid minutes")
                    h_val = int(h_str)
                    m_val = int(m_str)
                    if not (0 <= m_val < 60):
                        raise ValueError("minutes out of range")
                    sign = -1 if h_str.strip().startswith("-") else 1
                    offset = h_val + (sign * m_val / 60.0)
                else:
                    offset = float(clean_off)
            except ValueError:
                return await ctx.send("-# couldn't parse timezone. try `.timezone EST` or `.timezone UTC+5:30`")
            if not math.isfinite(offset):
                return await ctx.send("-# timezone offset must be between -12 and +14")
            tz_label = normalized_label
        else:
            return await ctx.send("-# couldn't recognize timezone. try `.timezone EST`, `PST`, `GMT`, `IST`, or `UTC+2`")

        if not (-12 <= offset <= 14):
            return await ctx.send("-# timezone offset must be between -12 and +14")

        if not self.db:
            return await ctx.send("-# database unavailable")

        await self.db.execute(
            "INSERT OR REPLACE INTO timezones (user_id, tz_name, offset_hours) VALUES (?, ?, ?)",
            (ctx.author.id, tz_label, offset),
        )
        await self.db.commit()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    # ── Urban Dictionary ────────────────────────────────────────────
    @commands.command(name="urban", aliases=["ud", "define"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.urban <query>`",
        desc="looks up slang definitions and terms on urban dictionary",
        section="Utility",
        perm_tier="public",
        examples=[".urban rizz", ".urban cap", ".urban ghosting"],
        params=[{"name": "query", "type": "str", "required": True, "desc": "The slang or term to search for."}],
    )
    async def urban(self, ctx: commands.Context, *, query: str = None):
        if not query:
            return await ctx.send("-# usage: `.urban <query>`")

        url = f"https://api.urbandictionary.com/v0/define?term={urllib.parse.quote(query)}"
        try:
            session = self._get_session()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    return await ctx.send("-# urban dictionary unavailable")
                data = await r.json()
                definitions = data.get("list", [])
                if not definitions:
                    return await ctx.send(f"-# no definitions found for **{query}**", allowed_mentions=discord.AllowedMentions.none())
                top = definitions[0]
        except Exception:
            return await ctx.send("-# urban dictionary unavailable")

        # Strip brackets from urban dictionary text
        def_text = top.get("definition", "").replace("[", "").replace("]", "")
        example = top.get("example", "").replace("[", "").replace("]", "")
        thumbs_up = top.get("thumbs_up", 0)
        thumbs_down = top.get("thumbs_down", 0)

        # unified budget to keep embed <4096
        desc = def_text[:1200] if def_text else "*no definition*"
        ex = example[:500] if example else ""
        # ensure total embed size safe
        if len(desc) + len(ex) > 3500:
            # proportionally truncate
            if len(ex) > 500:
                ex = ex[:500]
            if len(desc) > 1200:
                desc = desc[:1200]
        embed = discord.Embed(
            title=f"{top.get('word', query)}"[:256].lower(),
            url=top.get("permalink", ""),
            description=desc,
            color=get_embed_color(ctx.guild.id if ctx.guild else 0),
        )
        if ex:
            embed.add_field(name="example", value=f"*{ex}*", inline=False)
        embed.set_footer(text=f"+{thumbs_up:,} / -{thumbs_down:,} · by {top.get('author', 'anonymous')}".lower())
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # ── Weather ─────────────────────────────────────────────────────
    @commands.command(name="weather", aliases=["temp", "forecast"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.weather <city>`",
        desc="fetches current weather conditions and temperature for a city",
        section="Utility",
        perm_tier="public",
        examples=[".weather London", ".weather Tokyo", ".weather New York"],
        params=[{"name": "city", "type": "str", "required": True, "desc": "City or country name."}],
    )
    async def weather(self, ctx: commands.Context, *, city: str = None):
        if not city:
            return await ctx.send("-# usage: `.weather <city>`")

        url = f"https://wttr.in/{urllib.parse.quote(city)}?format=j1"
        try:
            session = self._get_session()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    return await ctx.send("-# weather service unavailable")
                data = await r.json()
                current = (data.get("current_condition") or [{}])[0]
                area = (data.get("nearest_area") or [{}])[0]
        except Exception:
            return await ctx.send("-# weather service unavailable")

        temp_c = current.get("temp_C", "?")
        temp_f = current.get("temp_F", "?")
        feels_c = current.get("FeelsLikeC", "?")
        feels_f = current.get("FeelsLikeF", "?")
        desc = ((current.get("weatherDesc") or [{}])[0].get("value") or "clear").lower()
        humidity = current.get("humidity", "?")
        wind_kmph = current.get("windspeedKmph", "?")
        city_name = (area.get("areaName") or [{}])[0].get("value") or city
        country = (area.get("country") or [{}])[0].get("value") or ""

        title_str = f"{city_name}, {country}".strip().rstrip(",").lower()[:256]
        embed = discord.Embed(
            title=title_str,
            description=f"**{desc}**\n\n**temperature:** {temp_c}°C / {temp_f}°F\n**feels like:** {feels_c}°C / {feels_f}°F\n**humidity:** {humidity}%\n**wind:** {wind_kmph} km/h",
            color=get_embed_color(ctx.guild.id if ctx.guild else 0),
        )
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(UtilityTools(bot))
