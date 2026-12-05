"""
cogs/snipe.py  —  deleted / edited message and removed-reaction sniping
"""

import asyncio
import logging
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone

import discord
from discord.ext import commands
from discord.utils import utcnow

from utils import get_bait_settings, get_embed_color, help_meta, is_owner_or_creator

log = logging.getLogger(__name__)

COG_META = {
    "category": "fun",
    "label": "Fun",
    "desc": "Snipe deleted/edited messages and removed reactions.",
}

_SNIPE_KEEP = 50  # per-channel history
_SNIPE_TTL = 24 * 60 * 60  # 24h TTL
_SNIPE_MAX_CHANNELS_PER_GUILD = 50
_SNIPE_MAX_CHANNELS = 500


def _add_attachments(embed: discord.Embed, images: list[str], sticker: str | None, label: str) -> None:
    """Set the embed image to the first attachment (or sticker), and add the rest as fields.

    When a sticker takes the image slot, ALL attachments go to fields (otherwise
    the first attachment would be silently dropped).
    """
    if sticker:
        embed.set_image(url=sticker)
        start = 0
    elif images:
        embed.set_image(url=images[0])
        start = 1
    else:
        return
    for i, url in enumerate(images[start:], start=start + 1):
        embed.add_field(name=f"{label} {i}", value=f"[attachment {i}]({url})", inline=False)


def _render_deleted_embed(snap: dict, guild_id: int, n: int) -> discord.Embed:
    # truncation to avoid 4096 limit
    content = (snap["content"] or "*no text*")[:4000]
    embed = discord.Embed(
        description=content,
        color=get_embed_color(guild_id),
        timestamp=datetime.fromtimestamp(snap["deleted_at"], tz=timezone.utc),
    )
    # snap stores snapshot strings, not live objects
    embed.set_author(name=snap.get("author_name", "Unknown"), icon_url=snap.get("avatar"))
    embed.set_footer(
        text=f"snipe #{n} · deleted {int(utcnow().timestamp() - snap['deleted_at'])}s ago"
    )
    if snap["reference"]:
        embed.add_field(name="replying to", value=snap["reference"][:150], inline=False)
    _add_attachments(embed, snap["attachments"], snap["sticker"], "attachment")
    return embed


def _render_edit_embed(snap: dict, guild_id: int, n: int) -> discord.Embed:
    content = (snap["content"] or "*no text*")[:4000]
    embed = discord.Embed(
        description=content,
        color=get_embed_color(guild_id),
        timestamp=datetime.fromtimestamp(snap["edited_at"], tz=timezone.utc),
    )
    embed.set_author(name=snap.get("author_name", "Unknown"), icon_url=snap.get("avatar"))
    embed.set_footer(
        text=f"edit #{n} · edited {int(utcnow().timestamp() - snap['edited_at'])}s ago"
    )
    embed.add_field(
        name="message",
        value=f"[jump]({snap['jump_url']})",
        inline=False,
    )
    _add_attachments(embed, snap["attachments"], snap["sticker"], "attachment")
    return embed


def _reaction_emoji_str(emoji) -> str:
    """Render a reaction emoji as a display string (unicode passthrough, custom → <:name:id>)."""
    if isinstance(emoji, str):
        return emoji
    if getattr(emoji, "animated", False):
        return f"<a:{emoji.name}:{emoji.id}>"
    # custom emoji has id
    if getattr(emoji, "id", None):
        return f"<:{emoji.name}:{emoji.id}>"
    return str(emoji)


def _render_reaction_embed(snap: dict, guild_id: int, n: int) -> discord.Embed:
    author_name = snap.get("message_author_name", "someone")
    embed = discord.Embed(
        description=(
            f"removed {snap['emoji']} on **{author_name}**'s "
            f"[message]({snap['message_jump_url']})"
        ),
        color=get_embed_color(guild_id),
        timestamp=datetime.fromtimestamp(snap["removed_at"], tz=timezone.utc),
    )
    embed.set_author(name=snap.get("reactor_name", "Unknown"), icon_url=snap.get("reactor_avatar"))
    embed.set_footer(
        text=f"rsnipe #{n} · removed {int(utcnow().timestamp() - snap['removed_at'])}s ago"
    )
    return embed


def _can_snipe(ctx: commands.Context) -> bool:
    """Check if user can use snipe. Requires manage_messages."""
    # DM guard already done before
    perms = ctx.channel.permissions_for(ctx.author)
    return bool(getattr(perms, "manage_messages", False))


