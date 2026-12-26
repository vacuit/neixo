import asyncio
import math
import os
import random
import re
import sys
import tempfile
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import discord
from discord.ext import commands

from utils import (
    CREATOR_ID,
    PRIMARY_GUILD_ID,
    check_gif_cooldown,
    get_config,
    get_embed_color,
    gif_cooldown_msg,
    help_meta,
    is_creator,
    is_owner_or_creator,
    log_audit,
)
from v2ui import (
    OwnedLayoutView,
    action_button,
    panel,
    refresh,
    send_panel,
    sep,
    title_row,
)

# ── cogs/misc.py ──────────────────────────────────────────────
COG_META = {
    "category": "utility",
    "label": "Utility",
    "desc": "Core bot diagnostics, latency checks, and utility tools.",
}

async def _tcp_ping(host: str, port: int, timeout: float = 3.0):
    """TCP-connect ping. Returns connect time in ms, or None on failure/timeout."""
    try:
        t0 = time.perf_counter()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
        elapsed = (time.perf_counter() - t0) * 1000
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return elapsed
    except Exception:
        return None


# fake "places" for .ping — pure flavor, no real network meaning
_PING_TARGETS = [
    "north korea", "draco", "the void", "no one", "god himself",
    "the moon", "mars", "absolutely nobody", "discord HQ", "the abyss",
    "narnia", "atlantis", "shawty", "ur mom", "the great wall",
    "the cloud", "lavalink", "the server", "bro",
    "wonderland", "the matrix", "skynet", "area 51", "antarctica",
]


# ── The Cog ───────────────────────────────────────────────────

