import asyncio
from html.parser import HTMLParser
import io
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from utils import (
    CONFESSIONS_FILE,
    CONFIG_FILE,
    PRIMARY_GUILD_ID,
    get_config,
    get_embed_color,
    get_next_confession_id,
    help_meta,
    is_creator,
    is_safe_url,
    load_json,
    log_audit,
    save_json,
)
from v2ui import action_button, panel, refresh, send_panel, sep, title_row, truncate_text

# ── cogs/confessions.py ─────────────────────────────────────────
URL_RE = re.compile(
    r'(https?://|www\.)[^\s]+|'
    r'[^\s]*\.(com|net|org|gg|io|co|me|xyz|dev|app|ru|cn)\b|'
    r'discord\.(gg|com/invite)|bit\.ly|tinyurl\.com|t\.co',
    re.IGNORECASE
)

_confess_lock = _confessions_lock = asyncio.Lock()

MEDIA_USER_AGENTS = (
    "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
)


class _MetaTagParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'meta':
            d = dict(attrs)
            key = (d.get('property') or d.get('name') or '').lower().strip()
            content = d.get('content', '').strip()
            type_attr = d.get('type', '').lower().strip()
            if key and content:
                self.tags.append((key, content, type_attr))


def extract_media_from_html(html: str) -> tuple[str | None, str | None]:
    parser = _MetaTagParser()
    try:
        parser.feed(html)
    except Exception:
        pass

    gifs = []
    videos = []
    images = []

    for key, content, type_attr in parser.tags:
        cl = content.lower()
        if key in ('og:image', 'og:image:url', 'og:image:secure_url', 'twitter:image', 'twitter:image:src'):
            if cl.endswith('.gif') or '.gif?' in cl or type_attr == 'image/gif':
                gifs.append(content)
            else:
                images.append(content)
        elif key in ('og:video', 'og:video:url', 'og:video:secure_url', 'twitter:player:stream'):
            videos.append(content)

    if gifs:
        return gifs[0], 'image'
    if videos:
        return videos[0], 'video'
    if images:
        return images[0], 'image'
    return None, None


COG_META = {
    "category": "staff",
    "label": "Staff",
    "desc": "Staff moderation and vanity tools.",
    "staff": True,
}




class ConfessionModal(discord.ui.Modal, title="Submit Anonymous Confession"):
    confession_text = discord.ui.TextInput(
        label="Your Confession",
        style=discord.TextStyle.paragraph,
        placeholder="Share your thoughts anonymously...",
        required=True,
        max_length=1000
    )

    def __init__(self, bot_instance):
        super().__init__()
        self.bot = bot_instance

    async def on_submit(self, interaction: discord.Interaction):
        try:
            text = self.confession_text.value.lower()

            if URL_RE.search(text):
                await interaction.response.send_message(
                    "-# links and urls are not allowed in confessions",
                    ephemeral=True,
                )
                return

            if not interaction.guild or not interaction.guild_id:
                await interaction.response.send_message("-# servers only.", ephemeral=True)
                return

            user_id = interaction.user.id
            now = datetime.now(timezone.utc)
            cog = self.bot.get_cog("Confessions")
            cooldowns = cog.user_cooldowns if cog else {}
            cd_key = (interaction.guild_id, user_id)

            if cd_key in cooldowns:
                time_left = (cooldowns[cd_key] - now).total_seconds()
                if time_left > 0:
                    await interaction.response.send_message(
                        f"-# wait {int(time_left)}s",
                        ephemeral=True,
                    )
                    return

            await interaction.response.defer(ephemeral=True)

            config = await asyncio.to_thread(load_json, CONFIG_FILE)
            guild_config = config.get(str(interaction.guild_id), {}) if isinstance(config, dict) else {}
            confession_channel_id = guild_config.get('confession_channel')

            if not confession_channel_id:
                await interaction.followup.send(
                    "-# confession channel not set — use `.confess set #channel`",
                    ephemeral=True,
                )
                return

            channel = interaction.guild.get_channel(int(confession_channel_id))
            if not channel:
                await interaction.followup.send(
                    "-# confession channel not found.",
                    ephemeral=True,
                )
                return

            # allocate ID and reserve entry under lock to avoid race conditions
            confession_key = None
            async with _confessions_lock:
                confession_id = await asyncio.to_thread(get_next_confession_id, interaction.guild_id)
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                if not isinstance(confessions, dict):
                    confessions = {}
                confession_key = f"{interaction.guild_id}_{confession_id}"
                confessions[confession_key] = {
                    'id': confession_id,
                    'guild_id': str(interaction.guild_id),
                    'user_id': str(user_id),
                    'text': self.confession_text.value,
                    'timestamp': now.isoformat(),
                    'message_id': None,
                    'channel_id': str(channel.id),
                    'replies': []
                }
                await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

            view = ConfessionButtons(
                self.bot,
                confession_id,
                text=self.confession_text.value,
                guild_id=interaction.guild_id,
            )
            try:
                message = await channel.send(view=view)
            except Exception:
                async with _confessions_lock:
                    confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                    if isinstance(confessions, dict):
                        confessions.pop(confession_key, None)
                        await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)
                await interaction.followup.send(
                    "-# failed to send confession",
                    ephemeral=True,
                )
                return

            async with _confessions_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                if isinstance(confessions, dict) and confession_key in confessions:
                    confessions[confession_key]['message_id'] = str(message.id)
                    await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

            cooldowns[cd_key] = now + timedelta(seconds=15)

            await interaction.followup.send(
                "-# confession posted anonymously",
                ephemeral=True,
            )

        except Exception as e:
            print(f"Error in ConfessionModal: {e}")
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "-# failed to post confession.",
                        ephemeral=True,
                    )
                else:
                    await interaction.followup.send(
                        "-# failed to post confession.",
                        ephemeral=True,
                    )
            except Exception:
                pass

