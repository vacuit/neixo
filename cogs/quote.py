"""
cogs/quote.py  —  quote generator (.quote) with custom dark aesthetic PIL cards
"""

import asyncio
import io
import logging
import re
from datetime import datetime, timezone

import discord
from discord.ext import commands
from PIL import Image, ImageDraw

from utils import help_meta

log = logging.getLogger(__name__)

COG_META = {
    "category": "fun",
    "label": "Fun",
    "desc": "Aesthetic quote card generator.",
}

_JUMP_URL_RE = re.compile(
    r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)"
)

MAX_AVATAR_BYTES = 2 * 1024 * 1024

from cogs.serverstats import _load_font, _make_glass_backdrop  # moved to top, cached per size via lru inside module

def _circle_avatar(avatar_bytes: bytes, size: int) -> Image.Image:
    with Image.open(io.BytesIO(avatar_bytes)) as img:
        img = img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _render_quote_card(
    avatar_bytes: bytes | None,
    author_name: str,
    username: str,
    quote_text: str,
    server_name: str,
    timestamp_str: str,
) -> io.BytesIO:

    f_quote = _load_font(32, bold=False)
    f_author = _load_font(24, bold=True)
    f_sub = _load_font(18, bold=False)
    f_watermark = _load_font(90, bold=True)

    # Word wrapping for quote text with char-break for overlong tokens
    max_text_width = 620
    words = quote_text.split()
    lines = []
    curr = []
    for w in words:
        # if single word wider than max, split by chars
        if f_quote.getlength(w) > max_text_width:
            # flush curr first
            if curr:
                lines.append(" ".join(curr))
                curr = []
            # char-wrap the long word
            chunk = ""
            for ch in w:
                test_chunk = chunk + ch
                if f_quote.getlength(test_chunk) <= max_text_width:
                    chunk = test_chunk
                else:
                    if chunk:
                        lines.append(chunk)
                    chunk = ch
            if chunk:
                curr = [chunk]
            continue
        test = " ".join(curr + [w])
        if f_quote.getlength(test) <= max_text_width:
            curr.append(w)
        else:
            if curr:
                lines.append(" ".join(curr))
                curr = [w]
            else:
                lines.append(w)
                curr = []
    if curr:
        lines.append(" ".join(curr))
    if not lines:
        lines = ["..."]

    # truncate if too many lines (prevent huge card overflow)
    if len(lines) > 12:
        lines = lines[:12]
        lines[-1] = lines[-1][:60] + "…"

    # Calculate dynamic height
    line_h = 44
    text_block_h = len(lines) * line_h
    H = max(380, 160 + text_block_h + 100)
    W = 1000

    # Background generation - handle corrupt avatar_bytes gracefully
    try:
        bg = _make_glass_backdrop(avatar_bytes, W, H, dark_tint=0.55, blur_radius=20)
    except Exception as e:
        log.warning(f"glass backdrop failed: {e}")
        bg = _make_glass_backdrop(None, W, H, dark_tint=0.55, blur_radius=20)

    # Glass container card
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad_x, pad_y = 35, 30
    cd.rounded_rectangle(
        [pad_x, pad_y, W - pad_x, H - pad_y],
        radius=28,
        fill=(0, 0, 0, 95),
        outline=(255, 255, 255, 55),
        width=1,
    )
    cd.line([(pad_x + 25, pad_y + 1), (W - pad_x - 25, pad_y + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    # Giant watermark quote mark
    f_watermark.draw(draw, (pad_x + 30, pad_y + 10), "\u201c", fill=(255, 255, 255, 20))

    # Avatar on the left
    av_size = 140
    av_x = pad_x + 50
    av_y = (H - av_size) // 2
    if avatar_bytes:
        try:
            av = _circle_avatar(avatar_bytes, av_size)
            bg.paste(av, (av_x, av_y), av)
            # 1px border around avatar
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 60), width=1)
        except Exception:
            pass

    # Quote text on the right
    text_x = av_x + av_size + 50
    start_y = (H - (text_block_h + 75)) // 2

    cur_y = start_y
    for line in lines:
        f_quote.draw(draw, (text_x, cur_y), line, fill=(255, 255, 255, 240))
        cur_y += line_h

    cur_y += 20
    # Author & server footer - truncate to avoid overflow
    author_disp = author_name[:32]
    f_author.draw(draw, (text_x, cur_y), f"— {author_disp}", fill=(255, 255, 255, 220))
    cur_y += 30
    footer_text = f"@{username[:32]} · {server_name[:32]} · {timestamp_str}"
    # truncate footer if too wide
    max_footer_w = W - text_x - 40
    if f_sub.getlength(footer_text) > max_footer_w:
        while footer_text and f_sub.getlength(footer_text + "…") > max_footer_w:
            footer_text = footer_text[:-1]
        footer_text = footer_text + "…"
    f_sub.draw(draw, (text_x, cur_y), footer_text, fill=(255, 255, 255, 130))

    buf = io.BytesIO()
    # PNG quality param is ignored; use compress_level/optimize
    bg.convert("RGB").save(buf, format="PNG", optimize=True, compress_level=6)
    buf.seek(0)
    return buf


class Quote(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="quote")
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.quote [message_link|message_id]`  ·  Reply with `.quote`",
        desc="renders a dark monochrome quote card from a reply, jump link, or text",
        section="Fun",
        perm_tier="public",
        examples=[".quote", ".quote https://discord.com/channels/...", '.quote "wisdom" - @user'],
        params=[
            {
                "name": "target",
                "type": "str",
                "required": False,
                "desc": "Message link, message ID, or custom quote text formatted as `\"text\" - @user`.",
            }
        ],
        note="Reply to any message with `.quote` for instant card generation.",
    )
    async def quote_cmd(self, ctx: commands.Context, *, target: str = None):
        # permission checks
        if ctx.guild:
            me = ctx.guild.me or (ctx.guild.get_member(self.bot.user.id) if self.bot.user else None)
            if me:
                perms = ctx.channel.permissions_for(me)
                if not perms.send_messages or not perms.attach_files:
                    return await ctx.send("-# missing permissions to send images.", allowed_mentions=discord.AllowedMentions.none())
        target_msg: discord.Message | None = None
        custom_quote: str | None = None
        custom_author: discord.User | discord.Member | None = None

        # 1. Check if replying to a message
        if ctx.message.reference and ctx.message.reference.message_id:
            ref_cid = getattr(ctx.message.reference, "channel_id", None)
            if not ref_cid or ref_cid == ctx.channel.id:
                try:
                    target_msg = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                except discord.HTTPException:
                    pass

        # 2. Check if argument is a jump URL
        if not target_msg and target:
            m = _JUMP_URL_RE.match(target.strip().strip("<>"))
            if m:
                gid, cid, mid = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if not ctx.guild or gid != ctx.guild.id:
                    return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
                channel = self.bot.get_channel(cid)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(cid)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        channel = None
                if not channel or not getattr(channel, "guild", None) or channel.guild.id != ctx.guild.id:
                    return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
                perms = channel.permissions_for(ctx.author)
                if not getattr(perms, "view_channel", False) or not getattr(perms, "read_message_history", False):
                    return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
                try:
                    target_msg = await channel.fetch_message(mid)
                except (discord.Forbidden, discord.NotFound):
                    return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass

        # 3. Check if argument is a raw message ID
        if not target_msg and target and target.strip().isdigit():
            target_channel = ctx.channel
            if not getattr(target_channel, "guild", None) or not ctx.guild or target_channel.guild.id != ctx.guild.id:
                return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
            perms = target_channel.permissions_for(ctx.author)
            if not getattr(perms, "view_channel", False) or not getattr(perms, "read_message_history", False):
                return await ctx.send("-# you don't have access to that channel", allowed_mentions=discord.AllowedMentions.none())
            try:
                target_msg = await target_channel.fetch_message(int(target.strip()))
            except discord.HTTPException:
                pass

        # 4. Check for custom text like `"quote text" - @user`
        if not target_msg and target:
            # more precise: require delimiter " - " or " — " or " -- " not any dash inside word
            # we look for  " - " with spaces or en-dash
            # fallback to rsplit(" - ",1) instead of "-" to avoid hello-world
            if " - " in target or " — " in target or " -- " in target:
                # choose the last occurrence of " - " type
                # normalize separators
                sep = None
                for cand in [" — ", " -- ", " - "]:
                    if cand in target:
                        sep = cand
                        # use rsplit to get last
                if sep:
                    parts = target.rsplit(sep, 1)
                else:
                    parts = target.rsplit("-", 1)
                # strip balanced quotes only if both ends
                raw_quote = parts[0].strip()
                if (raw_quote.startswith('"') and raw_quote.endswith('"')) or (raw_quote.startswith("'") and raw_quote.endswith("'")):
                    raw_quote = raw_quote[1:-1]
                else:
                    # strip unbalanced single outer quotes only cautiously
                    raw_quote = raw_quote.strip('"').strip("'") if raw_quote.count('"')==1 or raw_quote.count("'")==1 else raw_quote
                    # but keep as is if unbalanced? we already handled
                custom_quote = raw_quote.strip()
                author_str = parts[1].strip()
                if ctx.message.mentions:
                    custom_author = ctx.message.mentions[0]
                else:
                    # try cache then fetch? get_member_named is cache-only; also try get_user
                    custom_author = None
                    if ctx.guild:
                        custom_author = ctx.guild.get_member_named(author_str)
                        if not custom_author:
                            # try get_member by display name search
                            for m in ctx.guild.members:
                                if m.display_name == author_str or m.name == author_str:
                                    custom_author = m
                                    break
                    if not custom_author:
                        # try bot get_user by name? not reliable, keep None
                        pass
            else:
                raw = target.strip()
                if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
                    raw = raw[1:-1]
                custom_quote = raw.strip()
                custom_author = ctx.author

        if not target_msg and not custom_quote:
            return await ctx.send("-# reply to a message with `.quote` or provide a message link/id", allowed_mentions=discord.AllowedMentions.none())

        if target_msg:
            # robust fallback for quote_text
            embed_desc = ""
            if target_msg.embeds:
                try:
                    embed_desc = target_msg.embeds[0].description or target_msg.embeds[0].title or ""
                except Exception:
                    embed_desc = ""
            quote_text = target_msg.clean_content or embed_desc or "..."
            # truncate to avoid card overflow
            quote_text = quote_text.strip()[:600]
            if not quote_text:
                quote_text = "..."
            author = target_msg.author
            server_name = target_msg.guild.name if target_msg.guild else "dm"
            ts_str = target_msg.created_at.strftime("%b %d, %Y")
        else:
            quote_text = (custom_quote or "...").strip()[:600] or "..."
            author = custom_author or ctx.author
            server_name = ctx.guild.name if ctx.guild else "neixo"
            ts_str = datetime.now(timezone.utc).strftime("%b %d, %Y")

        avatar_bytes = None
        try:
            raw_avatar = await author.display_avatar.with_size(128).with_format("png").read()
            if len(raw_avatar) <= MAX_AVATAR_BYTES:
                avatar_bytes = raw_avatar
        except Exception:
            avatar_bytes = None

        async with ctx.typing():
            buf = await asyncio.to_thread(
                _render_quote_card,
                avatar_bytes,
                author.display_name[:64],
                author.name[:64],
                quote_text,
                server_name.lower(),
                ts_str,
            )

        # sanitize filename
        safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', author.name)[:32] or "user"
        filename = f"quote_{safe_name}.png"
        await ctx.send(file=discord.File(fp=buf, filename=filename), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(Quote(bot))
