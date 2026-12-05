"""
cogs/welcome.py  —  image welcome cards on member join
"""

import asyncio
import io
import logging
import time
from typing import Any

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils import DATA_DIR, get_embed_color, help_meta, is_owner_or_creator, load_json, safe_fetch_bytes, save_json
from v2ui import (
    OwnedLayoutView,
    action_button,
    edit_button,
    panel,
    refresh,
    send_panel,
    sep,
    setting_row,
    title_row,
    toggle_button,
)

log = logging.getLogger(__name__)

WELCOME_FILE = f"{DATA_DIR}/welcome.json"

COG_META = {
    "category": "admin",
    "label": "Admin",
    "desc": "Automated image welcome cards and greetings for new members.",
}

try:
    from cogs.serverstats import _circle_avatar as _ss_circle_avatar, _load_font as _ss_load_font, _make_glass_backdrop as _ss_backdrop
    _HAS_SS = True
except Exception:
    _HAS_SS = False
    _ss_circle_avatar = None
    _ss_load_font = None
    _ss_backdrop = None


def _fallback_load_font(size: int, bold: bool = False):
    try:
        from PIL import ImageFont
        import os as _os
        paths = [
            "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for p in paths:
            if _os.path.isfile(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    continue
        return ImageFont.load_default()
    except Exception:
        from PIL import ImageFont
        return ImageFont.load_default()


def _fallback_circle_avatar(img_bytes: bytes, size: int):
    from PIL import Image, ImageDraw
    import io as _io
    im = Image.open(_io.BytesIO(img_bytes)).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out


def _fallback_backdrop(source_bytes, W, H, dark_tint=0.55, blur_radius=20):
    from PIL import Image, ImageDraw, ImageFilter
    import io as _io
    if source_bytes:
        try:
            src = Image.open(_io.BytesIO(source_bytes)).convert("RGB")
            from PIL import ImageOps as _Ops, ImageEnhance as _En
            src_bw = _Ops.grayscale(src).convert("RGB")
            src_bw = _En.Brightness(src_bw).enhance(0.70)
            src_bw = _En.Contrast(src_bw).enhance(1.15)
            bg = _Ops.fit(src_bw, (W, H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
            bg = bg.filter(ImageFilter.GaussianBlur(blur_radius))
        except Exception:
            bg = Image.new("RGB", (W, H), (8, 9, 12))
    else:
        bg = Image.new("RGB", (W, H), (8, 9, 12))
    overlay = Image.new("RGB", (W, H), (5, 6, 8))
    bg = Image.blend(bg, overlay, dark_tint)
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(H):
        alpha = int(65 * (y / H))
        gd.line([(0, y), (W, y)], fill=(0, 0, 0, alpha))
    bg = Image.alpha_composite(bg.convert("RGBA"), grad)
    return bg


def _render_welcome_card(
    avatar_bytes: bytes | None,
    banner_bytes: bytes | None,
    guild_name: str,
    member_name: str,
    member_count: int,
) -> io.BytesIO:
    from PIL import Image, ImageDraw
    if _HAS_SS and _ss_circle_avatar and _ss_load_font and _ss_backdrop:
        _circle_avatar = _ss_circle_avatar
        _load_font = _ss_load_font
        _make_glass_backdrop = _ss_backdrop
    else:
        _circle_avatar = _fallback_circle_avatar
        _load_font = _fallback_load_font
        _make_glass_backdrop = _fallback_backdrop

    W, H = 900, 500
    source_bytes = banner_bytes or avatar_bytes
    bg = _make_glass_backdrop(source_bytes, W, H, dark_tint=0.55, blur_radius=20)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 35
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    title_font = _load_font(44, bold=True)
    sub_font = _load_font(24, bold=False)

    def _draw(font, pos, text, fill, anchor="mm"):
        try:
            if hasattr(font, "draw"):
                font.draw(draw, pos, text, fill=fill, anchor=anchor)
            else:
                draw.text(pos, text, font=font, fill=fill, anchor=anchor)
        except Exception:
            draw.text(pos, text, fill=fill, anchor=anchor)

    av_size = 140
    if avatar_bytes:
        try:
            av = _circle_avatar(avatar_bytes, av_size)
            av_x = (W - av_size) // 2
            av_y = 65
            bg.paste(av, (av_x, av_y), av)
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 50), width=1)
        except Exception:
            pass

    _draw(title_font, (W // 2, 235), "welcome", fill=(255, 255, 255, 255), anchor="mm")
    raw_name = str(member_name or "")
    name = raw_name if len(raw_name) <= 40 else raw_name[:39] + "\u2026"
    _draw(sub_font, (W // 2, 290), name, fill=(225, 230, 240, 220), anchor="mm")
    guild_text = f"member #{member_count:,} of {guild_name}" if len(guild_name) <= 45 else f"member #{member_count:,}"
    _draw(
        sub_font,
        (W // 2, 335),
        guild_text,
        fill=(160, 165, 175, 180),
        anchor="mm",
    )

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG")
    buf.seek(0)
    return buf


# ── V2 Configuration Panel ─────────────────────────────────────────

class WelcomeMessageModal(ui.Modal, title="edit welcome message"):
    def __init__(self, parent_view: "WelcomeConfigView"):
        super().__init__()
        self.parent_view = parent_view
        default_val = parent_view.cfg.get("message") or ""
        self.msg_input = ui.TextInput(
            label="greeting text ({user}, {guild}, {count})",
            style=discord.TextStyle.paragraph,
            placeholder="hey {user}, welcome to {guild}! (#{count})",
            default=default_val,
            required=False,
            max_length=500,
        )
        self.add_item(self.msg_input)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        val = self.msg_input.value.strip()[:500] if self.msg_input.value else None
        self.parent_view.cfg["message"] = val or None
        await self.parent_view.save_cfg_async()
        self.parent_view.rebuild()
        await refresh(interaction, self.parent_view)


class WelcomeChannelPickerView(ui.View):
    def __init__(self, parent_view: "WelcomeConfigView"):
        super().__init__(timeout=60.0)
        self.parent_view = parent_view

        select = ui.ChannelSelect(
            channel_types=[discord.ChannelType.text],
            placeholder="select welcome channel",
        )

        async def channel_cb(sel_interaction: discord.Interaction):
            await sel_interaction.response.defer(ephemeral=True)
            chosen = select.values[0]
            self.parent_view.cfg["channel_id"] = str(chosen.id)
            self.parent_view.cfg["enabled"] = True
            await self.parent_view.save_cfg_async()
            await self.parent_view.refresh_panel()
            await sel_interaction.followup.send(f"-# welcome channel set to <#{chosen.id}>", ephemeral=True)

        select.callback = channel_cb
        self.add_item(select)

        clear_btn = ui.Button(label="clear channel", style=discord.ButtonStyle.secondary)

        async def clear_cb(btn_interaction: discord.Interaction):
            await btn_interaction.response.defer(ephemeral=True)
            self.parent_view.cfg["channel_id"] = None
            self.parent_view.cfg["enabled"] = False
            await self.parent_view.save_cfg_async()
            await self.parent_view.refresh_panel()
            await btn_interaction.followup.send("-# welcome channel cleared", ephemeral=True)

        clear_btn.callback = clear_cb
        self.add_item(clear_btn)


class WelcomeConfigView(OwnedLayoutView):
    def __init__(self, author_id: int, cog: "Welcome", guild: discord.Guild, cfg: dict[str, Any]):
        super().__init__(author_id=author_id, timeout=180.0)
        self.cog = cog
        self.guild = guild
        self.cfg = cfg
        self.rebuild()

    def save_cfg(self) -> None:
        state = load_json(WELCOME_FILE) or {}
        if not self.cfg.get("channel_id") and not self.cfg.get("message") and not self.cfg.get("enabled"):
            state.pop(str(self.guild.id), None)
        else:
            state[str(self.guild.id)] = self.cfg
        save_json(WELCOME_FILE, state)
        self.cog._invalidate_cache()

    async def save_cfg_async(self) -> None:
        lock = getattr(self.cog, "_lock", None)
        if lock is not None:
            async with lock:
                await asyncio.to_thread(self.save_cfg)
        else:
            await asyncio.to_thread(self.save_cfg)

    async def refresh_panel(self) -> None:
        self.rebuild()
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    def rebuild(self) -> None:
        self.clear_items()
        cid = self.cfg.get("channel_id")
        enabled = bool(self.cfg.get("enabled", bool(cid)) and cid)

        master_btn = toggle_button(enabled, self._on_master_toggle, text="on" if enabled else "off")
        top_row = title_row("**welcome cards**", accessory=master_btn)

        channel = self.guild.get_channel(int(cid)) if cid else None
        ch_label = f"<#{cid}>" if cid else "none"
        me = getattr(self.guild, "me", None)
        if channel and me:
            perms = channel.permissions_for(me)
            if not perms.send_messages or not perms.attach_files:
                ch_sub = "missing send messages or attach files"
            else:
                ch_sub = "sends image card on member join"
        else:
            ch_sub = "no channel configured" if not cid else "channel configured"

        ch_row = setting_row(f"**channel**: {ch_label}", ch_sub, accessory=edit_button(self._on_edit_channel))

        msg_text = self.cfg.get("message")
        msg_val = "custom" if msg_text else "none (card only)"
        msg_sub = (msg_text[:60] + "…") if (msg_text and len(msg_text) > 60) else (msg_text or "supports {user}, {guild}, {count}")
        msg_row = setting_row(f"**greeting**: {msg_val}", msg_sub, accessory=edit_button(self._on_edit_message))

        preview_btn = action_button("preview card", self._on_preview_card)
        action_row = ui.ActionRow(preview_btn)

        container = panel(
            self.guild.id,
            top_row,
            sep(),
            ch_row,
            msg_row,
            sep(),
            action_row,
        )
        self.add_item(container)

    async def _on_master_toggle(self, interaction: discord.Interaction) -> None:
        if not self.cfg.get("channel_id"):
            await interaction.response.send_message("-# select a welcome channel first", ephemeral=True)
            return
        await interaction.response.defer()
        cur = bool(self.cfg.get("enabled", True))
        self.cfg["enabled"] = not cur
        await self.save_cfg_async()
        self.rebuild()
        await refresh(interaction, self)

    async def _on_edit_channel(self, interaction: discord.Interaction) -> None:
        view = WelcomeChannelPickerView(self)
        await interaction.response.send_message("-# select a channel for welcome cards:", view=view, ephemeral=True)

    async def _on_edit_message(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(WelcomeMessageModal(self))

    async def _on_preview_card(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        avatar_bytes, banner_bytes = await self.cog._fetch_member_art(interaction.user)
        member_count = getattr(self.guild, "member_count", 0) or 1
        buf = await asyncio.to_thread(
            _render_welcome_card,
            avatar_bytes,
            banner_bytes,
            self.guild.name,
            interaction.user.display_name,
            member_count,
        )
        raw_text = self.cfg.get("message") or ""
        text = (
            raw_text.replace("{user}", interaction.user.mention)
            .replace("{mention}", interaction.user.mention)
            .replace("{guild}", self.guild.name)
            .replace("{count}", str(member_count))
            .replace("{name}", interaction.user.display_name)
        ) if raw_text else "-# preview card"
        await interaction.followup.send(
            content=text,
            file=discord.File(fp=buf, filename="welcome.png"),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None
        self._welcome_cache: dict | None = None
        self._cache_ts: float = 0
        self._cache_ttl = 30  # seconds
        self._lock = asyncio.Lock()
        self._test_cooldowns: dict[int, float] = {}  # guild_id -> last test ts

    async def cog_load(self):
        self._session = aiohttp.ClientSession()
        async with self._lock:
            self._welcome_cache = await asyncio.to_thread(load_json, WELCOME_FILE) or {}
            self._cache_ts = time.time()

    async def cog_unload(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    def _get_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def _get_cached_config(self, guild_id: int) -> dict | None:
        now = time.time()
        if self._welcome_cache is None or (now - self._cache_ts) > self._cache_ttl:
            self._welcome_cache = load_json(WELCOME_FILE) or {}
            self._cache_ts = now
        return self._welcome_cache.get(str(guild_id))

    async def _aget_cached_config(self, guild_id: int) -> dict | None:
        now = time.time()
        if self._welcome_cache is None or (now - self._cache_ts) > self._cache_ttl:
            async with self._lock:
                now2 = time.time()
                if self._welcome_cache is None or (now2 - self._cache_ts) > self._cache_ttl:
                    self._welcome_cache = await asyncio.to_thread(load_json, WELCOME_FILE) or {}
                    self._cache_ts = now2
        return (self._welcome_cache or {}).get(str(guild_id))

    def _invalidate_cache(self):
        self._welcome_cache = None
        self._cache_ts = 0

    async def _fetch_member_art(self, member, bg_url: str | None = None) -> tuple[bytes | None, bytes | None]:
        """Fetch a member's avatar and their guild's banner bytes (best-effort) using shared session."""
        avatar_bytes = banner_bytes = None
        urls = [getattr(getattr(member, "display_avatar", None), "url", None)]
        if bg_url:
            urls.append(bg_url)
        elif getattr(getattr(member, "guild", None), "banner", None) and getattr(member.guild.banner, "url", None):
            urls.append(member.guild.banner.url)
        session = self._get_session()

        async def _get(url):
            if not url:
                return None
            try:
                if not url.startswith(("http://", "https://")):
                    import os
                    if await asyncio.to_thread(os.path.isfile, url):
                        def _read_local():
                            with open(url, "rb") as f:
                                return f.read(8 * 1024 * 1024 + 1)
                        raw = await asyncio.to_thread(_read_local)
                        return raw if len(raw) <= 8 * 1024 * 1024 else None
                    return None
                return await safe_fetch_bytes(
                    url,
                    session=session,
                    max_bytes=8 * 1024 * 1024,
                    timeout=8,
                )
            except Exception:
                return None

        try:
            results = await asyncio.gather(*[_get(u) for u in urls])
            avatar_bytes = results[0] if len(results) > 0 else None
            banner_bytes = results[1] if len(results) > 1 else None
        except Exception:
            pass
        return avatar_bytes, banner_bytes

    @commands.group(name="welcome", invoke_without_command=True)
    @help_meta(
        usage="`.welcome setup <#channel> [message]`  ·  `.welcome config`  ·  `.welcome off`  ·  `.welcome test`  ·  `.welcome status`",
        desc="manages automated dark-themed welcome cards rendered when new members join",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".welcome config", ".welcome setup #welcome hey {user} welcome to our server!", ".welcome test"],
        params=[],
        note="requires administrator or manage server permission. `{user}` in the custom message is replaced with member mention.",
    )
    async def welcome(self, ctx: commands.Context):
        await ctx.send(
            "-# welcome commands: `.welcome config` · `.welcome setup #channel [message]` · `.welcome off` "
            "· `.welcome test` · `.welcome status`"
        )

    async def _admin(self, ctx) -> bool:
        if ctx.guild is None:
            return False
        if is_owner_or_creator(ctx):
            return True
        perms = getattr(ctx.author, "guild_permissions", None)
        return bool(perms and (perms.administrator or perms.manage_guild))

    @welcome.command(name="config")
    @help_meta(
        usage="`.welcome config`",
        desc="opens the interactive components v2 configuration panel for server welcome cards",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".welcome config"],
        params=[],
        note="requires administrator or manage server permission.",
    )
    async def welcome_config(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        raw = await self._aget_cached_config(ctx.guild.id)
        cfg = dict(raw) if isinstance(raw, dict) else {"channel_id": None, "message": None, "enabled": False}
        if "enabled" not in cfg:
            cfg["enabled"] = bool(cfg.get("channel_id"))
        view = WelcomeConfigView(ctx.author.id, self, ctx.guild, cfg)
        await send_panel(ctx, view)

    @welcome.command(name="setup")
    @help_meta(
        usage="`.welcome setup <#channel> [message]`",
        desc="configures the welcome announcement channel and optional greeting text template",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".welcome setup #welcome Welcome {user} to the server!"],
        params=[
            {"name": "channel", "type": "channel", "required": True, "desc": "Channel where welcome cards should be sent."},
            {"name": "message", "type": "str", "required": False, "desc": "Optional text greeting. `{user}` formats as member mention."},
        ],
        note="requires administrator or manage server permission.",
    )
    async def welcome_setup(self, ctx: commands.Context, channel: discord.TextChannel = None, *, message: str = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        if channel is None:
            return await ctx.send("-# usage: `.welcome setup #channel [message]`")
        if not isinstance(channel, discord.TextChannel):
            return await ctx.send("-# welcome channel must be a text channel")
        me = ctx.guild.me or ctx.guild.get_member(self.bot.user.id) if self.bot.user else None
        if me:
            perms = channel.permissions_for(me)
            if not perms.send_messages or not perms.attach_files:
                return await ctx.send("-# i need `Send Messages` and `Attach Files` in that channel")
        async with self._lock:
            state = await asyncio.to_thread(load_json, WELCOME_FILE) or {}
            state[str(ctx.guild.id)] = {
                "channel_id": str(channel.id),
                "message": (message.strip()[:500] if message else None),
                "enabled": True,
            }
            await asyncio.to_thread(save_json, WELCOME_FILE, state)
            self._welcome_cache = state
            self._cache_ts = time.time()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @welcome.command(name="off")
    @help_meta(
        usage="`.welcome off`",
        desc="disables welcome cards in the server",
        section="Server Management",
        perm_tier="admin",
        discord_perms=["manage_guild"],
        examples=[".welcome off"],
        params=[],
        note="requires administrator or manage server permission.",
    )
    async def welcome_off(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        if not await self._admin(ctx):
            return await ctx.send("-# admin only")
        async with self._lock:
            state = await asyncio.to_thread(load_json, WELCOME_FILE) or {}
            if state.pop(str(ctx.guild.id), None):
                await asyncio.to_thread(save_json, WELCOME_FILE, state)
                self._welcome_cache = state
                self._cache_ts = time.time()
        await ctx.message.add_reaction("<:pinklotus:1263556545686405170>")

    @welcome.command(name="status")
    @help_meta(
        usage="`.welcome status`",
        desc="shows whether welcome cards are enabled and which channel is configured",
        section="Server Management",
        perm_tier="public",
        examples=[".welcome status"],
        params=[],
        note="available to all members.",
    )
    async def welcome_status(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        conf = await self._aget_cached_config(ctx.guild.id)
        if not conf or not conf.get("enabled", True) or not conf.get("channel_id"):
            return await ctx.send("-# welcome cards are off. `.welcome setup #channel` to turn on.")
        ch = ctx.guild.get_channel(int(conf["channel_id"]))
        if ch is None:
            try:
                ch = await ctx.guild.fetch_channel(int(conf["channel_id"]))
            except Exception:
                ch = None
        await ctx.send(f"-# welcome cards on in {ch.mention if ch else conf['channel_id']}.")

    @welcome.command(name="test")
    @commands.cooldown(1, 10, commands.BucketType.user)
    @help_meta(
        usage="`.welcome test`",
        desc="renders a live preview of the server welcome card using your profile",
        section="Server Management",
        perm_tier="public",
        examples=[".welcome test"],
        params=[],
        note="does not modify server settings. rate-limited to 1 use per 10 seconds.",
    )
    async def welcome_test(self, ctx: commands.Context):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers.")
        now = time.time()
        if len(self._test_cooldowns) > 500:
            self._test_cooldowns = {k: v for k, v in self._test_cooldowns.items() if now - v < 60}
        last = self._test_cooldowns.get(ctx.guild.id, 0)
        if now - last < 5:
            return await ctx.send(f"-# guild welcome test on cooldown, try in {int(5 - (now-last))}s")
        self._test_cooldowns[ctx.guild.id] = now
        avatar_bytes, banner_bytes = await self._fetch_member_art(ctx.author)
        member_count = ctx.guild.member_count
        if not member_count:
            try:
                member_count = len(ctx.guild.members) or ctx.guild.approximate_member_count or 0
            except Exception:
                member_count = 0
        buf = await asyncio.to_thread(
            _render_welcome_card,
            avatar_bytes,
            banner_bytes,
            ctx.guild.name,
            ctx.author.display_name,
            member_count,
        )
        await ctx.send(file=discord.File(fp=buf, filename="welcome.png"))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        conf = await self._aget_cached_config(member.guild.id)
        if not conf:
            return
        if not conf.get("enabled", True) or not conf.get("channel_id"):
            return
        channel = member.guild.get_channel(int(conf["channel_id"]))
        if channel is None:
            try:
                channel = await member.guild.fetch_channel(int(conf["channel_id"]))
            except Exception:
                return
        if channel is None or not isinstance(channel, discord.TextChannel):
            return
        me = member.guild.me
        if me:
            perms = channel.permissions_for(me)
            if not perms.send_messages or not perms.attach_files:
                return

        avatar_bytes, banner_bytes = await self._fetch_member_art(member)
        member_count = member.guild.member_count
        if not member_count:
            try:
                member_count = len(member.guild.members) or member.guild.approximate_member_count or 0
            except Exception:
                member_count = 0
        buf = await asyncio.to_thread(
            _render_welcome_card,
            avatar_bytes,
            banner_bytes,
            member.guild.name,
            member.display_name,
            member_count,
        )
        raw_text = conf.get("message") or ""
        if raw_text:
            text = (
                raw_text.replace("{user}", member.mention)
                .replace("{mention}", member.mention)
                .replace("{guild}", member.guild.name)
                .replace("{count}", str(member_count))
                .replace("{name}", member.display_name)
            )
        else:
            text = ""
        try:
            if text:
                await channel.send(
                    text,
                    file=discord.File(fp=buf, filename="welcome.png"),
                    allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
                )
            else:
                await channel.send(file=discord.File(fp=buf, filename="welcome.png"))
        except discord.HTTPException:
            pass
        except Exception:
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(Welcome(bot))