class ReplyModal(discord.ui.Modal, title="Reply Anonymously"):
    reply_text = discord.ui.TextInput(
        label="Your Reply",
        style=discord.TextStyle.paragraph,
        placeholder="Reply anonymously...",
        required=True,
        max_length=1000
    )

    def __init__(self, bot_instance, confession_id, guild_id):
        super().__init__()
        self.bot = bot_instance
        self.confession_id = confession_id
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction):
        try:
            if not interaction.guild or not interaction.guild_id:
                await interaction.response.send_message("-# servers only.", ephemeral=True)
                return

            text = self.reply_text.value.lower()
            if URL_RE.search(text):
                await interaction.response.send_message(
                    "-# links and urls are not allowed in replies",
                    ephemeral=True,
                )
                return

            user_id = interaction.user.id
            now = datetime.now(timezone.utc)
            cog = self.bot.get_cog("Confessions")
            cooldowns = cog.user_cooldowns if cog else {}
            cd_key = (self.guild_id, user_id)

            if cd_key in cooldowns:
                time_left = (cooldowns[cd_key] - now).total_seconds()
                if time_left > 0:
                    await interaction.response.send_message(
                        f"-# wait {int(time_left)}s",
                        ephemeral=True,
                    )
                    return

            await interaction.response.defer(ephemeral=True)

            confession_key = f"{self.guild_id}_{self.confession_id}"
            async with _confessions_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                confession = confessions.get(confession_key) if isinstance(confessions, dict) else None

            if not confession:
                await interaction.followup.send("-# confession not found", ephemeral=True)
                return

            channel = interaction.guild.get_channel(int(confession['channel_id']))
            if not channel:
                await interaction.followup.send("-# channel not found", ephemeral=True)
                return

            try:
                original_message = await channel.fetch_message(int(confession['message_id']))
            except (discord.NotFound, discord.HTTPException, Exception):
                await interaction.followup.send("-# original confession message not found.", ephemeral=True)
                return

            thread = None
            thread_id = confession.get('thread_id')

            if thread_id:
                try:
                    thread = interaction.guild.get_thread(int(thread_id))
                    if not thread:
                        thread = await interaction.guild.fetch_channel(int(thread_id))
                except (discord.NotFound, discord.HTTPException, Exception):
                    thread = None

            if not thread:
                thread = getattr(original_message, "thread", None)

            if not thread:
                # check under lock again to avoid duplicate thread creation race
                async with _confessions_lock:
                    confessions_check = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                    confession_check = confessions_check.get(confession_key) if isinstance(confessions_check, dict) else None
                    existing_tid = confession_check.get('thread_id') if confession_check else None
                    if existing_tid:
                        try:
                            thread = interaction.guild.get_thread(int(existing_tid))
                            if not thread:
                                thread = await interaction.guild.fetch_channel(int(existing_tid))
                        except (discord.NotFound, discord.HTTPException, Exception):
                            thread = None
                if not thread:
                    try:
                        thread = await original_message.create_thread(
                            name=f"Confession #{self.confession_id:03d} Replies",
                            auto_archive_duration=1440,
                        )
                    except discord.HTTPException:
                        try:
                            refetched = await channel.fetch_message(int(confession['message_id']))
                            thread = getattr(refetched, "thread", None)
                            if not thread:
                                thread = interaction.guild.get_thread(original_message.id)
                            if not thread:
                                thread = await interaction.guild.fetch_channel(original_message.id)
                        except Exception:
                            thread = None
                        if not thread:
                            await interaction.followup.send("-# failed to post reply.", ephemeral=True)
                            return
                    except Exception:
                        await interaction.followup.send("-# failed to post reply.", ephemeral=True)
                        return

            # reserve reply_id under _confess_lock before sending to thread
            now_iso = datetime.now(timezone.utc).isoformat()
            async with _confess_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                confession = confessions.get(confession_key) if isinstance(confessions, dict) else None
                if confession is None:
                    await interaction.followup.send("-# confession not found", ephemeral=True)
                    return
                if confession.get('thread_id') != str(thread.id):
                    confession['thread_id'] = str(thread.id)

                replies = confession.setdefault('replies', [])
                existing_max = max(
                    (int(r.get('reply_id', 0)) for r in replies if isinstance(r, dict)),
                    default=0,
                )
                reply_id = max(len(replies), existing_max) + 1
                reply_data = {
                    'reply_id': reply_id,
                    'user_id': str(user_id),
                    'text': self.reply_text.value,
                    'timestamp': now_iso,
                    'message_id': None,
                }
                replies.append(reply_data)
                confessions[confession_key] = confession
                await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

            reply_embed = discord.Embed(
                description=f"{self.reply_text.value}",
                color=get_embed_color(interaction.guild_id),
                timestamp=datetime.now(timezone.utc),
            )
            reply_embed.set_footer(text=f"anonymous reply #{reply_id:03d}")

            try:
                reply_message = await thread.send(embed=reply_embed)
            except Exception:
                async with _confess_lock:
                    confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                    confession = confessions.get(confession_key) if isinstance(confessions, dict) else None
                    if confession and isinstance(confession.get('replies'), list):
                        confession['replies'] = [
                            r for r in confession['replies']
                            if not (
                                isinstance(r, dict)
                                and r.get('reply_id') == reply_id
                                and r.get('message_id') is None
                            )
                        ]
                        await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)
                await interaction.followup.send("-# failed to post reply.", ephemeral=True)
                return

            async with _confess_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                confession = confessions.get(confession_key) if isinstance(confessions, dict) else None
                if confession and isinstance(confession.get('replies'), list):
                    for r in confession['replies']:
                        if isinstance(r, dict) and r.get('reply_id') == reply_id and r.get('message_id') is None:
                            r['message_id'] = str(reply_message.id)
                            break
                    await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

            # set cooldown only after success
            cooldowns[cd_key] = now + timedelta(seconds=15)

            await interaction.followup.send("-# done.", ephemeral=True)

        except Exception as e:
            print(f"Error in ReplyModal: {e}")
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(
                        "-# something went wrong",
                        ephemeral=True,
                    )
                else:
                    await interaction.followup.send(
                        "-# something went wrong",
                        ephemeral=True,
                    )
            except Exception:
                pass

