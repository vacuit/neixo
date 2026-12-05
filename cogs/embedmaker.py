"""
cogs/embedmaker.py  —  advanced staff embed builder suite
"""

import io
import json
import logging
import re
import shlex
from datetime import datetime, timezone

import discord
from discord.ext import commands

from utils import get_embed_color, help_meta, is_owner_or_creator

log = logging.getLogger(__name__)

COG_META = {
    "category": "theme",
    "label": "Theme",
    "desc": "Custom embed generation, raw JSON builder, and server theme layouts.",
}

_PRESET_COLORS = {
    "dark": 0x121516,
    "black": 0x0A0A0C,
    "white": 0xF0F0F5,
    "red": 0xEF4444,
    "crimson": 0xDC2626,
    "cyan": 0x06B6D4,
    "blue": 0x3B82F6,
    "blurple": 0x5865F2,
    "green": 0x10B981,
    "purple": 0x8B5CF6,
    "pink": 0xEC4899,
    "yellow": 0xEAB308,
    "orange": 0xF97316,
    "gray": 0x71717A,
}

MAX_TITLE_LEN = 256
MAX_DESC_LEN = 4096
MAX_FIELD_NAME_LEN = 256
MAX_FIELD_VALUE_LEN = 1024
MAX_TOTAL_LEN = 6000
MAX_FOOTER_LEN = 2048
MAX_AUTHOR_LEN = 256
MAX_ATTACH_SIZE = 2 * 1024 * 1024  # 2MB limit for JSON attachments


def _parse_color(raw: str, guild_id: int | None = None) -> int:
    if not raw:
        return get_embed_color(guild_id) if guild_id else 0x000000
    raw_lower = raw.lower().strip().lstrip("#")
    if raw_lower in _PRESET_COLORS:
        return _PRESET_COLORS[raw_lower]
    # validate hex: must be 3,6 or 8 hex digits
    if not re.fullmatch(r"[0-9a-f]{3,8}", raw_lower):
        raise ValueError(f"invalid color '{raw}'. Use hex (#FF0000) or preset: {', '.join(_PRESET_COLORS)}")
    try:
        val = int(raw_lower, 16)
        # if 3-digit shorthand, expand? int parsing still works but keep as is; discord expects int
        return val
    except ValueError:
        raise ValueError(f"invalid color '{raw}'")

def _is_valid_url(url: str) -> bool:
    return bool(url) and (url.startswith("http://") or url.startswith("https://"))


def _embed_char_count(embed: discord.Embed) -> int:
    total = len(embed.title or "") + len(embed.description or "")
    total += sum(len(f.name or "") + len(f.value or "") for f in (embed.fields or []))
    if embed.footer and embed.footer.text:
        total += len(embed.footer.text)
    if embed.author and embed.author.name:
        total += len(embed.author.name)
    return total


def _validate_embeds(embeds: list[discord.Embed]) -> str | None:
    if len(embeds) > 10:
        return "too many embeds (max 10 per message)"
    combined_total = 0
    for e in embeds:
        if e.title and len(e.title) > MAX_TITLE_LEN:
            return f"embed title too long ({len(e.title)}/{MAX_TITLE_LEN})"
        if e.description and len(e.description) > MAX_DESC_LEN:
            return f"embed description too long ({len(e.description)}/{MAX_DESC_LEN})"
        if len(e.fields) > 25:
            return "too many fields in embed (max 25)"
        for f in e.fields:
            if len(f.name or "") > MAX_FIELD_NAME_LEN or len(f.value or "") > MAX_FIELD_VALUE_LEN:
                return "embed field too long"
        if e.footer and e.footer.text and len(e.footer.text) > MAX_FOOTER_LEN:
            return f"embed footer too long ({len(e.footer.text)}/{MAX_FOOTER_LEN})"
        if e.author and e.author.name and len(e.author.name) > MAX_AUTHOR_LEN:
            return f"embed author too long ({len(e.author.name)}/{MAX_AUTHOR_LEN})"
        for url in (
            e.url,
            e.image.url if e.image else None,
            e.thumbnail.url if e.thumbnail else None,
            e.footer.icon_url if e.footer else None,
            e.author.icon_url if e.author else None,
        ):
            if url and not _is_valid_url(url):
                return "invalid embed url (must start with http:// or https://)"
        single_total = _embed_char_count(e)
        if single_total > MAX_TOTAL_LEN:
            return f"embed too large ({single_total}/{MAX_TOTAL_LEN} chars)"
        combined_total += single_total
    if combined_total > MAX_TOTAL_LEN:
        return f"combined embeds too large ({combined_total}/{MAX_TOTAL_LEN} chars)"
    return None

