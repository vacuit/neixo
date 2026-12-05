import asyncio
import io
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import utils as u
from cogs.confessions import ConfessionsCog
from utils import load_json, save_json


@pytest.fixture(autouse=True)
def isolate_data_dir(monkeypatch, tmp_path):
    import utils as u

    u._local = threading.local()
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    monkeypatch.setattr('utils.DATA_DIR', str(data_dir))
    monkeypatch.setattr('utils.DB_FILE', str(data_dir / 'bot.db'))
    monkeypatch.setattr('utils.CONFESSIONS_FILE', str(data_dir / 'confessions.json'))
    monkeypatch.setattr('utils.CONFIG_FILE', str(data_dir / 'config.json'))
    monkeypatch.setattr('cogs.confessions.CONFESSIONS_FILE', str(data_dir / 'confessions.json'))
    monkeypatch.setattr('cogs.confessions.CONFIG_FILE', str(data_dir / 'config.json'))
    u.init_files()


def build_fake_interaction(
    user_id=123,
    guild_id=999,
    guild_owner_id=888,
    confession_channel_id=777,
    filesize_limit=10 * 1024 * 1024,
):
    channel = SimpleNamespace(
        id=confession_channel_id,
        send=AsyncMock(return_value=SimpleNamespace(id=555)),
    )
    guild = SimpleNamespace(
        id=guild_id,
        owner_id=guild_owner_id,
        filesize_limit=filesize_limit,
        get_channel=MagicMock(return_value=channel),
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild=guild,
        guild_id=guild_id,
        response=SimpleNamespace(
            defer=AsyncMock(),
            send_message=AsyncMock(),
        ),
        followup=SimpleNamespace(
            send=AsyncMock(),
        ),
    )
    # Configure confession channel in config.json
    import utils as u
    cfg = {str(guild_id): {'confession_channel': str(confession_channel_id), 'whitelist': []}}
    save_json(u.CONFIG_FILE, cfg)
    return interaction, channel


@pytest.mark.asyncio
async def test_mconfess_permission_denied(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, _ = build_fake_interaction(user_id=444, guild_owner_id=888)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: False)

    await cog.mconfess.callback(cog, interaction, confession="Secret confession", media=None)

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "no perms" in msg.lower()