class Snipe(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._deleted: OrderedDict[tuple[int, int], deque] = OrderedDict()
        self._edited: OrderedDict[tuple[int, int], deque] = OrderedDict()
        self._reactions: OrderedDict[tuple[int, int], deque] = OrderedDict()

    def _prune_channel_store(
        self,
        store: OrderedDict[tuple[int, int], deque],
        key: tuple[int, int],
        ts_key: str,
        now: float | None = None,
    ) -> deque | None:
        dq = store.get(key)
        if not dq:
            store.pop(key, None)
            return None
        cutoff = (now if now is not None else utcnow().timestamp()) - _SNIPE_TTL
        kept = [item for item in dq if float(item.get(ts_key, 0) or 0) >= cutoff]
        if len(kept) != len(dq):
            dq.clear()
            dq.extend(kept)
        if not dq:
            store.pop(key, None)
            return None
        store.move_to_end(key)
        return dq

    def _record_snap(
        self,
        store: OrderedDict[tuple[int, int], deque],
        key: tuple[int, int],
        snap: dict,
        ts_key: str,
    ) -> None:
        now = utcnow().timestamp()
        dq = self._prune_channel_store(store, key, ts_key, now=now)
        if dq is None:
            dq = deque(maxlen=_SNIPE_KEEP)
            store[key] = dq
        dq.appendleft(snap)
        store.move_to_end(key)

        guild_id = key[0]
        guild_keys = [k for k in store.keys() if k[0] == guild_id]
        if len(guild_keys) > _SNIPE_MAX_CHANNELS_PER_GUILD:
            for old_k in guild_keys[: len(guild_keys) - _SNIPE_MAX_CHANNELS_PER_GUILD]:
                store.pop(old_k, None)

        while len(store) > _SNIPE_MAX_CHANNELS:
            store.popitem(last=False)

    def _cleanup_guild(self, guild_id: int):
        for store in (self._deleted, self._edited, self._reactions):
            for key in list(store.keys()):
                if key[0] == guild_id:
                    store.pop(key, None)

    def _cleanup_channel(self, guild_id: int, channel_id: int):
        key = (guild_id, channel_id)
        self._deleted.pop(key, None)
        self._edited.pop(key, None)
        self._reactions.pop(key, None)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self._cleanup_guild(guild.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        try:
            self._cleanup_channel(channel.guild.id, channel.id)
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.guild is None:
            return
        if get_bait_settings(message.guild.id).get("channel_id") == str(message.channel.id):
            return
        author = getattr(message, "author", None)
        if author is None or getattr(author, "bot", False):
            return
        # also guard partial messages where content may be missing
        try:
            content = getattr(message, "content", "") or ""
        except Exception:
            content = ""
        key = (message.guild.id, message.channel.id)
        snap = {
            "content": content[:4000],
            "author_name": getattr(author, "display_name", str(author))[:256],
            "author_id": getattr(author, "id", None),
            "avatar": getattr(getattr(author, "display_avatar", None), "url", None),
            "attachments": [a.url for a in getattr(message, "attachments", [])],
            "sticker": message.stickers[0].url if getattr(message, "stickers", None) else None,
            "deleted_at": utcnow().timestamp(),
            # resolved is a DeletedReferencedMessage (no .content) when the
            # replied-to message was itself deleted — getattr handles that.
            "reference": getattr(getattr(message.reference, "resolved", None), "content", None) if getattr(message, "reference", None) else None,
        }
        self._record_snap(self._deleted, key, snap, "deleted_at")

    @commands.Cog.listener()
    async def on_bulk_message_delete(self, messages: list[discord.Message]):
        for m in messages:
            try:
                await self.on_message_delete(m)
            except Exception:
                continue

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        # fallback for uncached bulk deletes - we can't recover content, but keep structure
        pass

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if after.guild is None or getattr(after.author, "bot", False):
            return
        # ignore if content AND attachments/stickers unchanged
        before_content = getattr(before, "content", "")
        after_content = getattr(after, "content", "")
        before_atts = [a.url for a in getattr(before, "attachments", [])]
        after_atts = [a.url for a in getattr(after, "attachments", [])]
        before_sticker = before.stickers[0].url if getattr(before, "stickers", None) else None
        after_sticker = after.stickers[0].url if getattr(after, "stickers", None) else None
        if before_content == after_content and before_atts == after_atts and before_sticker == after_sticker:
            return
        key = (after.guild.id, after.channel.id)
        snap = {
            "content": (before_content or "")[:4000],
            "author_name": getattr(before.author, "display_name", str(before.author))[:256] if getattr(before, "author", None) else "Unknown",
            "author_id": getattr(getattr(before, "author", None), "id", None),
            "avatar": getattr(getattr(getattr(before, "author", None), "display_avatar", None), "url", None),
            "attachments": before_atts,
            "sticker": before_sticker,
            "edited_at": utcnow().timestamp(),
            "jump_url": getattr(before, "jump_url", ""),
        }
        self._record_snap(self._edited, key, snap, "edited_at")

    @commands.Cog.listener()
    async def on_reaction_remove(self, reaction: discord.Reaction, user: discord.User):
        message = reaction.message
        if message.guild is None or getattr(user, "bot", False):
            return
        key = (message.guild.id, message.channel.id)
        snap = {
            "emoji": _reaction_emoji_str(reaction.emoji),
            "reactor_name": getattr(user, "display_name", str(user))[:256],
            "reactor_id": getattr(user, "id", None),
            "reactor_avatar": getattr(getattr(user, "display_avatar", None), "url", None),
            "message_author_name": getattr(getattr(message, "author", None), "display_name", "someone")[:256] if getattr(message, "author", None) else "someone",
            "message_author_id": getattr(getattr(message, "author", None), "id", None),
            "message_jump_url": getattr(message, "jump_url", ""),
            "removed_at": utcnow().timestamp(),
        }
        self._record_snap(self._reactions, key, snap, "removed_at")

    @commands.command(name="snipe", aliases=["s"])
    @help_meta(
        usage="`.snipe [n]`",
        desc="shows the last deleted message in this channel (or the nth one)",
        section="Fun",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[".snipe", ".s 2"],
        params=[
            {
                "name": "n",
                "type": "int",
                "required": False,
                "desc": "Which deleted message to show, 1 = most recent.",
            },
        ],
        note="requires manage messages. keeps up to 50 per channel for 24h.",
    )
    async def snipe(self, ctx: commands.Context, n: int = 1):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not ctx.channel.permissions_for(ctx.author).manage_messages:
            return await ctx.send("-# you need `Manage Messages` to use snipe.")
        if n < 1:
            return await ctx.send("-# `n` has to be at least 1")
        key = (ctx.guild.id, ctx.channel.id)
        dq = self._prune_channel_store(self._deleted, key, "deleted_at")
        if not dq or n > len(dq):
            return await ctx.send("-# nothing deleted here. yet.")
        snap = dq[n - 1]
        await ctx.send(embed=_render_deleted_embed(snap, ctx.guild.id, n), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="esnipe", aliases=["es"])
    @help_meta(
        usage="`.esnipe [n]`",
        desc="shows the last edited message's pre-edit content in this channel",
        section="Fun",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[".esnipe", ".es 2"],
        params=[
            {
                "name": "n",
                "type": "int",
                "required": False,
                "desc": "Which edit to show, 1 = most recent.",
            },
        ],
        note="requires manage messages. only pre-edit content is shown (24h TTL).",
    )
    async def esnipe(self, ctx: commands.Context, n: int = 1):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not ctx.channel.permissions_for(ctx.author).manage_messages:
            return await ctx.send("-# you need `Manage Messages` to use snipe.")
        if n < 1:
            return await ctx.send("-# `n` has to be at least 1")
        key = (ctx.guild.id, ctx.channel.id)
        dq = self._prune_channel_store(self._edited, key, "edited_at")
        if not dq or n > len(dq):
            return await ctx.send("-# nothing edited here. yet.")
        snap = dq[n - 1]
        await ctx.send(embed=_render_edit_embed(snap, ctx.guild.id, n), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="rsnipe", aliases=["rs"])
    @help_meta(
        usage="`.rsnipe [n]`",
        desc="shows the last removed reaction in this channel (or the nth one)",
        section="Fun",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[".rsnipe", ".rs 2"],
        params=[
            {
                "name": "n",
                "type": "int",
                "required": False,
                "desc": "Which removed reaction to show, 1 = most recent.",
            },
        ],
        note="requires manage messages. keeps up to 50 per channel for 24h.",
    )
    async def rsnipe(self, ctx: commands.Context, n: int = 1):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not ctx.channel.permissions_for(ctx.author).manage_messages:
            return await ctx.send("-# you need `Manage Messages` to use snipe.")
        if n < 1:
            return await ctx.send("-# `n` has to be at least 1")
        key = (ctx.guild.id, ctx.channel.id)
        dq = self._prune_channel_store(self._reactions, key, "removed_at")
        if not dq or n > len(dq):
            return await ctx.send("-# no reactions removed here. yet.")
        snap = dq[n - 1]
        await ctx.send(embed=_render_reaction_embed(snap, ctx.guild.id, n), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="clearsnipe", aliases=["csnipe"])
    @help_meta(
        usage="`.clearsnipe`",
        desc="clears deleted, edited, and reaction snipe history in this channel",
        section="Fun",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[".clearsnipe", ".csnipe"],
        params=[],
        note="requires manage messages permission",
    )
    async def clearsnipe(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not (ctx.channel.permissions_for(ctx.author).manage_messages or is_owner_or_creator(ctx)):
            return await ctx.send("-# manage messages required")
        self._cleanup_channel(ctx.guild.id, ctx.channel.id)
        try:
            await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
        except (discord.Forbidden, discord.HTTPException):
            await ctx.send("-# snipes cleared")


async def setup(bot: commands.Bot):
    await bot.add_cog(Snipe(bot))