class ConfessionButtons(discord.ui.LayoutView):
    def __init__(
        self,
        bot_instance,
        confession_id,
        text: str = "",
        guild_id: int | None = None,
        image_url: str | None = None,
    ):
        super().__init__(timeout=None)
        self.bot = bot_instance
        self.confession_id = confession_id
        self.text = text
        self.guild_id = guild_id
        self.image_url = image_url
        self.rebuild()

    def rebuild(self) -> None:
        self.clear_items()
        title = f"**anonymous confession #{self.confession_id:03d}**" if self.confession_id else "**anonymous confession**"
        body_text = truncate_text(self.text or "-# anonymous confession", 3800)
        children: list[discord.ui.Item] = [
            title_row(title),
            sep(),
            discord.ui.TextDisplay(body_text),
        ]
        if self.image_url:
            children.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=self.image_url)))
        children.append(sep())

        btn_submit = action_button("submit", self.submit_confession, custom_id="submit_confession_button")
        btn_reply = action_button("reply", self.reply_anonymous, custom_id="reply_button")
        btn_report = action_button("report", self.report_confession, custom_id="report_confession_button")

        children.append(discord.ui.ActionRow(btn_submit, btn_reply, btn_report))
        self.add_item(panel(self.guild_id, *children))

    async def _resolve_confession_id(self, interaction: discord.Interaction) -> int:
        if self.confession_id:
            try:
                return int(self.confession_id)
            except (TypeError, ValueError):
                pass
        msg = getattr(interaction, "message", None)
        if msg is None:
            return 0

        for emb in getattr(msg, "embeds", None) or []:
            footer_text = getattr(getattr(emb, "footer", None), "text", None) or ""
            m = re.search(r"#(\d+)", footer_text)
            if m:
                return int(m.group(1))

        def _walk_components(items):
            for item in items or []:
                yield item
                children = getattr(item, "children", None)
                if children:
                    yield from _walk_components(children)

        for comp in _walk_components(getattr(msg, "components", None)):
            content = getattr(comp, "content", None)
            if isinstance(content, str):
                m = re.search(r"confession\s*#(\d+)", content, re.IGNORECASE)
                if m:
                    return int(m.group(1))

        msg_id = str(getattr(msg, "id", "") or "")
        if msg_id:
            async with _confessions_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
            if isinstance(confessions, dict):
                gid = str(interaction.guild_id) if interaction.guild_id is not None else None
                for entry in confessions.values():
                    if not isinstance(entry, dict):
                        continue
                    if str(entry.get("message_id") or "") == msg_id and (
                        gid is None or str(entry.get("guild_id") or "") == gid
                    ):
                        try:
                            return int(entry["id"])
                        except (KeyError, TypeError, ValueError):
                            pass
        return 0

    async def submit_confession(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        modal = ConfessionModal(self.bot)
        await interaction.response.send_modal(modal)

    async def reply_anonymous(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        confession_id = await self._resolve_confession_id(interaction)
        if not confession_id:
            return await interaction.response.send_message("-# confession not found", ephemeral=True)
        modal = ReplyModal(self.bot, confession_id, interaction.guild_id)
        await interaction.response.send_modal(modal)

    async def report_confession(self, interaction: discord.Interaction, button: discord.ui.Button = None):
        confession_id = await self._resolve_confession_id(interaction)
        await asyncio.to_thread(
            log_audit,
            "report_confession",
            interaction.guild_id or 0,
            interaction.user.id,
            f"Confession #{confession_id}",
        )
        await interaction.response.send_message("-# confession reported to staff", ephemeral=True)

class ConfessionsCog(commands.Cog, name="Confessions"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.user_cooldowns = {}
        self._cooldown_cleanup_task = None
        self._confess_lock = _confess_lock

    async def cog_load(self):
        self._cooldown_cleanup_task = asyncio.create_task(self._cooldown_cleanup_loop())

    async def cog_unload(self):
        if self._cooldown_cleanup_task and not self._cooldown_cleanup_task.done():
            self._cooldown_cleanup_task.cancel()

    async def _cooldown_cleanup_loop(self):
        try:
            await self.bot.wait_until_ready()
            while not self.bot.is_closed():
                now = datetime.now(timezone.utc)
                expired = [k for k, expires in self.user_cooldowns.items() if expires <= now]
                for k in expired:
                    self.user_cooldowns.pop(k, None)
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            pass

    @app_commands.command(name="mconfess", description="Submit an anonymous confession with an optional image or video")
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.guild_only()
    @app_commands.describe(
        confession="Your confession text",
        media="Optional image or video attachment",
        media_url="Optional direct image or video URL",
    )
    async def mconfess(
        self,
        interaction: discord.Interaction,
        confession: app_commands.Range[str, 1, 1000],
        media: discord.Attachment = None,
        media_url: str = None,
    ):
        if not interaction.guild_id or not interaction.guild:
            await interaction.response.send_message("-# confessions can only be used in a server.", ephemeral=True)
            return

        config = await asyncio.to_thread(load_json, CONFIG_FILE)
        guild_config = config.get(str(interaction.guild_id), {}) if isinstance(config, dict) else {}
        whitelist = guild_config.get('whitelist', [])

        is_allowed = (
            is_creator(interaction.user.id)
            or interaction.user.id == interaction.guild.owner_id
            or str(interaction.user.id) in {str(uid) for uid in whitelist}
        )
        if not is_allowed:
            await interaction.response.send_message("-# no perms", ephemeral=True)
            return

        if len(confession) > 1000:
            await interaction.response.send_message(
                "-# confession cannot exceed 1000 characters.",
                ephemeral=True,
            )
            return

        if media and media_url:
            await interaction.response.send_message(
                "-# provide either a file attachment or a media url, not both.",
                ephemeral=True,
            )
            return

        clean_url = media_url.strip() if media_url else None
        if clean_url and not (clean_url.startswith("http://") or clean_url.startswith("https://")):
            await interaction.response.send_message(
                "-# invalid url — must start with http:// or https://",
                ephemeral=True,
            )
            return

        text = confession.lower()
        if URL_RE.search(text):
            await interaction.response.send_message(
                "-# links and urls are not allowed in confessions",
                ephemeral=True,
            )
            return

        filesize_limit = getattr(interaction.guild, 'filesize_limit', 10 * 1024 * 1024)

        if media:
            content_type = getattr(media, 'content_type', '') or ''
            if not (content_type.startswith("image/") or content_type.startswith("video/")):
                await interaction.response.send_message(
                    "-# only image or video files are allowed.",
                    ephemeral=True,
                )
                return

            if getattr(media, 'size', 0) > filesize_limit:
                limit_mb = int(filesize_limit / (1024 * 1024))
                await interaction.response.send_message(
                    f"-# file exceeds maximum upload size of {limit_mb}mb.",
                    ephemeral=True,
                )
                return

        user_id = interaction.user.id
        now = datetime.now(timezone.utc)
        cd_key = (interaction.guild_id, user_id)

        if cd_key in self.user_cooldowns:
            time_left = (self.user_cooldowns[cd_key] - now).total_seconds()
            if time_left > 0:
                await interaction.response.send_message(
                    f"-# wait {int(time_left)}s",
                    ephemeral=True,
                )
                return

        confession_channel_id = guild_config.get('confession_channel')
        if not confession_channel_id:
            await interaction.response.send_message(
                "-# confession channel not set — use `.confess set #channel`",
                ephemeral=True,
            )
            return

        channel = interaction.guild.get_channel(int(confession_channel_id))
        if not channel:
            await interaction.response.send_message(
                "-# confession channel not found.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        media_type = None
        ext = ""
        downloaded_bytes = None

        if media:
            content_type = getattr(media, 'content_type', '') or ''
            if content_type.startswith("image/"):
                media_type = "image"
            elif content_type.startswith("video/"):
                media_type = "video"
            _, ext = os.path.splitext(getattr(media, 'filename', '') or '')
            if not ext:
                ext = ".png" if media_type == "image" else ".mp4"
        elif clean_url:
            class _UnsafeUrlError(Exception):
                pass

            class _FileTooLargeError(Exception):
                pass

            async def _read_capped(resp, max_bytes: int) -> bytes:
                headers = getattr(resp, "headers", None)
                raw_cl = headers.get("Content-Length") if headers is not None else None
                if raw_cl is not None:
                    try:
                        if int(raw_cl) > max_bytes:
                            raise _FileTooLargeError()
                    except ValueError:
                        pass
                content = getattr(resp, "content", None)
                if content is not None and callable(getattr(content, "read", None)):
                    chunks: list[bytes] = []
                    total = 0
                    while True:
                        chunk = await content.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise _FileTooLargeError()
                        chunks.append(chunk)
                    return b"".join(chunks)
                data = await resp.read()
                if len(data) > max_bytes:
                    raise _FileTooLargeError()
                return data

            async def _fetch_url(session, url: str, max_bytes: int):
                last_status = 404
                for ua in MEDIA_USER_AGENTS:
                    current_url = url
                    try:
                        for hop in range(6):
                            if not await is_safe_url(current_url):
                                raise _UnsafeUrlError()
                            async with session.get(
                                current_url,
                                headers={"User-Agent": ua},
                                timeout=aiohttp.ClientTimeout(total=15),
                                allow_redirects=False,
                            ) as r:
                                last_status = r.status
                                if r.status in (301, 302, 303, 307, 308):
                                    if hop >= 5:
                                        raise ValueError("too many redirects")
                                    headers = r.headers or {}
                                    location = headers.get("Location") or headers.get("location")
                                    if not location:
                                        return r.status, "", b"", current_url
                                    current_url = urllib.parse.urljoin(current_url, location)
                                    continue
                                if r.status in (401, 403) and ua != MEDIA_USER_AGENTS[-1]:
                                    break
                                data = await _read_capped(r, max_bytes)
                                ctype = (r.headers.get("Content-Type", "") if r.headers else "").lower()
                                return r.status, ctype, data, current_url
                    except (_UnsafeUrlError, _FileTooLargeError):
                        raise
                    except Exception:
                        if ua == MEDIA_USER_AGENTS[-1]:
                            raise
                return last_status, "", b"", url

            try:
                async with aiohttp.ClientSession() as session:
                    target_url = clean_url
                    status, ctype, data, target_url = await _fetch_url(session, target_url, filesize_limit)

                    if status != 200:
                        await interaction.followup.send(
                            f"-# failed to download media from url (http {status}).",
                            ephemeral=True,
                        )
                        return

                    if "text/html" in ctype or "application/xhtml" in ctype:
                        html_text = data.decode("utf-8", errors="ignore")
                        extracted_url, _ = extract_media_from_html(html_text)
                        if not extracted_url:
                            await interaction.followup.send(
                                "-# could not find an image or video at that link.",
                                ephemeral=True,
                            )
                            return
                        target_url = urllib.parse.urljoin(target_url, extracted_url)
                        status, ctype, data, target_url = await _fetch_url(session, target_url, filesize_limit)
                        if status != 200:
                            await interaction.followup.send(
                                f"-# failed to download media from resolved url (http {status}).",
                                ephemeral=True,
                            )
                            return

                    downloaded_bytes = data

                    parsed_path = target_url.split("?")[0]
                    _, url_ext = os.path.splitext(parsed_path)
                    url_ext = url_ext.lower()

                    if ctype.startswith("image/") or url_ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                        media_type = "image"
                        if url_ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                            ext = url_ext
                        elif "gif" in ctype:
                            ext = ".gif"
                        elif "webp" in ctype:
                            ext = ".webp"
                        elif "jpeg" in ctype or "jpg" in ctype:
                            ext = ".jpg"
                        else:
                            ext = ".png"
                    elif ctype.startswith("video/") or url_ext in (".mp4", ".mov", ".webm"):
                        media_type = "video"
                        if url_ext in (".mp4", ".mov", ".webm"):
                            ext = url_ext
                        elif "webm" in ctype:
                            ext = ".webm"
                        elif "quicktime" in ctype:
                            ext = ".mov"
                        else:
                            ext = ".mp4"
                    else:
                        await interaction.followup.send(
                            "-# only image or video urls are allowed.",
                            ephemeral=True,
                        )
                        return

                    if len(downloaded_bytes) > filesize_limit:
                        limit_mb = int(filesize_limit / (1024 * 1024))
                        await interaction.followup.send(
                            f"-# downloaded file exceeds maximum upload size of {limit_mb}mb.",
                            ephemeral=True,
                        )
                        return
            except _UnsafeUrlError:
                await interaction.followup.send("-# unsafe or private url blocked", ephemeral=True)
                return
            except _FileTooLargeError:
                limit_mb = int(filesize_limit / (1024 * 1024))
                await interaction.followup.send(
                    f"-# downloaded file exceeds maximum upload size of {limit_mb}mb.",
                    ephemeral=True,
                )
                return
            except Exception:
                await interaction.followup.send(
                    "-# failed to post confession.",
                    ephemeral=True,
                )
                return

        confession_key = None
        sanitized_filename = None
        async with _confess_lock:
            confession_id = await asyncio.to_thread(get_next_confession_id, interaction.guild_id)
            if media_type:
                sanitized_filename = f"confession_{confession_id:03d}{ext.lower()}"
            confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
            if not isinstance(confessions, dict):
                confessions = {}
            confession_key = f"{interaction.guild_id}_{confession_id}"
            confessions[confession_key] = {
                'id': confession_id,
                'guild_id': str(interaction.guild_id),
                'user_id': str(user_id),
                'text': confession,
                'timestamp': now.isoformat(),
                'message_id': None,
                'channel_id': str(channel.id),
                'replies': [],
                'media_type': media_type,
                'filename': sanitized_filename
            }
            await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

        discord_file = None
        if media:
            try:
                discord_file = await media.to_file(filename=sanitized_filename)
            except Exception:
                async with _confess_lock:
                    confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                    if isinstance(confessions, dict):
                        confessions.pop(confession_key, None)
                        await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)
                await interaction.followup.send(
                    "-# failed to post confession.",
                    ephemeral=True,
                )
                return
        elif downloaded_bytes is not None:
            discord_file = discord.File(io.BytesIO(downloaded_bytes), filename=sanitized_filename)

        img_url = f"attachment://{sanitized_filename}" if (discord_file and media_type == "image") else None
        view = ConfessionButtons(
            self.bot,
            confession_id,
            text=confession,
            guild_id=interaction.guild_id,
            image_url=img_url,
        )
        try:
            if discord_file:
                message = await channel.send(file=discord_file, view=view)
            else:
                message = await channel.send(view=view)
        except Exception:
            async with _confess_lock:
                confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
                if isinstance(confessions, dict):
                    confessions.pop(confession_key, None)
                    await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)
            await interaction.followup.send(
                "-# failed to post confession.",
                ephemeral=True,
            )
            return

        async with _confess_lock:
            confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
            if isinstance(confessions, dict) and confession_key in confessions:
                confessions[confession_key]['message_id'] = str(message.id)
                await asyncio.to_thread(save_json, CONFESSIONS_FILE, confessions)

        self.user_cooldowns[cd_key] = now + timedelta(seconds=15)

        await interaction.followup.send(
            "-# confession posted anonymously",
            ephemeral=True,
        )

    @commands.command(name="confess_setup", aliases=["confesssetup"])
    @commands.has_permissions(administrator=True)
    @help_meta(
        usage=".confess_setup [#channel]",
        desc="sets the confession channel for the server.",
        section="Moderation",
        admin=True,
        examples=[".confess_setup #confessions"],
        params=[{"name": "channel", "type": "discord.TextChannel", "required": False, "desc": "The channel to send confessions to."}],
    )
    async def confess_setup(self, ctx, channel: discord.TextChannel = None):
        if ctx.guild is None:
            return await ctx.send("-# server only")
        channel = channel or ctx.channel
        from utils import update_config
        def _m(cfg):
            cfg.setdefault(str(ctx.guild.id), {})['confession_channel'] = str(channel.id)
        try:
            await update_config(_m)
        except Exception:
            return await ctx.send("-# couldn't save, try again")
        await ctx.send(f"-# confession channel set to {channel.mention}")

    def _authorized_confession_guilds(self, user_id: int, config: dict) -> set[str]:
        authorized: set[str] = set()
        uid_str = str(user_id)
        creator = is_creator(user_id)
        if creator and PRIMARY_GUILD_ID:
            authorized.add(str(PRIMARY_GUILD_ID))
        if isinstance(config, dict):
            for gid, gcfg in config.items():
                if not str(gid).isdigit():
                    continue
                if creator:
                    authorized.add(str(gid))
                    continue
                if isinstance(gcfg, dict):
                    wl = {str(u) for u in (gcfg.get("whitelist") or [])}
                    if uid_str in wl:
                        authorized.add(str(gid))
                        continue
                guild = self.bot.get_guild(int(gid))
                if guild is not None and getattr(guild, "owner_id", None) == user_id:
                    authorized.add(str(gid))
        for guild in getattr(self.bot, "guilds", []) or []:
            if creator or getattr(guild, "owner_id", None) == user_id:
                authorized.add(str(guild.id))
        return authorized

    async def _build_reveal_embed(self, confession: dict, guild_id: int) -> discord.Embed:
        user_ids_to_fetch: set[int] = set()
        raw_author = str(confession.get("user_id") or "")
        if raw_author.isdigit():
            user_ids_to_fetch.add(int(raw_author))
        replies = confession.get("replies") or []
        for reply in replies[:5]:
            if isinstance(reply, dict):
                raw_ruid = str(reply.get("user_id") or "")
                if raw_ruid.isdigit():
                    user_ids_to_fetch.add(int(raw_ruid))

        async def _fetch(uid: int):
            try:
                return uid, await self.bot.fetch_user(uid)
            except Exception:
                return uid, None

        results = await asyncio.gather(*[_fetch(uid) for uid in user_ids_to_fetch]) if user_ids_to_fetch else []
        user_cache = dict(results)

        user_obj = user_cache.get(int(raw_author)) if raw_author.isdigit() else None
        cid_num = int(confession.get("id", 0))
        embed = discord.Embed(
            title=f"confession #{cid_num:03d} revealed",
            description=confession.get("text", ""),
            color=get_embed_color(guild_id),
        )
        embed.add_field(
            name="author",
            value=f"{user_obj.mention} ({user_obj.id})" if user_obj else f"unknown ({raw_author})",
        )
        embed.add_field(name="timestamp", value=confession.get("timestamp", ""))
        if confession.get("media_type"):
            embed.add_field(
                name="media",
                value=f"{confession['media_type']} ({confession.get('filename') or 'file'})",
            )
        if replies:
            replies_lines = []
            for reply in replies[:5]:
                if not isinstance(reply, dict):
                    continue
                raw_ruid = str(reply.get("user_id") or "")
                reply_user = user_cache.get(int(raw_ruid)) if raw_ruid.isdigit() else None
                replies_lines.append(
                    f"R#{int(reply.get('reply_id', 0)):03d} by {reply_user.mention if reply_user else 'unknown'}"
                )
            if replies_lines:
                embed.add_field(name="replies", value="\n".join(replies_lines), inline=False)
        return embed

    @commands.command(name="cid")
    @help_meta(
        usage=".cid latest | number | user <id>",
        desc="reveals who sent a confession (dm only).",
        section="Moderation",
        examples=[".cid latest", ".cid 42", ".cid user 123456789"],
        params=[
            {"name": "target", "type": "str", "required": True, "desc": "`latest`, a confession number, or `user`."},
            {"name": "user_id", "type": "str", "required": False, "desc": "User ID to look up (only used with `user` mode)."},
        ],
        note="Staff only. Must be run in DMs. Uses cached config.",
        staff=True,
    )
    async def reveal_confession(self, ctx, target: str = None, user_id: str = None):
        if ctx.guild is not None:
            await ctx.send("-# forbidden.")
            return

        # Use cached config instead of loading from disk
        config = await asyncio.to_thread(get_config)
        authorized_guilds = self._authorized_confession_guilds(ctx.author.id, config)
        if not authorized_guilds:
            await ctx.send("-# no perms")
            return

        primary_gid = str(PRIMARY_GUILD_ID) if PRIMARY_GUILD_ID else ""
        preferred_gid = (
            primary_gid
            if primary_gid and primary_gid in authorized_guilds
            else (next(iter(authorized_guilds)) if len(authorized_guilds) == 1 else None)
        )

        async with _confessions_lock:
            confessions = await asyncio.to_thread(load_json, CONFESSIONS_FILE)
        if not isinstance(confessions, dict):
            confessions = {}

        if target == "latest":
            all_auth = [
                v for v in confessions.values()
                if isinstance(v, dict) and str(v.get('guild_id') or '') in authorized_guilds
            ]
            pref_list = (
                [v for v in all_auth if str(v.get('guild_id') or '') == preferred_gid]
                if preferred_gid
                else []
            )
            pool = pref_list or all_auth
            if not pool:
                await ctx.send("-# none found.")
                return

            latest = max(pool, key=lambda x: (str(x.get('timestamp') or ''), int(x.get('id', 0))))
            latest_gid = int(latest.get('guild_id') or preferred_gid or PRIMARY_GUILD_ID)
            embed = await self._build_reveal_embed(latest, latest_gid)
            await ctx.send(embed=embed)
            await asyncio.to_thread(
                log_audit, "reveal_latest", latest_gid, ctx.author.id, f"Confession #{latest['id']:03d}"
            )

        elif target == "user" and user_id:
            if not user_id.isdigit():
                await ctx.send("-# invalid user id")
                return

            all_auth = [
                v for v in confessions.values()
                if isinstance(v, dict)
                and str(v.get('guild_id') or '') in authorized_guilds
                and str(v.get('user_id') or '') == str(user_id)
            ]
            pref_list = (
                [v for v in all_auth if str(v.get('guild_id') or '') == preferred_gid]
                if preferred_gid
                else []
            )
            user_confessions = pref_list or all_auth

            if not user_confessions:
                await ctx.send("-# none found from that user")
                return

            audit_gid = int(user_confessions[0].get('guild_id') or preferred_gid or PRIMARY_GUILD_ID)
            try:
                user_obj = await self.bot.fetch_user(int(user_id))
                user_name = user_obj.name
            except Exception:
                user_name = "Unknown User"

            confession_list = "\n".join([f"#{c['id']:03d}: {c['text'][:50]}..." for c in user_confessions[:10]])

            embed = discord.Embed(
                title=f"confessions by {user_name}",
                description=confession_list,
                color=get_embed_color(audit_gid),
            )
            embed.set_footer(text=f"total: {len(user_confessions)}")

            await ctx.send(embed=embed)
            await asyncio.to_thread(log_audit, "reveal_user", audit_gid, ctx.author.id, f"User: {user_id}")

        elif target and target.isdigit():
            confession_id = int(target)
            confession = None
            if preferred_gid:
                candidate = confessions.get(f"{preferred_gid}_{confession_id}")
                if isinstance(candidate, dict):
                    confession = candidate
            if not confession:
                matches = [
                    confessions[f"{gid}_{confession_id}"]
                    for gid in sorted(authorized_guilds)
                    if isinstance(confessions.get(f"{gid}_{confession_id}"), dict)
                ]
                if matches:
                    confession = max(matches, key=lambda x: str(x.get('timestamp') or ''))

            if not confession:
                await ctx.send(f"-# confession #{confession_id:03d} not found.")
                return

            target_gid = int(confession.get('guild_id') or preferred_gid or PRIMARY_GUILD_ID)
            embed = await self._build_reveal_embed(confession, target_gid)
            await ctx.send(embed=embed)
            await asyncio.to_thread(
                log_audit, "reveal_confession", target_gid, ctx.author.id, f"Confession #{confession_id:03d}"
            )
        else:
            await ctx.send("-# usage: `.cid latest` | `.cid user <user_id>` | `.cid <number>`")

async def setup(bot: commands.Bot):
    await bot.add_cog(ConfessionsCog(bot))