@pytest.mark.asyncio
async def test_mconfess_size_limit_rejection(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, _ = build_fake_interaction(user_id=123456789, filesize_limit=8 * 1024 * 1024)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    fake_media = SimpleNamespace(
        size=10 * 1024 * 1024,  # 10MB exceeds 8MB
        filename="video.mp4",
        content_type="video/mp4",
        to_file=AsyncMock(),
    )

    await cog.mconfess.callback(cog, interaction, confession="Big video", media=fake_media)

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "size" in msg.lower()
    fake_media.to_file.assert_not_called()


@pytest.mark.asyncio
async def test_mconfess_cooldown_rejection(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, _ = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    now = datetime.now(timezone.utc)
    cog.user_cooldowns[(interaction.guild_id, interaction.user.id)] = now + timedelta(seconds=12)

    await cog.mconfess.callback(cog, interaction, confession="Fast confession", media=None)

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "wait" in msg.lower()


@pytest.mark.asyncio
async def test_mconfess_url_rejection(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, _ = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    await cog.mconfess.callback(cog, interaction, confession="Check https://badlink.com", media=None)

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "links" in msg.lower() or "urls" in msg.lower()


@pytest.mark.asyncio
async def test_mconfess_invalid_media_type(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, _ = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    fake_media = SimpleNamespace(
        size=1024,
        filename="malicious.exe",
        content_type="application/x-msdownload",
        to_file=AsyncMock(),
    )

    await cog.mconfess.callback(cog, interaction, confession="Dangerous attachment", media=fake_media)

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "image" in msg.lower() or "video" in msg.lower()
    fake_media.to_file.assert_not_called()


@pytest.mark.asyncio
async def test_mconfess_success_image(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, channel = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    fake_discord_file = SimpleNamespace(filename="confession_001.png")
    fake_media = SimpleNamespace(
        size=1024,
        filename="Personal_Photo_Leak.png",
        content_type="image/png",
        to_file=AsyncMock(return_value=fake_discord_file),
    )

    await cog.mconfess.callback(cog, interaction, confession="My secret image", media=fake_media)

    interaction.response.defer.assert_called_once_with(ephemeral=True)
    fake_media.to_file.assert_called_once()
    # Check that the filename passed to to_file sanitized the original filename
    kwargs = fake_media.to_file.call_args[1]
    assert kwargs.get('filename') == "confession_001.png"

    # Channel should receive message with view and file
    channel.send.assert_called_once()
    send_kwargs = channel.send.call_args[1]
    assert 'view' in send_kwargs
    assert send_kwargs['file'] == fake_discord_file
    assert send_kwargs['view'].image_url == "attachment://confession_001.png"

    # Storage verification in confessions.json
    confessions = load_json(u.CONFESSIONS_FILE)
    key = f"{interaction.guild_id}_1"
    assert key in confessions
    entry = confessions[key]
    assert entry['media_type'] == 'image'
    assert entry['filename'] == 'confession_001.png'
    assert entry['text'] == "My secret image"
    assert entry['message_id'] == '555'


@pytest.mark.asyncio
async def test_mconfess_success_video(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)

    interaction, channel = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    fake_discord_file = SimpleNamespace(filename="confession_001.mp4")
    fake_media = SimpleNamespace(
        size=2048,
        filename="ScreenRecording_20261002.mp4",
        content_type="video/mp4",
        to_file=AsyncMock(return_value=fake_discord_file),
    )

    await cog.mconfess.callback(cog, interaction, confession="My secret video", media=fake_media)

    interaction.response.defer.assert_called_once_with(ephemeral=True)
    fake_media.to_file.assert_called_once()
    kwargs = fake_media.to_file.call_args[1]
    assert kwargs.get('filename') == "confession_001.mp4"

    channel.send.assert_called_once()
    send_kwargs = channel.send.call_args[1]
    assert 'view' in send_kwargs
    assert send_kwargs['file'] == fake_discord_file
    # Video embeds in Discord do not have view.image_url
    assert getattr(send_kwargs['view'], 'image_url', None) is None

    confessions = load_json(u.CONFESSIONS_FILE)
    key = f"{interaction.guild_id}_1"
    assert key in confessions
    entry = confessions[key]
    assert entry['media_type'] == 'video'
    assert entry['filename'] == 'confession_001.mp4'


@pytest.mark.asyncio
async def test_mconfess_both_media_and_url_rejected(monkeypatch):
    bot = MagicMock()
    cog = ConfessionsCog(bot)
    interaction, _ = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    fake_media = SimpleNamespace(size=100, filename="test.png", content_type="image/png")
    await cog.mconfess.callback(cog, interaction, confession="Confession", media=fake_media, media_url="https://example.com/pic.png")

    interaction.response.send_message.assert_called_once()
    msg = interaction.response.send_message.call_args[0][0]
    assert "not both" in msg.lower() or "either" in msg.lower()


@pytest.mark.asyncio
async def test_mconfess_success_media_url_image(monkeypatch):
    import aiohttp
    bot = MagicMock()
    cog = ConfessionsCog(bot)
    interaction, channel = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "image/png"}
        async def read(self):
            return b"fake image bytes"
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    class FakeSession:
        def get(self, url, **kwargs):
            return FakeResponse()
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    monkeypatch.setattr('aiohttp.ClientSession', lambda **kwargs: FakeSession())

    await cog.mconfess.callback(cog, interaction, confession="URL Image Confession", media=None, media_url="https://example.com/cat.png")

    interaction.response.defer.assert_called_once_with(ephemeral=True)
    channel.send.assert_called_once()
    send_kwargs = channel.send.call_args[1]
    assert 'view' in send_kwargs
    assert send_kwargs['file'].filename == "confession_001.png"
    assert send_kwargs['view'].image_url == "attachment://confession_001.png"

    confessions = load_json(u.CONFESSIONS_FILE)
    key = f"{interaction.guild_id}_1"
    assert key in confessions
    assert confessions[key]['media_type'] == 'image'
    assert confessions[key]['filename'] == 'confession_001.png'


def test_extract_media_from_html():
    from cogs.confessions import extract_media_from_html

    klipy_html = """
    <html><head>
    <meta property="og:image" content="https://static.klipy.com/thumb.webp"/>
    <meta property="og:image" content="https://static.klipy.com/anim.gif"/>
    <meta property="og:video:url" content="https://static.klipy.com/clip.mp4"/>
    </head></html>
    """
    url, mtype = extract_media_from_html(klipy_html)
    assert url == "https://static.klipy.com/anim.gif"
    assert mtype == "image"

    video_html = """
    <html><head>
    <meta property="og:image" content="https://static.example.com/poster.jpg"/>
    <meta property="og:video" content="https://static.example.com/video.mp4"/>
    </head></html>
    """
    url, mtype = extract_media_from_html(video_html)
    assert url == "https://static.example.com/video.mp4"
    assert mtype == "video"

    image_html = """
    <html><head>
    <meta property="og:image" content="https://static.example.com/photo.png"/>
    </head></html>
    """
    url, mtype = extract_media_from_html(image_html)
    assert url == "https://static.example.com/photo.png"
    assert mtype == "image"

    empty_html = "<html><head></head><body>No meta here</body></html>"
    url, mtype = extract_media_from_html(empty_html)
    assert url is None
    assert mtype is None


@pytest.mark.asyncio
async def test_mconfess_success_media_url_html_page(monkeypatch):
    import aiohttp
    bot = MagicMock()
    cog = ConfessionsCog(bot)
    interaction, channel = build_fake_interaction(user_id=123456789)
    monkeypatch.setattr('cogs.confessions.is_creator', lambda uid: True)

    class FakeResponse:
        def __init__(self, status, headers, data):
            self.status = status
            self.headers = headers
            self._data = data

        async def read(self):
            return self._data

        async def text(self, errors="ignore"):
            return self._data.decode("utf-8", errors=errors)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    html_content = (
        '<html><head>'
        '<meta property="og:image" content="https://static.klipy.com/uwu.gif"/>'
        '</head></html>'
    ).encode("utf-8")

    class FakeSession:
        def get(self, url, **kwargs):
            if "klipy.com/gifs" in url:
                return FakeResponse(200, {"Content-Type": "text/html; charset=utf-8"}, html_content)
            elif "static.klipy.com/uwu.gif" in url:
                return FakeResponse(200, {"Content-Type": "image/gif"}, b"fake gif bytes")
            return FakeResponse(404, {}, b"")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    monkeypatch.setattr('aiohttp.ClientSession', lambda **kwargs: FakeSession())

    await cog.mconfess.callback(
        cog,
        interaction,
        confession="Klipy gif test",
        media=None,
        media_url="https://klipy.com/gifs/uwu-owo-13"
    )

    interaction.response.defer.assert_called_once_with(ephemeral=True)
    channel.send.assert_called_once()
    send_kwargs = channel.send.call_args[1]
    assert 'view' in send_kwargs
    assert send_kwargs['file'].filename == "confession_001.gif"
    assert send_kwargs['view'].image_url == "attachment://confession_001.gif"

    confessions = load_json(u.CONFESSIONS_FILE)
    key = f"{interaction.guild_id}_1"
    assert key in confessions
    assert confessions[key]['media_type'] == 'image'
    assert confessions[key]['filename'] == 'confession_001.gif'