def _build_embed_from_text(content: str, author_member=None, attachments=None, guild_id: int | None = None) -> tuple[discord.Embed, str | None]:
    """
    Parses a string with title | description and optional --flags:
      --color <hex|preset>
      --image <url>
      --thumb / --thumbnail <url>
      --footer <text>
      --author <name>
      --author-icon <url>
      --url <link>
      --timestamp
      --field <name> | <value> [--inline]
    """
    if not guild_id and author_member and getattr(author_member, "guild", None):
        guild_id = author_member.guild.id
    color = get_embed_color(guild_id) if guild_id else 0x000000
    image_url = None
    thumb_url = None
    footer_text = f"posted by {author_member.display_name}" if author_member else None
    author_name = None
    author_icon = None
    title_url = None
    add_timestamp = False
    fields = []

    # Check attachments first for image
    if attachments:
        for att in attachments:
            if att.content_type and att.content_type.startswith("image/"):
                image_url = att.url
                break

    # Extract --timestamp flag
    if re.search(r"--timestamp\b", content, re.IGNORECASE):
        add_timestamp = True
        content = re.sub(r"--timestamp\b", "", content, flags=re.IGNORECASE).strip()

    # Extract --color (allow #hex or preset, stop before next -- flag)
    m_col = re.search(r"--color\s+([^\s]+)", content, re.IGNORECASE)
    if m_col:
        raw_col = m_col.group(1).strip()
        try:
            color = _parse_color(raw_col, guild_id=guild_id)
        except ValueError as e:
            return None, str(e)
        content = (content[:m_col.start()] + content[m_col.end():]).strip()

    # Extract --image (capture until next -- flag)
    m_img = re.search(r"--image\s+(\S+)", content, re.IGNORECASE)
    if m_img:
        candidate = m_img.group(1).strip()
        # strip trailing flag if captured incorrectly (shouldn't with \S+ but guard)
        if not _is_valid_url(candidate):
            return None, "invalid image url (must start with https://)"
        image_url = candidate
        content = (content[:m_img.start()] + content[m_img.end():]).strip()

    # Extract --thumb / --thumbnail (capture single url, not trailing flags)
    m_thumb = re.search(r"--thumb(?:nail)?\s+(\S+)", content, re.IGNORECASE)
    if m_thumb:
        candidate = m_thumb.group(1).strip()
        if not _is_valid_url(candidate):
            return None, "invalid thumbnail url (must start with https://)"
        thumb_url = candidate
        content = (content[:m_thumb.start()] + content[m_thumb.end():]).strip()

    # Extract --author-icon
    m_aicon = re.search(r"--author-icon\s+(\S+)", content, re.IGNORECASE)
    if m_aicon:
        candidate = m_aicon.group(1).strip()
        if not _is_valid_url(candidate):
            return None, f"invalid --author-icon url: {candidate}"
        author_icon = candidate
        content = (content[:m_aicon.start()] + content[m_aicon.end():]).strip()

    # Extract --author (surrounded by quotes or up to next flag) - allow hyphens inside
    m_auth = re.search(r'--author\s+(?:"([^"]+)"|(.+?))(?=\s+--\w|\s*$)', content, re.IGNORECASE | re.DOTALL)
    if m_auth:
        author_name = (m_auth.group(1) or m_auth.group(2)).strip()
        # remove stray trailing quote if any
        author_name = author_name.strip('"')
        content = (content[:m_auth.start()] + content[m_auth.end():]).strip()

    # Extract --url
    m_url = re.search(r"--url\s+(\S+)", content, re.IGNORECASE)
    if m_url:
        candidate = m_url.group(1).strip()
        if not _is_valid_url(candidate):
            return None, f"invalid --url: {candidate}"
        title_url = candidate
        content = (content[:m_url.start()] + content[m_url.end():]).strip()

    # Extract --footer (surrounded by quotes or up to next flag) - allow hyphens
    m_foot = re.search(r'--footer\s+(?:"([^"]+)"|(.+?))(?=\s+--\w|\s*$)', content, re.IGNORECASE | re.DOTALL)
    if m_foot:
        footer_text = (m_foot.group(1) or m_foot.group(2)).strip().strip('"')
        content = (content[:m_foot.start()] + content[m_foot.end():]).strip()

    # Extract --field entries - robust: capture name | value with optional --inline
    # Use iterative find with lookahead for next --field or --\w or end
    field_pattern = re.compile(r'--field\s+(?:"([^"]+)"|(.+?))(?=\s+--field|\s+--\w+?(?=\s)|$)', re.IGNORECASE | re.DOTALL)
    field_matches = list(field_pattern.finditer(content))
    for fm in field_matches:
        f_raw = (fm.group(1) or fm.group(2)).strip()
        is_inline = False
        if re.search(r"--inline\b", f_raw, re.IGNORECASE):
            is_inline = True
            f_raw = re.sub(r"--inline\b", "", f_raw, flags=re.IGNORECASE).strip()
        if "|" in f_raw:
            f_name, f_val = f_raw.split("|", 1)
            fields.append((f_name.strip(), f_val.strip(), is_inline))
        else:
            # no | separator, treat whole as name with empty value
            fields.append((f_raw.strip(), "\u200b", is_inline))

    if field_matches:
        content = field_pattern.sub('', content).strip()

    # Parse title | description
    parts = content.split("|", 1)
    title = parts[0].strip()
    desc = parts[1].strip() if len(parts) > 1 else None

    if not title:
        return None, "Title is required before the ` | ` divider."

    # Validation: Discord limits
    if len(title) > MAX_TITLE_LEN:
        return None, f"Title too long ({len(title)}/{MAX_TITLE_LEN})."
    if desc and len(desc) > MAX_DESC_LEN:
        return None, f"Description too long ({len(desc)}/{MAX_DESC_LEN})."
    if footer_text and len(footer_text) > MAX_FOOTER_LEN:
        return None, f"Footer too long ({len(footer_text)}/{MAX_FOOTER_LEN})."
    if author_name and len(author_name) > MAX_AUTHOR_LEN:
        return None, f"Author name too long ({len(author_name)}/{MAX_AUTHOR_LEN})."
    for f_name, f_val, _ in fields:
        if len(f_name) > MAX_FIELD_NAME_LEN:
            return None, f"Field name too long ({len(f_name)}/{MAX_FIELD_NAME_LEN}): {f_name[:30]}..."
        if len(f_val) > MAX_FIELD_VALUE_LEN:
            return None, f"Field value too long ({len(f_val)}/{MAX_FIELD_VALUE_LEN}) for field '{f_name[:20]}'."
    # total length check
    total = len(title) + (len(desc) if desc else 0)
    total += sum(len(n) + len(v) for n, v, _ in fields)
    total += len(footer_text) if footer_text else 0
    total += len(author_name) if author_name else 0
    if total > MAX_TOTAL_LEN:
        return None, f"Embed too large ({total}/{MAX_TOTAL_LEN} chars). Reduce fields/description."

    embed = discord.Embed(title=title, color=color)
    if desc:
        embed.description = desc
    if title_url:
        embed.url = title_url
    if image_url:
        if not _is_valid_url(image_url):
            return None, "invalid image url (must start with https://)"
        embed.set_image(url=image_url)
    if thumb_url:
        if not _is_valid_url(thumb_url):
            return None, "invalid thumbnail url (must start with https://)"
        embed.set_thumbnail(url=thumb_url)
    if footer_text:
        embed.set_footer(text=footer_text)
    if author_name:
        embed.set_author(name=author_name, icon_url=author_icon if author_icon else None)
    if add_timestamp:
        embed.timestamp = datetime.now(timezone.utc)

    for f_name, f_val, f_inline in fields:
        embed.add_field(name=f_name or "\u200b", value=f_val or "\u200b", inline=f_inline)

    return embed, None


