import pytest
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ext import commands

from cogs.autoresponse import AutoResponse, AutoResponseConfigView
from cogs.counting import Counting, CountingConfigView
from cogs.digest import Digest, DigestConfigView
from cogs.milestones import Milestones, MilestoneConfigView
from cogs.sticky import Sticky, StickyConfigView
from cogs.tempvoice import TempVoice, TempVoiceConfigView
from cogs.vanity import Vanity, VanityConfigView
from cogs.welcome import Welcome, WelcomeConfigView
from utils import get_help_meta
from v2ui import check_limits


def test_welcome_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Welcome(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 111111
    guild.name = "Test Guild"
    guild.me = None
    guild.get_channel.return_value = None

    cfg = {"channel_id": "12345", "message": "welcome {user}", "enabled": True}
    view = WelcomeConfigView(author_id=555, cog=cog, guild=guild, cfg=cfg)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.welcome_config)
    assert meta is not None
    assert meta["usage"] == "`.welcome config`"
    assert meta["section"] == "Server Management"
    assert meta["perm_tier"] == "admin"


def test_sticky_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Sticky(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 222222
    guild.get_channel.return_value = None

    cog.state = {"222222": {"9999": {"content": "rules here", "anchor": None, "since": 0}}}
    view = StickyConfigView(author_id=555, cog=cog, guild=guild, channel_id=9999)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.sticky_config)
    assert meta is not None
    assert meta["usage"].startswith("`.sticky config")
    assert meta["section"] == "Utility"
    assert meta["staff"] is True


def test_counting_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Counting(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 333333
    guild.get_channel.return_value = None

    cog._state = {"333333": {"channel": "8888", "current": 10, "last_user": None, "scores": {}, "high_score": 15}}
    view = CountingConfigView(author_id=555, cog=cog, guild=guild)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.counting_config)
    assert meta is not None
    assert meta["usage"] == "`.counting config`"
    assert meta["section"] == "Mini-Games"
    assert meta["perm_tier"] == "admin"


def test_tempvoice_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = TempVoice(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 444444
    guild.get_channel.return_value = None

    cog.configs = {"444444": {"master": 7777, "template": "{owner}'s crib"}}
    view = TempVoiceConfigView(author_id=555, cog=cog, guild=guild)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.voice_config)
    assert meta is not None
    assert meta["usage"] == "`.voice config`"
    assert meta["section"] == "Utility"
    assert meta["staff"] is True


def test_autoresponse_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = AutoResponse(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 555555

    cog._auto_cache = {"555555": {"ping": "pong", "hi": "hello there {user.mention}"}}
    view = AutoResponseConfigView(author_id=123, cog=cog, guild=guild)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.auto_config)
    assert meta is not None
    assert meta["usage"] == "`.auto config`"
    assert meta["section"] == "Server Management"
    assert meta["perm_tier"] == "admin"


def test_milestone_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Milestones(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 666666
    guild.member_count = 120
    guild.name = "Milestone Guild"
    guild.icon = None

    view = MilestoneConfigView(author_id=123, cog=cog, guild=guild)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.milestone_config)
    assert meta is not None
    assert meta["usage"] == "`.milestone config`"
    assert meta["section"] == "Server Management"
    assert meta["perm_tier"] == "admin"


def test_digest_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Digest(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 777777

    view = DigestConfigView(author_id=123, cog=cog, guild=guild)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.digest_config)
    assert meta is not None
    assert meta["usage"] == "`.digest config`"
    assert meta["section"] == "Server Management"
    assert meta["perm_tier"] == "admin"


def test_vanity_config_view():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Vanity(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 888888

    rule = (".gg/test", 112233, "welcome {user}", 445566)
    view = VanityConfigView(author_id=123, cog=cog, guild=guild, rule=rule)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Help meta check
    meta = get_help_meta(cog.vanity_config)
    assert meta is not None
    assert meta["usage"] == "`.vanity config`"
    assert meta["section"] == "Vanity"
    assert meta["perm_tier"] == "admin"