class MiscCog(commands.Cog, name="Misc"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.session: aiohttp.ClientSession | None = None
        self._target_user_cache: tuple[discord.User | None, float] | None = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10),
            connector=aiohttp.TCPConnector(limit=10),
        )

    async def cog_unload(self):
        if self.session and not self.session.closed:
            try:
                await self.session.close()
                # optionally wait closed without blocking indefinitely
                try:
                    await asyncio.wait_for(self.session.wait_closed(), timeout=2.0)
                except Exception:
                    pass
            except Exception:
                pass
        self.session = None

    # ── ping ────────────────────────────────────────────────
    @commands.command(name="ping")
    @help_meta(
        usage="`.ping`",
        desc="measures websocket heartbeat latency and live message round-trip time",
        section="Utility",
        perm_tier="public",
        examples=[".ping"],
        params=[],
        note="displays heartbeat latency and discord rest round-trip acknowledgement time.",
    )
    async def ping_prefix(self, ctx):
        # `ws_ms` = websocket heartbeat to Discord (bot.latency).
        # `rtt_ms` = round-trip of actually sending a message to Discord
        # and getting an ack back (perf_counter delta around ctx.send).
        # The bold target name is purely flavor — a random absurd "place"
        # the bot pretends to ping.
        try:
            lat = self.bot.latency
            if isinstance(lat, float) and math.isnan(lat):
                ws_ms = 0
            else:
                ws_ms = round(lat * 1000) if lat is not None else 0
        except (ValueError, TypeError, OverflowError):
            ws_ms = 0
        target = random.choice(_PING_TARGETS)

        t0 = time.perf_counter()
        try:
            msg = await ctx.send(f"took `{ws_ms}ms` to ping **{target}**", allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            return
        except discord.HTTPException:
            return
        rtt_ms = (time.perf_counter() - t0) * 1000
        try:
            # Ensure no accidental mentions trigger in the edit
            await msg.edit(
                content=f"took `{ws_ms}ms` to ping **{target}** (edit: `{rtt_ms:.1f}ms`)",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            pass
        except discord.HTTPException:
            pass
        except Exception:
            pass

    # ── link ────────────────────────────────────────────────
    @commands.command(name="link")
    @help_meta(
        usage="`.link`",
        desc="displays configured project and invite links",
        section="Utility",
        perm_tier="public",
        examples=[".link"],
        params=[],
        note="configured via PORTAL_URL and DISCORD_INVITE_URL.",
    )
    async def link(self, ctx):
        portal_url = (os.getenv("PORTAL_URL") or "").strip() or "https://github.com/vacuit/neixo"
        invite_url = (os.getenv("DISCORD_INVITE_URL") or "").strip()
        embed = discord.Embed(
            title="neixo links",
            description=invite_url or portal_url,
            url=portal_url,
            color=get_embed_color(ctx.guild.id if ctx.guild else 0),
        )
        if invite_url and portal_url != invite_url:
            embed.set_footer(text=f"{portal_url} · {invite_url}")
        else:
            embed.set_footer(text=portal_url)

        try:
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            pass

    # ── status ───────────────────────────────────────────────
    @commands.command(name="status")
    @help_meta(
        usage="`.status`",
        desc="displays uptime, rss memory, lavalink metrics, and voice states",
        section="Utility",
        perm_tier="public",
        examples=[".status"],
        params=[],
        note="reads memory from `/proc/self/status` and polls live lavalink rest `/v4/stats`.",
    )
    async def status(self, ctx):
        bot = self.bot

        # uptime
        start = getattr(bot, "start_time", None)
        if start:
            delta = discord.utils.utcnow() - start
            total = int(delta.total_seconds())
            d, rem = divmod(total, 86400)
            h, rem = divmod(rem, 3600)
            m, s = divmod(rem, 60)
            if d:
                uptime_str = f"{d}d {h}h {m}m"
            elif h:
                uptime_str = f"{h}h {m}m"
            elif m:
                uptime_str = f"{m}m {s}s"
            else:
                uptime_str = f"{s}s"
        else:
            uptime_str = "unknown"

        # memory (linux /proc; works under PM2 on ubuntu) - offload to thread
        rss_mb = 0.0
        try:
            def _read_mem():
                with open("/proc/self/status") as f:
                    for line in f:
                        if line.startswith("VmRSS:"):
                            return int(line.split()[1]) / 1024
                return 0.0
            rss_mb = await asyncio.to_thread(_read_mem)
        except (OSError, ValueError, Exception):
            pass

        # latency with NaN guard
        try:
            lat = bot.latency
            ws_ms = 0 if (lat is None or (isinstance(lat, float) and math.isnan(lat))) else round(lat * 1000)
        except Exception:
            ws_ms = 0

        # lavalink: state · ping · RAM (when connected)
        try:
            wavelink_mod = sys.modules.get("wavelink")
            nodes = list(wavelink_mod.Pool.nodes.values()) if wavelink_mod is not None else []
        except Exception:
            nodes = []
        if nodes:
            node = nodes[0]
            ll_state = getattr(node.status, "name", str(node.status)).lower()
            ll_uri = os.getenv("LAVALINK_URI", "http://localhost:2333")
            ll_pass = os.getenv("LAVALINK_PASS", "youshallnotpass")
            ll_ping = None
            ll_ram = None
            if ll_state == "connected":
                # TCP ping to the node (cheap, ≤2s timeout)
                try:
                    parsed = urllib.parse.urlparse(ll_uri)
                    host = parsed.hostname or "localhost"
                    port = parsed.port or 2333
                    ll_ping = await _tcp_ping(host, port, timeout=2.0)
                except Exception:
                    pass
                # RAM via /v4/stats (the wavelink node already speaks this) - reuse self.session
                try:
                    sess = self.session
                    if sess and not sess.closed:
                        async with sess.get(
                            f"{ll_uri.rstrip('/')}/v4/stats",
                            headers={"Authorization": ll_pass},
                            timeout=aiohttp.ClientTimeout(total=2),
                        ) as r:
                            if r.status == 200:
                                data = await r.json()
                                used = (data.get("memory") or {}).get("used", 0)
                                ll_ram = used / (1024 * 1024)
                except Exception:
                    pass
            ll_str = ll_state
            if ll_ping is not None:
                ll_str += f" · `{ll_ping:.1f}ms`"
            if ll_ram is not None:
                ll_str += f" · `{ll_ram:.0f}MB`"
        else:
            ll_str = "no node"

        # active voice connections
        vcs = len(bot.voice_clients)

        # primary guild context (or current guild)
        guild = ctx.guild or (bot.get_guild(PRIMARY_GUILD_ID) if PRIMARY_GUILD_ID else None)
        color = get_embed_color(guild.id) if guild else 0xFF0000

        embed = discord.Embed(
            title="status",
            description=f"-# active in **{guild.name}**" if guild else "-# active",
            color=color,
        )
        if guild and guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        embed.add_field(name="uptime",    value=uptime_str,         inline=True)
        embed.add_field(name="latency",   value=f"{ws_ms}ms",       inline=True)
        embed.add_field(name="memory",    value=f"{rss_mb:.1f} MB", inline=True)
        embed.add_field(name="lavalink",  value=ll_str,             inline=True)
        embed.add_field(name="voice",     value=str(vcs),           inline=True)
        embed.add_field(name="members",   value=str(guild.member_count) if guild else "—", inline=True)

        # footer guard
        try:
            bot_name = bot.user.name if bot.user else "neixo"
            icon_url = bot.user.display_avatar.url if bot.user and getattr(bot.user, "display_avatar", None) else None
            embed.set_footer(
                text=f"{bot_name} • dev: fw_u",
                icon_url=icon_url,
            )
        except Exception:
            embed.set_footer(text="neixo • dev: fw_u")

        try:
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            try:
                await ctx.send(f"uptime {uptime_str} | latency {ws_ms}ms | memory {rss_mb:.1f}MB | lavalink {ll_str}", allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass

    # ── random ───────────────────────────────────────────────
    @commands.command(name='random')
    @help_meta(
        usage="`.random`",
        desc="picks a random active member from the server and tags them",
        section="Fun",
        perm_tier="public",
        examples=[".random"],
        params=[],
        note="picks randomly among non-bot guild members.",
    )
    async def random_member(self, ctx):
        if not ctx.guild:
            return await ctx.send("guild only — this command doesn't work in DMs.", allowed_mentions=discord.AllowedMentions.none())
        cooldown = check_gif_cooldown(ctx.author.id)
        if cooldown:
            if cooldown != "silent":
                return await ctx.send(gif_cooldown_msg(int(cooldown)), allowed_mentions=discord.AllowedMentions.none())
            return
        # guild.members cache may be incomplete without intents.members; best-effort fallback
        try:
            members = [m for m in ctx.guild.members if not getattr(m, "bot", False)]
        except Exception:
            members = []
        if not members:
            # attempt to fetch a few members if cache empty? fallback message
            await ctx.send("No members found (cache empty — try again later).", allowed_mentions=discord.AllowedMentions.none())
            return
        member = random.choice(members)
        await ctx.send(f"{member.mention}", allowed_mentions=discord.AllowedMentions.none())

    # ── dm ─────────────────────────────────────────────────
    @commands.command(name='dm')
    @help_meta(
        usage="`.dm @user <message>`",
        desc="sends a direct message to a user through the bot",
        section="Utility",
        perm_tier="whitelist",
        examples=[".dm @username hello!"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "The recipient user."},
            {"name": "message", "type": "str", "required": True, "desc": "The message content to deliver."},
        ],
        note="whitelisted staff only.",
    )
    async def dm_user(self, ctx, user: discord.User, *, message: str):
        if ctx.guild:
            guild_id = str(ctx.guild.id)
        else:
            guild_id = str(PRIMARY_GUILD_ID)

        # Single config load for all checks (was loading multiple times before)
        config = get_config()
        guild_config = config.get(guild_id, {})
        whitelist = guild_config.get('whitelist', [])

        is_wl = str(ctx.author.id) in {str(uid) for uid in whitelist}
        if not is_wl and not is_owner_or_creator(ctx):
            await ctx.send("no perms?", allowed_mentions=discord.AllowedMentions.none())
            return

        # sanitise message
        if len(message) > 1900:
            message = message[:1900]
        # prevent @everyone / @here via allowed_mentions none, but also trim
        if not message.strip():
            return await ctx.send("empty message.", allowed_mentions=discord.AllowedMentions.none())

        try:
            await user.send(message, allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(
                log_audit,
                "dm",
                ctx.guild.id if ctx.guild else PRIMARY_GUILD_ID,
                ctx.author.id,
                f"to={user.id} len={len(message)}",
            )
            try:
                await ctx.message.add_reaction("<:7079verifiedblacksimplified:1255031445806780467>")
            except (discord.Forbidden, discord.HTTPException):
                await ctx.send("sent.", allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await ctx.send("null", allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            await ctx.send("-# failed to send dm", allowed_mentions=discord.AllowedMentions.none())

    # ── dmcheck ──────────────────────────────────────────────
    @commands.command(name='dmcheck')
    @help_meta(
        usage="`.dmcheck @user`",
        desc="exports recent direct message history with a user to a text file",
        section="Utility",
        perm_tier="creator",
        owner=True,
        examples=[".dmcheck @username"],
        params=[
            {"name": "user", "type": "user", "required": True, "desc": "The user whose direct message history to export."},
        ],
        note="bot creator only. fetches up to 100 recent messages",
    )
    async def dm_check(self, ctx, user: discord.User):
        if not is_creator(ctx.author.id):
            return await ctx.send("-# creator only")

        try:
            dm_channel = user.dm_channel
            if not dm_channel:
                dm_channel = await user.create_dm()

            messages = [msg async for msg in dm_channel.history(limit=100, oldest_first=False)]
            # reverse to chronological for transcript
            messages = list(reversed(messages))

            if not messages:
                return await ctx.send("no messages found", allowed_mentions=discord.AllowedMentions.none())

            content = f"DM History with {user.name} ({user.id}) — last {len(messages)} messages\n"
            content += f"fetched at {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC\n"
            content += f"requested by {ctx.author} ({ctx.author.id})\n\n"

            for msg in messages:
                timestamp = msg.created_at.strftime("%Y-%m-%d %H:%M:%S")
                text = msg.content or ""
                # escape to avoid confusion; limit per line
                text = text.replace("\n", "\\n")[:1000]
                if msg.attachments:
                    text += " " + " ".join(f"[attachment: {a.filename}]" for a in msg.attachments)
                if msg.embeds:
                    text += " [embed]"
                # sanitize author name
                author_name = getattr(msg.author, "name", str(msg.author))[:64]
                content += f"[{timestamp}] {author_name}: {text}\n"
                if len(content) > 800000:  # cap total
                    content = content[:800000] + "\n[truncated]\n"
                    break

            # use sanitized filename by user id, not name, to prevent injection/collision
            safe_filename = f"dm_{user.id}.txt"
            # async file write to avoid blocking loop
            def _write_tmp():
                fd, tmppath = tempfile.mkstemp(suffix='.txt')
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8') as f:
                        f.write(content)
                except Exception:
                    try:
                        os.remove(tmppath)
                    except Exception:
                        pass
                    raise
                return tmppath
            tmppath = await asyncio.to_thread(_write_tmp)

            try:
                if isinstance(ctx.channel, discord.DMChannel) and ctx.guild is None:
                    await ctx.send(
                        file=discord.File(tmppath, filename=safe_filename),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                else:
                    try:
                        await ctx.author.send(
                            file=discord.File(tmppath, filename=safe_filename),
                        )
                        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")
                    except discord.Forbidden:
                        await ctx.send("-# couldn't DM transcript. check your privacy settings.")
                await asyncio.to_thread(
                    log_audit,
                    "dmcheck",
                    ctx.guild.id if ctx.guild else PRIMARY_GUILD_ID,
                    ctx.author.id,
                    f"target={user.id} msgs={len(messages)}",
                )
            finally:
                try:
                    await asyncio.to_thread(os.remove, tmppath)
                except Exception:
                    pass

        except discord.Forbidden:
            await ctx.send("-# no access to DMs.", allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            await ctx.send("-# failed to fetch dm history", allowed_mentions=discord.AllowedMentions.none())

    # ── Echo modal ────────────────────────────────────────────

class EchoModal(discord.ui.Modal, title="echo message"):
    message_text = discord.ui.TextInput(
        label="message",
        style=discord.TextStyle.paragraph,
        placeholder="Type your message here...",
        required=True,
        max_length=2000
    )

    async def on_submit(self, interaction: discord.Interaction):
        # defer early to satisfy 3s window
        try:
            await interaction.response.defer(ephemeral=True, thinking=False)
        except discord.InteractionResponded:
            pass
        except Exception:
            pass
        try:
            # send to channel after defer
            if interaction.channel:
                try:
                    await interaction.channel.send(self.message_text.value, allowed_mentions=discord.AllowedMentions.none())
                except discord.Forbidden:
                    await interaction.followup.send("-# missing perms to send in that channel", ephemeral=True)
                    return
                except Exception:
                    await interaction.followup.send("-# failed to send message", ephemeral=True)
                    return
            else:
                await interaction.followup.send("-# no channel context", ephemeral=True)
                return
            await interaction.followup.send("-# message sent", ephemeral=True)
            await asyncio.to_thread(
                log_audit,
                "echo_command",
                interaction.guild_id,
                interaction.user.id,
                f"Channel: {interaction.channel.id if interaction.channel else 'unknown'}, Message: {self.message_text.value[:50]}",
            )
        except Exception:
            try:
                if interaction.response.is_done():
                    await interaction.followup.send("-# failed to send message", ephemeral=True)
                else:
                    await interaction.response.send_message("-# failed to send message", ephemeral=True)
            except Exception:
                pass

class EchoButton(OwnedLayoutView):
    def __init__(self, requester_id: int, guild_id: int = 0):
        super().__init__(author_id=requester_id, timeout=60.0)
        self.requester_id = requester_id
        self.guild_id = guild_id
        uid = uuid.uuid4().hex[:8]
        btn = action_button(
            "open echo modal",
            self._on_open_modal,
            style=discord.ButtonStyle.secondary,
            custom_id=f"echo_modal_trigger:{requester_id}:{uid}",
        )
        container = panel(
            self.guild_id or None,
            discord.ui.TextDisplay("-# click below to open the echo modal"),
            discord.ui.ActionRow(btn),
        )
        self.add_item(container)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild:
            await interaction.response.send_message("-# servers only", ephemeral=True)
            return False
        is_creator_user = is_creator(interaction.user.id)
        is_admin = bool(getattr(interaction.user.guild_permissions, "administrator", False))
        if interaction.user.id == self.requester_id or is_creator_user or is_admin:
            return True
        await interaction.response.send_message("-# not yours", ephemeral=True)
        return False

    async def _on_open_modal(self, interaction: discord.Interaction):
        modal = EchoModal()
        await interaction.response.send_modal(modal)

class EchoCog(commands.Cog):
    COG_META = {
        "category": "utility",
        "label": "Utility",
        "desc": "Staff utility to send messages through the bot via interactive modal.",
    }

    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="echo")
    @help_meta(
        usage="`.echo`",
        desc="opens a modal to broadcast a message in the channel through the bot",
        section="Utility",
        perm_tier="staff",
        discord_perms=["manage_messages"],
        examples=[".echo"],
        params=[],
        note="requires administrator or manage messages permission.",
    )
    async def echo_prefix(self, ctx):
        if not ctx.guild:
            return await ctx.send("-# guild only", allowed_mentions=discord.AllowedMentions.none())
        perms = getattr(ctx.author, "guild_permissions", None)
        has_perm = bool(perms and (perms.administrator or perms.manage_messages))
        if not is_owner_or_creator(ctx) and not has_perm:
            await ctx.send("-# missing perms", allowed_mentions=discord.AllowedMentions.none())
            return

        view = EchoButton(ctx.author.id, guild_id=ctx.guild.id)
        await send_panel(ctx, view)

    # ── anime ────────────────────────────────────────────────
    @commands.command(name="anime")
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.anime <query>`",
        desc="searches for an anime via jikan and returns its link",
        section="Utility",
        perm_tier="public",
        examples=[".anime attack on titan", ".anime steins gate", ".anime solo leveling"],
        params=[
            {"name": "query", "type": "str", "required": True, "desc": "Anime title or keywords to search for."},
        ],
        note="uses the jikan api.",
    )
    async def anime(self, ctx, *, query: str):
        if not query:
            return await ctx.send("provide an anime name", allowed_mentions=discord.AllowedMentions.none())
        # reuse self.session if available
        async with ctx.typing():
            sess = None
            own = False
            # find MiscCog's session if available
            misc_cog = self.bot.get_cog("Misc")
            if misc_cog and getattr(misc_cog, "session", None) and not misc_cog.session.closed:
                sess = misc_cog.session
            else:
                sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
                own = True
            try:
                async with sess.get(
                    "https://api.jikan.moe/v4/anime",
                    params={"q": query, "limit": 1},
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status == 429:
                        retry = resp.headers.get("Retry-After")
                        return await ctx.send(f"rate limited, try again after {retry or 'a few'}s", allowed_mentions=discord.AllowedMentions.none())
                    if resp.status != 200:
                        return await ctx.send("search failed", allowed_mentions=discord.AllowedMentions.none())
                    data = await resp.json()
            except aiohttp.ClientConnectorError:
                return await ctx.send("search error: connection failed", allowed_mentions=discord.AllowedMentions.none())
            except asyncio.TimeoutError:
                return await ctx.send("search error: timed out", allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                return await ctx.send("search failed", allowed_mentions=discord.AllowedMentions.none())
            finally:
                if own and sess:
                    try:
                        await sess.close()
                    except Exception:
                        pass

            results = data.get("data", [])
            if not results:
                return await ctx.send(f"no results for `{query}`", allowed_mentions=discord.AllowedMentions.none())

            anime = results[0]
            mal_id = anime.get("mal_id")
            if not mal_id:
                return await ctx.send("no mal id found", allowed_mentions=discord.AllowedMentions.none())
            title = anime.get("title_english") or anime.get("title") or anime.get("title_japanese") or "Unknown"
            portal_url = (os.getenv("PORTAL_URL") or "").strip().rstrip("/")
            url = f"{portal_url}/watch/{mal_id}" if portal_url else (anime.get("url") or f"https://myanimelist.net/anime/{mal_id}")
            await ctx.send(f"**{title}**\n{url}", allowed_mentions=discord.AllowedMentions.none())

async def setup(bot: commands.Bot):
    await bot.add_cog(MiscCog(bot))
    await bot.add_cog(EchoCog(bot))
