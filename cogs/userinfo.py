"""
cogs/userinfo.py  —  user info image card (.userinfo / .ui)
"""

import asyncio
import io
import logging
from datetime import datetime, timezone

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils import help_meta
from v2ui import OwnedLayoutView, action_button, panel, refresh, send_panel, sep, title_row

log = logging.getLogger(__name__)

# Shared http session for avatar fetches (reuse connection, timeout reuse)
_userinfo_http_session: aiohttp.ClientSession | None = None

async def _get_http_session() -> aiohttp.ClientSession:
    global _userinfo_http_session
    if _userinfo_http_session is None or _userinfo_http_session.closed:
        timeout = aiohttp.ClientTimeout(total=8, connect=5, sock_read=5)
        connector = aiohttp.TCPConnector(limit=20, limit_per_host=5, ttl_dns_cache=300)
        _userinfo_http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)
    return _userinfo_http_session

async def _close_http_session():
    global _userinfo_http_session
    if _userinfo_http_session is not None and not _userinfo_http_session.closed:
        await _userinfo_http_session.close()
        _userinfo_http_session = None

COG_META = {
    "category": "profile",
    "label": "Profile",
    "desc": "User profile cards, avatars, banners, and role details.",
}

_STATUS = {
    discord.Status.online: ("online", (87, 242, 135)),
    discord.Status.idle: ("idle", (250, 166, 26)),
    discord.Status.dnd: ("dnd", (237, 66, 69)),
    discord.Status.offline: ("offline", (116, 127, 141)),
}


def _load_fonts():
    from cogs.serverstats import _load_font
    return {
        "title": _load_font(34, bold=True),
        "sub": _load_font(20, bold=False),
        "label": _load_font(20, bold=True),
        "value": _load_font(20, bold=False),
        "small": _load_font(18, bold=False),
        "badge": _load_font(15, bold=True),
    }


def _circle(img_bytes: bytes, size: int):
    from cogs.serverstats import _circle_avatar
    return _circle_avatar(img_bytes, size)