class EmbedMaker(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _staff(self, ctx) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and (perms.administrator or perms.manage_messages))

    @commands.group(name="embed", invoke_without_command=True)
    @help_meta(
        usage="`.embed <title> | <description> [--color hex] [--image url] [--thumb url] [--footer text] [--author name] [--url link] [--timestamp]`",
        desc="creates and posts a custom embed in the current channel",
        section="Theme",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[
            ".embed Server News | Welcome our new members to the server! --color blurple",
            ".embed Event | Movie night this Friday --color #707080 --thumb https://i.imgur.com/example.png --footer \"Starts at 8 PM UTC\"",
            ".embed Rules | 1. Be polite\n2. No spam --color dark --timestamp",
            ".embed json {\"title\": \"Discohook Export\", \"description\": \"Hello!\", \"color\": 1184278}",
            ".embed edit 1234567890 Updated Title | New description",
            ".embed raw 1234567890",
        ],
        params=[
            {"name": "content", "type": "str", "required": True, "desc": "`<title> | <description>` syntax with optional `--color`, `--image`, `--thumb`, `--footer`, `--author`, `--url`, `--timestamp` flags."},
        ],
        note="requires administrator or manage messages. deletes invoking command on success.",
    )
    async def embed(self, ctx: commands.Context, *, content: str = None):
        if not await self._staff(ctx):
            return await ctx.send("-# staff only")
        if not content:
            return await ctx.send(
                "-# usage: `.embed <title> | <description>` — flags: `--color`, `--image`, `--thumb`, `--footer`, `--author`, `--url`, `--timestamp`"
            )

        embed, err = _build_embed_from_text(content, author_member=ctx.author, attachments=ctx.message.attachments, guild_id=ctx.guild.id if ctx.guild else None)
        if err:
            return await ctx.send(f"-# {err}")

        try:
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass
        except discord.HTTPException:
            await ctx.send("-# couldn't send embed")

    @embed.command(name="json")
    @help_meta(
        usage="`.embed json <json_payload>`",
        desc="parses and posts a raw discord embed json payload",
        section="Theme",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[
            '.embed json {"title": "Announcement", "description": "Hello world", "color": 1184278}',
        ],
        params=[
            {"name": "payload", "type": "str", "required": True, "desc": "Valid Discord embed JSON string or attached .json file."},
        ],
        note="supports raw dict or list containing embeds.",
    )
    async def embed_json(self, ctx: commands.Context, *, payload: str = None):
        if not await self._staff(ctx):
            return await ctx.send("-# staff only")

        # Check attachment if payload is empty
        if not payload and ctx.message.attachments:
            att = ctx.message.attachments[0]
            if att.filename.endswith(".json") or (att.content_type and "json" in att.content_type):
                if att.size > MAX_ATTACH_SIZE:
                    return await ctx.send(f"-# file too large ({att.size} bytes). Max {MAX_ATTACH_SIZE} bytes.")
                payload_bytes = await att.read()
                if len(payload_bytes) > MAX_ATTACH_SIZE:
                    return await ctx.send("-# file too large after read")
                try:
                    payload = payload_bytes.decode("utf-8")
                except Exception:
                    return await ctx.send("-# could not decode file as utf-8")

        if not payload:
            return await ctx.send("-# usage: `.embed json <valid JSON>` or upload a `.json` file")

        clean_json = payload.strip("` \n")
        if clean_json.startswith("json"):
            clean_json = clean_json[4:].strip()

        try:
            data = json.loads(clean_json)
        except Exception:
            return await ctx.send("-# invalid json payload")

        embeds = []
        if isinstance(data, list):
            for item in data[:10]:
                if isinstance(item, dict):
                    if "embeds" in item and isinstance(item["embeds"], list):
                        for sub in item["embeds"][:10]:
                            if isinstance(sub, dict):
                                embeds.append(discord.Embed.from_dict(sub))
                    else:
                        embeds.append(discord.Embed.from_dict(item))
        elif isinstance(data, dict):
            if "embeds" in data and isinstance(data["embeds"], list):
                for item in data["embeds"][:10]:
                    if isinstance(item, dict):
                        embeds.append(discord.Embed.from_dict(item))
            else:
                embeds.append(discord.Embed.from_dict(data))

        embeds = embeds[:10]
        if not embeds:
            return await ctx.send("-# no valid embed objects found in json")

        err = _validate_embeds(embeds)
        if err:
            return await ctx.send(f"-# {err}")

        try:
            await ctx.send(embeds=embeds, allowed_mentions=discord.AllowedMentions.none())
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass
        except discord.HTTPException:
            await ctx.send("-# failed to send embed json")

    @embed.command(name="raw")
    @help_meta(
        usage="`.embed raw <message_id_or_link>`",
        desc="extracts the raw json payload of an existing embed in the channel",
        section="Theme",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[
            ".embed raw 123456789012345678",
        ],
        params=[
            {"name": "message", "type": "message", "required": True, "desc": "Message ID or URL containing the embed."},
        ],
    )
    async def embed_raw(self, ctx: commands.Context, message: discord.Message = None):
        if not await self._staff(ctx):
            return await ctx.send("-# staff only")
        if not message:
            return await ctx.send("-# usage: `.embed raw <message_id_or_link>`")

        if not message.embeds:
            return await ctx.send("-# that message does not contain any embeds")

        embed_dict = message.embeds[0].to_dict()
        formatted = json.dumps(embed_dict, indent=2)

        if len(formatted) > 1950:
            file = discord.File(io.StringIO(formatted), filename="embed.json")
            return await ctx.send("-# embed payload is large, attached below:", file=file)

        await ctx.send(f"```json\n{formatted}\n```")

    @embed.command(name="edit")
    @help_meta(
        usage="`.embed edit <message_id> <title> | <description> [flags]`",
        desc="edits an existing embed previously sent by the bot",
        section="Theme",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[
            ".embed edit 1234567890 Updated Title | New description",
            ".embed edit 1234567890 #general 1234567890 Updated Title | New description",
        ],
        params=[
            {"name": "message_id", "type": "int", "required": True, "desc": "ID of the bot message to edit."},
            {"name": "content", "type": "str", "required": True, "desc": "New embed content in `<title> | <description>` syntax with flags."},
        ],
    )
    async def embed_edit(self, ctx: commands.Context, message_id: int, *, content: str = None):
        if not await self._staff(ctx):
            return await ctx.send("-# staff only")
        if not content:
            return await ctx.send("-# usage: `.embed edit <message_id> <title> | <description>`")

        target_channel = ctx.channel
        remaining = content.strip()
        potential_channel = None
        if remaining:
            first_token = remaining.split(None, 1)[0]
            try:
                tok = first_token.strip("<#>")
                if tok.isdigit():
                    ch = ctx.guild.get_channel(int(tok)) if ctx.guild else None
                    if ch is not None and isinstance(ch, discord.TextChannel) and len(remaining.split(None, 1)) > 1:
                        potential_channel = ch
                        remaining = remaining.split(None, 1)[1]
            except Exception:
                pass
        if potential_channel:
            if not is_owner_or_creator(ctx) and not potential_channel.permissions_for(ctx.author).view_channel:
                return await ctx.send("-# you can't access that channel")
            target_channel = potential_channel
            content = remaining
        else:
            content = remaining if remaining else content

        try:
            target_msg = await target_channel.fetch_message(message_id)
        except discord.NotFound:
            if target_channel != ctx.channel:
                try:
                    target_msg = await ctx.channel.fetch_message(message_id)
                except Exception:
                    return await ctx.send(f"-# message not found in {target_channel.mention if hasattr(target_channel,'mention') else 'that channel'}")
            else:
                return await ctx.send("-# message not found in this channel")
        except discord.HTTPException:
            return await ctx.send("-# error fetching message")

        if target_msg.author.id != self.bot.user.id:
            return await ctx.send("-# can only edit messages sent by the bot")

        stripped = content.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
            try:
                data = json.loads(stripped)
                if isinstance(data, list):
                    if data and isinstance(data[0], dict):
                        new_embed = discord.Embed.from_dict(data[0])
                    else:
                        return await ctx.send("-# invalid json list: no embed dict")
                elif isinstance(data, dict):
                    if "embeds" in data and isinstance(data["embeds"], list) and data["embeds"]:
                        new_embed = discord.Embed.from_dict(data["embeds"][0])
                    elif "embed" in data and isinstance(data["embed"], dict):
                        new_embed = discord.Embed.from_dict(data["embed"])
                    else:
                        new_embed = discord.Embed.from_dict(data)
                else:
                    return await ctx.send("-# invalid json")
                err = _validate_embeds([new_embed])
                if err:
                    return await ctx.send(f"-# {err}")
            except Exception:
                return await ctx.send("-# invalid json payload")
        else:
            new_embed, err = _build_embed_from_text(content, author_member=ctx.author, attachments=ctx.message.attachments, guild_id=ctx.guild.id if ctx.guild else None)
            if err:
                return await ctx.send(f"-# {err}")

        try:
            await target_msg.edit(embed=new_embed, allowed_mentions=discord.AllowedMentions.none())
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except discord.HTTPException:
            await ctx.send("-# failed to edit message")


async def setup(bot: commands.Bot):
    await bot.add_cog(EmbedMaker(bot))