def _render_user_card(
    avatar_bytes: bytes | None,
    member: discord.Member | None,
    user: discord.User,
    member_number: int | None,
    total_members: int | None,
    created_str: str,
    joined_str: str,
    nick: str | None,
    top_role_name: str,
    top_role_color: str,
    roles_list: list[str],
    boost_str: str,
    msg_count: int,
    vc_str: str,
    current_vc: str | None,
    key_perms: list[str],
    badges: list[str],
    activity_str: str | None,
    warn_count: int,
    server_name: str,
) -> io.BytesIO:
    from PIL import Image, ImageDraw
    from cogs.serverstats import _make_glass_backdrop

    W = 900
    f = _load_fonts()

    # Calculate roles wrapping
    roles_text = " · ".join(roles_list) if roles_list else "none"
    max_val_w = W - 75 - 250 - 30
    words = roles_text.split(" ")
    role_lines = []
    curr = []
    for w in words:
        test = " ".join(curr + [w])
        if f["value"].getlength(test) <= max_val_w:
            curr.append(w)
        else:
            if curr:
                role_lines.append(" ".join(curr))
                curr = [w]
            else:
                role_lines.append(w)
                curr = []
    if curr:
        role_lines.append(" ".join(curr))
    if not role_lines:
        role_lines = ["none"]

    # Calculate dynamic height
    header_h = 245
    membership_rows = 6 * 40 + 28
    stats_rows = 4 * 40 + 28
    roles_h = len(role_lines) * 34
    act_h = 46 if activity_str else 0
    footer_spacing = 18 + 22 + 65

    H = header_h + membership_rows + stats_rows + roles_h + act_h + footer_spacing
    H = max(750, H)

    bg = _make_glass_backdrop(avatar_bytes, W, H, dark_tint=0.55, blur_radius=20)

    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    pad = 35
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, fill=(0, 0, 0, 95))
    cd.rounded_rectangle([pad, pad, W - pad, H - pad], radius=28, outline=(255, 255, 255, 55), width=1)
    cd.line([(pad + 25, pad + 1), (W - pad - 25, pad + 1)], fill=(255, 255, 255, 95), width=1)
    bg = Image.alpha_composite(bg, card)
    draw = ImageDraw.Draw(bg)

    # ── Header ──
    av_size = 135
    av_x, av_y = 75, 65
    if avatar_bytes:
        try:
            av = _circle(avatar_bytes, av_size)
            bg.paste(av, (av_x, av_y), av)
            draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=(255, 255, 255, 55), width=1)
        except Exception:
            pass

    x0 = av_x + av_size + 28
    f["title"].draw(draw, (x0, 68), user.display_name, fill=(255, 255, 255, 255))

    status, sc = _STATUS.get(getattr(member, "status", None), _STATUS[discord.Status.offline])
    draw.ellipse([x0, 115, x0 + 13, 128], fill=sc)
    f["sub"].draw(draw, (x0 + 22, 110), status, fill=(200, 205, 215, 200))
    f["sub"].draw(draw, (x0, 144), f"@{user.name} · {user.id}", fill=(160, 165, 175, 180))

    # Badges dark pill tags with silver outline for high contrast
    if badges:
        bx = x0
        by = 176
        for b in badges[:4]:
            bw = f["badge"].getlength(b) + 18
            draw.rounded_rectangle([bx, by, bx + bw, by + 25], radius=6, fill=(0, 0, 0, 130), outline=(255, 255, 255, 65), width=1)
            f["badge"].draw(draw, (bx + 9, by + 4), b, fill=(240, 245, 255, 240))
            bx += bw + 8

    cur_y = 225
    draw.line([(75, cur_y), (W - 75, cur_y)], fill=(255, 255, 255, 35), width=1)
    cur_y += 20

    def _draw_field(label: str, val: str):
        nonlocal cur_y
        f["label"].draw(draw, (75, cur_y), label, fill=(160, 165, 175, 180))
        val_disp = val
        if f["value"].getlength(val_disp) > max_val_w:
            while val_disp and f["value"].getlength(val_disp + "…") > max_val_w:
                val_disp = val_disp[:-1]
            val_disp = (val_disp + "…") if val_disp else "…"
        f["value"].draw(draw, (250, cur_y), val_disp, fill=(240, 244, 252, 235))
        cur_y += 40

    # ── Section 1: Membership & Dates ──
    _draw_field("created", created_str)
    _draw_field("joined", joined_str)
    _draw_field("member #", f"#{member_number:,} of {total_members:,}" if member_number and total_members else "-")
    _draw_field("nickname", nick or "-")
    _draw_field("highest role", top_role_name)
    _draw_field("boosting", boost_str)

    cur_y += 8
    draw.line([(75, cur_y), (W - 75, cur_y)], fill=(255, 255, 255, 35), width=1)
    cur_y += 20

    # ── Section 2: Stats & Engagement ──
    _draw_field("messages", f"{msg_count:,} msgs" if msg_count else "0 msgs")
    vc_display = f"🔊 #{current_vc} ({vc_str})" if current_vc else (f"{vc_str} in voice" if vc_str != "0m" else "0m")
    _draw_field("voice time", vc_display)
    perms_str = ", ".join(key_perms) if key_perms else "Regular Member"
    _draw_field("permissions", perms_str)
    _draw_field("warnings", f"{warn_count} warning{'s' if warn_count != 1 else ''}")

    cur_y += 8
    draw.line([(75, cur_y), (W - 75, cur_y)], fill=(255, 255, 255, 35), width=1)
    cur_y += 20

    # ── Section 3: Roles & Current Activity ──
    f["label"].draw(draw, (75, cur_y), f"roles ({len(roles_list)})", fill=(160, 165, 175, 180))
    for r_line in role_lines:
        f["value"].draw(draw, (250, cur_y), r_line, fill=(235, 240, 248, 230))
        cur_y += 34

    if activity_str:
        cur_y += 8
        f["label"].draw(draw, (75, cur_y), "activity", fill=(160, 165, 175, 180))
        f["value"].draw(draw, (250, cur_y), activity_str, fill=(200, 205, 220, 220))
        cur_y += 38

    cur_y += 20
    footer_divider_y = cur_y
    draw.line([(75, footer_divider_y), (W - 75, footer_divider_y)], fill=(255, 255, 255, 35), width=1)
    footer_text_y = footer_divider_y + 22
    f["sub"].draw(draw, (75, footer_text_y), f"// {server_name}", fill=(160, 165, 175, 180))
    acc_str = f"account: {user.name}"
    aw = f["sub"].getlength(acc_str)
    f["sub"].draw(draw, (W - 75 - aw, footer_text_y), acc_str, fill=(160, 165, 175, 180))

    buf = io.BytesIO()
    bg.convert("RGB").save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return buf


class UserInfo(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await _get_http_session()

    async def cog_unload(self):
        await _close_http_session()

    @commands.command(name="userinfo", aliases=["ui", "profile"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.userinfo [@user]`  ·  `.ui`  ·  `.profile`",
        desc="shows user profile card with stats, join dates, roles, and status",
        section="General",
        examples=[".userinfo", ".ui", ".profile @someone"],
        params=[
            {
                "name": "user",
                "type": "discord.User",
                "required": False,
                "desc": "The user to show. Defaults to you.",
            },
        ],
        note="aliases: `.ui`, `.profile`",
    )
    async def userinfo(self, ctx: commands.Context, user: discord.User = None):
        target = user or ctx.author
        member = ctx.guild.get_member(target.id) if ctx.guild else None

        avatar_bytes = None
        try:
            s = await _get_http_session()
            async with s.get(target.display_avatar.url) as r:
                if r.status == 200:
                    # Optional Content-Length check to avoid OOM
                    cl = r.headers.get("Content-Length")
                    if cl and cl.isdigit() and int(cl) > 10 * 1024 * 1024:
                        log.warning(f"avatar too large: {cl} bytes")
                    else:
                        data = await r.read()
                        if len(data) <= 10 * 1024 * 1024:
                            avatar_bytes = data
        except Exception:
            pass

        def _rel_time(dt: datetime | None) -> str:
            if not dt:
                return "-"
            now = datetime.now(timezone.utc)
            delta = now - dt
            days = delta.days
            if days < 1:
                return f"{dt.strftime('%b %d, %Y')} (today)"
            elif days < 30:
                return f"{dt.strftime('%b %d, %Y')} ({days}d ago)"
            elif days < 365:
                mos = max(1, days // 30)
                return f"{dt.strftime('%b %d, %Y')} ({mos} mo{'s' if mos > 1 else ''} ago)"
            else:
                yrs = days // 365
                rem_mos = (days % 365) // 30
                if rem_mos > 0:
                    return f"{dt.strftime('%b %d, %Y')} ({yrs}y {rem_mos}m ago)"
                return f"{dt.strftime('%b %d, %Y')} ({yrs} yr{'s' if yrs > 1 else ''} ago)"

        created_str = _rel_time(target.created_at)
        joined_str = _rel_time(member.joined_at) if member and member.joined_at else "-"

        member_number = None
        total_members = ctx.guild.member_count if ctx.guild else None
        nick = member.nick if member else None
        top_role_name = "none"
        top_role_color = "#FFFFFF"
        roles_list = []
        boost_str = "no"

        if member:
            roles = [r for r in member.roles if r != member.guild.default_role]
            if roles:
                roles_sorted = sorted(roles, key=lambda r: r.position, reverse=True)
                top_role = roles_sorted[0]
                top_role_name = top_role.name
                top_role_color = f"#{top_role.color.value:06x}" if top_role.color.value else "#FFFFFF"
                roles_list = [r.name for r in roles_sorted]
            if member.premium_since:
                boost_str = f"Active ({member.premium_since.strftime('%b %d, %Y')})"
            # Offload O(N log N) member sorting to thread to avoid blocking event loop
            try:
                def _calc_member_number():
                    ordered = sorted(member.guild.members, key=lambda m: m.joined_at or datetime.min.replace(tzinfo=timezone.utc))
                    return ordered.index(member) + 1
                member_number = await asyncio.to_thread(_calc_member_number)
            except Exception:
                member_number = None

        # Stats from serverstats.db — offload sync sqlite to thread
        msg_count = 0
        vc_seconds = 0
        if ctx.guild:
            try:
                import sqlite3
                from utils import DATA_DIR
                db_path = f"{DATA_DIR}/serverstats.db"

                def _fetch_stats_sync(gid: int, uid: int):
                    mc = 0
                    vc = 0
                    try:
                        with sqlite3.connect(db_path, timeout=3) as conn:
                            row = conn.execute(
                                "SELECT count FROM message_counts WHERE guild_id = ? AND user_id = ?",
                                (gid, uid),
                            ).fetchone()
                            if row:
                                mc = row[0]
                            row_vc = conn.execute(
                                "SELECT total_seconds FROM vc_time WHERE guild_id = ? AND user_id = ?",
                                (gid, uid),
                            ).fetchone()
                            if row_vc:
                                vc = row_vc[0]
                    except Exception:
                        pass
                    return mc, vc

                msg_count, vc_seconds = await asyncio.to_thread(_fetch_stats_sync, ctx.guild.id, target.id)
            except Exception:
                pass

        # VC time formatting
        if vc_seconds >= 3600:
            h = vc_seconds // 3600
            m = (vc_seconds % 3600) // 60
            vc_str = f"{h}h {m}m"
        else:
            m = vc_seconds // 60
            vc_str = f"{m}m"

        current_vc = member.voice.channel.name if member and member.voice and member.voice.channel else None

        # Warnings count — offload file/db read to thread
        warn_count = 0
        if ctx.guild:
            try:
                from cogs.warns import _load_warns
                warns_data = await asyncio.to_thread(_load_warns)
                g_warns = warns_data.get(str(ctx.guild.id), {})
                u_warns = g_warns.get(str(target.id), [])
                warn_count = len(u_warns)
            except Exception:
                pass

        # Key Permissions
        key_perms = []
        if member:
            perms = member.guild_permissions
            if perms.administrator:
                key_perms.append("Administrator")
            else:
                if perms.manage_guild: key_perms.append("Manage Server")
                if perms.manage_roles: key_perms.append("Manage Roles")
                if perms.manage_channels: key_perms.append("Manage Channels")
                if perms.manage_messages: key_perms.append("Manage Messages")
                if perms.ban_members: key_perms.append("Ban Members")
                if perms.kick_members: key_perms.append("Kick Members")
                if perms.moderate_members: key_perms.append("Moderate Members")

        # Badges / Flags — handle both old and new flag names for discord.py 2.3 compat
        badges = []
        flags = target.public_flags
        def _has_flag(name: str) -> bool:
            return bool(getattr(flags, name, False))
        # staff may be discord_employee in newer versions
        if _has_flag("staff") or _has_flag("discord_employee"): badges.append("Discord Staff")
        if _has_flag("partner"): badges.append("Partner")
        if _has_flag("hypesquad_bravery"): badges.append("HypeSquad Bravery")
        elif _has_flag("hypesquad_brilliance"): badges.append("HypeSquad Brilliance")
        elif _has_flag("hypesquad_balance"): badges.append("HypeSquad Balance")
        elif _has_flag("hypesquad"): badges.append("HypeSquad")
        if _has_flag("early_supporter"): badges.append("Early Supporter")
        if _has_flag("active_developer"): badges.append("Active Developer")
        if _has_flag("verified_bot"): badges.append("Verified Bot")
        elif target.bot: badges.append("Bot")
        if member and member.premium_since: badges.append("Server Booster")

        # Activity String — skip empty CustomActivity to reveal underlying Game
        activity_str = None
        if member and member.activities:
            for act in member.activities:
                if isinstance(act, discord.Spotify):
                    activity_str = f"Spotify: {act.title} - {act.artist}"
                    break
                elif isinstance(act, discord.CustomActivity):
                    if act.name and act.name.strip():
                        activity_str = f"Status: {act.name}"
                        break
                    else:
                        continue
                elif isinstance(act, discord.Game):
                    activity_str = f"Playing: {act.name}"
                    break
                elif getattr(act, "name", None):
                    activity_str = f"Playing: {act.name}"
                    break

        server_name = ctx.guild.name if ctx.guild else "Direct Messages"

        buf = await asyncio.to_thread(
            _render_user_card,
            avatar_bytes,
            member,
            target,
            member_number,
            total_members,
            created_str,
            joined_str,
            nick,
            top_role_name,
            top_role_color,
            roles_list,
            boost_str,
            msg_count,
            vc_str,
            current_vc,
            key_perms,
            badges,
            activity_str,
            warn_count,
            server_name,
        )
        await ctx.send(
            file=discord.File(fp=buf, filename="userinfo.png"),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="avatar", aliases=["av", "pfp"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.avatar [@user]`",
        desc="shows full-resolution avatar with server/global toggles and download links",
        section="General",
        examples=[".avatar", ".av @someone"],
        params=[
            {
                "name": "user",
                "type": "discord.User",
                "required": False,
                "desc": "User to fetch avatar for. Defaults to you.",
            },
        ],
        note="aliases: `.av`, `.pfp`",
    )
    async def avatar_cmd(self, ctx: commands.Context, user: discord.User = None):
        target = user or ctx.author
        member = ctx.guild.get_member(target.id) if ctx.guild else None
        base_user = member or target
        banner_asset = getattr(base_user, "banner", None)
        # Try to fetch banner via API if not already present (User.banner may be None until fetch_user)
        try:
            fetched = await self.bot.fetch_user(target.id)
            if fetched and getattr(fetched, "banner", None):
                banner_asset = fetched.banner
                if not isinstance(base_user, discord.Member):
                    base_user = fetched
        except Exception:
            pass
        view = AvatarView(
            ctx.author.id,
            base_user,
            ctx.guild.id if ctx.guild else 0,
            banner=banner_asset,
        )
        await send_panel(ctx, view)

    @commands.command(name="banner", aliases=["userbanner", "bn"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.banner [@user]`  ·  `.bn`",
        desc="shows user profile banner with high-resolution download links",
        section="General",
        examples=[".banner", ".bn", ".banner @someone"],
        params=[
            {
                "name": "user",
                "type": "discord.User",
                "required": False,
                "desc": "User to fetch banner for. Defaults to you.",
            },
        ],
        note="aliases: `.userbanner`, `.bn`",
    )
    async def banner_cmd(self, ctx: commands.Context, user: discord.User = None):
        target = user or ctx.author
        try:
            full_user = await self.bot.fetch_user(target.id)
        except Exception:
            full_user = target

        from utils import get_embed_color
        color = get_embed_color(ctx.guild.id if ctx.guild else None)

        if full_user.banner:
            banner_url = full_user.banner.url
            png_url = full_user.banner.replace(format="png", size=4096).url
            webp_url = full_user.banner.replace(format="webp", size=4096).url
            links = f"[png]({png_url}) · [webp]({webp_url})"
            if full_user.banner.is_animated():
                gif_url = full_user.banner.replace(format="gif", size=4096).url
                links += f" · [gif]({gif_url})"

            embed = discord.Embed(
                description=f"-# {full_user.name}'s banner · {links}",
                color=color,
            )
            embed.set_image(url=banner_url)
            await ctx.send(embed=embed)
        elif getattr(full_user, "accent_color", None):
            hex_c = f"#{full_user.accent_color.value:06x}"
            embed = discord.Embed(
                description=f"-# {full_user.name} has no banner (accent: `{hex_c}`)",
                color=full_user.accent_color.value or color,
            )
            await ctx.send(embed=embed)
        else:
            await ctx.send(f"-# {full_user.name} has no banner")

    @commands.command(name="roleinfo", aliases=["role", "roles"])
    @commands.cooldown(1, 5, commands.BucketType.user)
    @help_meta(
        usage="`.roleinfo <@role>`",
        desc="shows detailed metadata, members, and key permissions for a role",
        section="General",
        examples=[".roleinfo @Member", ".role @VIP"],
        params=[
            {
                "name": "role",
                "type": "discord.Role",
                "required": True,
                "desc": "The role to inspect.",
            },
        ],
        note="aliases: `.role`, `.roles`",
    )
    async def roleinfo_cmd(self, ctx: commands.Context, *, role: discord.Role = None):
        if ctx.guild is None:
            return await ctx.send("-# this command only works in servers")
        if role is None:
            return await ctx.send("-# usage: `.roleinfo <@role>`")

        from utils import get_embed_color
        color = role.color.value if role.color.value != 0 else get_embed_color(ctx.guild.id if ctx.guild else None)
        total_members = len(ctx.guild.members) or 1
        member_count = len(role.members)
        pct = (member_count / total_members) * 100

        key_perms = []
        p = role.permissions
        if p.administrator:
            key_perms.append("administrator")
        if p.manage_guild:
            key_perms.append("manage server")
        if p.manage_roles:
            key_perms.append("manage roles")
        if p.manage_channels:
            key_perms.append("manage channels")
        if p.ban_members:
            key_perms.append("ban members")
        if p.kick_members:
            key_perms.append("kick members")
        if p.manage_messages:
            key_perms.append("manage messages")
        if p.mention_everyone:
            key_perms.append("mention everyone")
        if p.manage_webhooks:
            key_perms.append("manage webhooks")
        if p.manage_expressions:
            key_perms.append("manage emojis")
        if p.mute_members:
            key_perms.append("mute members")
        if p.deafen_members:
            key_perms.append("deafen members")
        if p.move_members:
            key_perms.append("move members")

        perms_str = ", ".join(key_perms) if key_perms else "standard member perms"

        created_ts = int(role.created_at.timestamp())
        hex_color = f"#{role.color.value:06x}" if role.color.value != 0 else "default"

        embed = discord.Embed(
            title=role.name.lower(),
            description=(
                f"-# id: `{role.id}` · mention: {role.mention}\n\n"
                f"**members:** {member_count} ({pct:.1f}%)\n"
                f"**color:** `{hex_color}` · **position:** {role.position}\n"
                f"**hoisted:** {'yes' if role.hoist else 'no'} · **mentionable:** {'yes' if role.mentionable else 'no'}\n"
                f"**key perms:** {perms_str}\n"
                f"**created:** <t:{created_ts}:R>"
            ),
            color=color,
        )
        if role.icon:
            embed.set_thumbnail(url=role.icon.url)
        embed.set_footer(text=f"server: {ctx.guild.name.lower()}")
        await ctx.send(embed=embed)


class AvatarView(OwnedLayoutView):
    def __init__(
        self,
        author_id: int,
        user: discord.User | discord.Member,
        guild_id: int,
        *,
        banner: discord.Asset | None = None,
    ):
        has_server_av = isinstance(user, discord.Member) and user.guild_avatar is not None
        self.user = user
        self.guild_id = guild_id
        self.banner = banner or getattr(user, "banner", None)
        self.mode = "server" if has_server_av else "global"
        super().__init__(author_id=author_id, timeout=90.0)
        self.rebuild()

    def _current_asset_and_label(self) -> tuple[discord.Asset, str]:
        if self.mode == "server" and isinstance(self.user, discord.Member) and self.user.guild_avatar:
            return self.user.guild_avatar, "server avatar"
        if self.mode == "banner" and self.banner:
            return self.banner, "banner"
        return (self.user.avatar or self.user.default_avatar), "user avatar"

    def _format_links(self, asset: discord.Asset) -> str:
        png_url = asset.replace(format="png", size=4096).url
        webp_url = asset.replace(format="webp", size=4096).url
        links = f"[png]({png_url}) · [webp]({webp_url})"
        if asset.is_animated():
            gif_url = asset.replace(format="gif", size=4096).url
            links += f" · [gif]({gif_url})"
        return links

    def build_embed(self) -> discord.Embed:
        from utils import get_embed_color
        color = get_embed_color(self.guild_id if self.guild_id else None)
        asset, label = self._current_asset_and_label()
        links = self._format_links(asset)
        embed = discord.Embed(
            description=f"-# {self.user.name}'s {label} · {links}",
            color=color,
        )
        embed.set_image(url=asset.url)
        return embed

    def rebuild(self) -> None:
        self.clear_items()
        has_server_av = isinstance(self.user, discord.Member) and self.user.guild_avatar is not None
        has_banner = self.banner is not None
        asset, label = self._current_asset_and_label()
        links = self._format_links(asset)

        children: list[discord.ui.Item] = [
            discord.ui.TextDisplay(f"-# {self.user.name.lower()}'s {label} · {links}"),
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=asset.url)),
        ]

        buttons: list[discord.ui.Button] = []
        btn_usr = action_button(
            "user avatar",
            self._switch_global,
            disabled=(self.mode == "global"),
            custom_id="av_global",
        )
        buttons.append(btn_usr)

        if has_server_av:
            btn_srv = action_button(
                "server avatar",
                self._switch_server,
                disabled=(self.mode == "server"),
                custom_id="av_server",
            )
            buttons.append(btn_srv)

        if has_banner:
            btn_bnr = action_button(
                "banner",
                self._switch_banner,
                disabled=(self.mode == "banner"),
                custom_id="av_banner",
            )
            buttons.append(btn_bnr)

        if len(buttons) > 1:
            children.append(sep())
            children.append(discord.ui.ActionRow(*buttons))

        self.add_item(panel(self.guild_id if self.guild_id else None, *children))

    async def _switch_server(self, interaction: discord.Interaction):
        self.mode = "server"
        self.rebuild()
        await refresh(interaction, self)

    async def _switch_global(self, interaction: discord.Interaction):
        self.mode = "global"
        self.rebuild()
        await refresh(interaction, self)

    async def _switch_banner(self, interaction: discord.Interaction):
        self.mode = "banner"
        self.rebuild()
        await refresh(interaction, self)


async def setup(bot: commands.Bot):
    await bot.add_cog(UserInfo(bot))
