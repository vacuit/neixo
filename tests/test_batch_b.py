import pytest
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ext import commands

from cogs.confessions import ConfessionButtons
from cogs.giveaways import GiveawayView
from cogs.misc import EchoButton, EchoCog, EchoModal
from cogs.reminders import BdayListView, RemindListView, RemindersCog
from cogs.userinfo import AvatarView
from cogs.utility_tools import PollView, UtilityTools
from utils import get_help_meta
from v2ui import check_limits


def test_avatar_view():
    user = MagicMock(spec=discord.Member)
    user.name = "TestUser"
    user.avatar = MagicMock(spec=discord.Asset)
    user.avatar.url = "https://cdn.discordapp.com/avatars/1/a.png"
    user.avatar.replace.return_value = user.avatar
    user.avatar.is_animated.return_value = False
    user.default_avatar = user.avatar
    user.guild_avatar = MagicMock(spec=discord.Asset)
    user.guild_avatar.url = "https://cdn.discordapp.com/guilds/1/users/1/avatars/b.png"
    user.guild_avatar.replace.return_value = user.guild_avatar
    user.guild_avatar.is_animated.return_value = False
    user.banner = MagicMock(spec=discord.Asset)
    user.banner.url = "https://cdn.discordapp.com/banners/1/c.png"
    user.banner.replace.return_value = user.banner
    user.banner.is_animated.return_value = False

    view = AvatarView(author_id=123, user=user, guild_id=999)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Backwards compatibility check
    embed = view.build_embed()
    assert isinstance(embed, discord.Embed)
    assert "testuser" in embed.description.lower()

    # Button styles check
    for item in view.walk_children():
        if isinstance(item, discord.ui.Button):
            assert item.style == discord.ButtonStyle.secondary


@pytest.mark.asyncio
async def test_avatar_view_interaction_check():
    user = MagicMock(spec=discord.User)
    user.name = "User"
    user.avatar = MagicMock(spec=discord.Asset)
    user.avatar.url = "https://cdn.discordapp.com/avatars/1/a.png"
    user.avatar.replace.return_value = user.avatar
    user.avatar.is_animated.return_value = False
    user.default_avatar = user.avatar
    user.banner = None

    view = AvatarView(author_id=123, user=user, guild_id=999)

    # Author interaction
    inter_author = MagicMock(spec=discord.Interaction)
    inter_author.user.id = 123
    assert await view.interaction_check(inter_author) is True

    # Other user interaction
    inter_other = MagicMock(spec=discord.Interaction)
    inter_other.user.id = 456
    inter_other.response.send_message = AsyncMock()
    assert await view.interaction_check(inter_other) is False
    inter_other.response.send_message.assert_awaited_once()


def test_poll_view():
    question = "Which color?"
    options = ["Red", "Green", "Blue"]
    view = PollView(question=question, options=options, author_id=123, guild_id=999)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Backwards compatibility check
    embed = view.build_embed(999)
    assert isinstance(embed, discord.Embed)
    assert "which color?" in embed.title.lower()

    # Button styles check
    for item in view.walk_children():
        if isinstance(item, discord.ui.Button):
            assert item.style == discord.ButtonStyle.secondary


@pytest.mark.asyncio
async def test_poll_view_voting():
    question = "Best pet?"
    options = ["Cat", "Dog"]
    view = PollView(question=question, options=options, author_id=123, guild_id=999)

    cb = view._make_callback(0)
    inter = MagicMock(spec=discord.Interaction)
    inter.user.id = 555
    inter.guild_id = 999
    inter.response.send_message = AsyncMock()
    inter.message = MagicMock(spec=discord.Message)
    inter.message.edit = AsyncMock()

    # Vote for index 0
    await cb(inter)
    assert view.votes[555] == 0
    inter.response.send_message.assert_awaited_with("-# voted for **cat**", ephemeral=True)

    # Toggle vote off
    await cb(inter)
    assert 555 not in view.votes
    inter.response.send_message.assert_awaited_with("-# vote removed", ephemeral=True)


def test_echo_button_view():
    view = EchoButton(requester_id=123, guild_id=999)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Button check
    btns = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
    assert len(btns) == 1
    assert btns[0].style == discord.ButtonStyle.secondary
    assert btns[0].label == "open echo modal"


@pytest.mark.asyncio
async def test_echo_button_interaction_check():
    view = EchoButton(requester_id=123, guild_id=999)

    # Requester
    inter_req = MagicMock(spec=discord.Interaction)
    inter_req.guild = MagicMock(spec=discord.Guild)
    inter_req.user.id = 123
    inter_req.user.guild_permissions = discord.Permissions(administrator=False)
    assert await view.interaction_check(inter_req) is True

    # Admin
    inter_admin = MagicMock(spec=discord.Interaction)
    inter_admin.guild = MagicMock(spec=discord.Guild)
    inter_admin.user.id = 777
    inter_admin.user.guild_permissions = discord.Permissions(administrator=True)
    assert await view.interaction_check(inter_admin) is True

    # Unauthorized non-admin
    inter_stranger = MagicMock(spec=discord.Interaction)
    inter_stranger.guild = MagicMock(spec=discord.Guild)
    inter_stranger.user.id = 9999
    inter_stranger.user.guild_permissions = discord.Permissions(administrator=False)
    inter_stranger.response.send_message = AsyncMock()
    assert await view.interaction_check(inter_stranger) is False
    inter_stranger.response.send_message.assert_awaited_once_with("-# not yours", ephemeral=True)


def test_confession_buttons_view():
    bot = MagicMock()
    view = ConfessionButtons(
        bot_instance=bot,
        confession_id=42,
        text="A test secret confession",
        guild_id=111,
        image_url="https://example.com/cat.png",
    )

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    # Verify buttons
    btns = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
    assert len(btns) == 3
    for btn in btns:
        assert btn.style == discord.ButtonStyle.secondary
    labels = [b.label for b in btns]
    assert "submit" in labels
    assert "reply" in labels
    assert "report" in labels


def test_remind_list_view(monkeypatch):
    cog = MagicMock(spec=RemindersCog)
    cog._reminders_lock = AsyncMock()
    fake_reminders = {
        "items": [
            {
                "id": 1,
                "user_id": 123,
                "trigger_iso": "2030-01-01T00:00:00+00:00",
                "text": "do homework",
            },
            {
                "id": 2,
                "user_id": 123,
                "trigger_iso": "2030-01-02T00:00:00+00:00",
                "text": "call mom",
            },
        ]
    }
    monkeypatch.setattr("cogs.reminders._load_reminders", lambda: fake_reminders)

    view = RemindListView(author_id=123, cog=cog, guild_id=111)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_bday_list_view(monkeypatch):
    cog = MagicMock(spec=RemindersCog)
    cog._birthdays_lock = AsyncMock()
    fake_birthdays = {
        "items": [
            {
                "creator_id": 123,
                "target_id": 555,
                "target_name": "Alice",
                "month_day": "05-15",
            }
        ]
    }
    monkeypatch.setattr("cogs.reminders._load_birthdays", lambda: fake_birthdays)

    view = BdayListView(author_id=123, cog=cog, guild_id=111)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_giveaway_view():
    view = GiveawayView(
        guild_id=111,
        prize="Nitro 1 Month",
        end_ts=1799999999,
        host_id=123,
        host_name="Owner",
        ended=False,
        cancelled=False,
        entrants={456, 789},
    )

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)

    btns = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
    assert len(btns) == 1
    assert btns[0].style == discord.ButtonStyle.secondary
    assert btns[0].label == "enter (2)"

    # Test ended view
    ended_view = GiveawayView(
        guild_id=111,
        prize="Nitro 1 Month",
        end_ts=1799999999,
        host_id=123,
        host_name="Owner",
        ended=True,
    )
    check_limits(ended_view)

    # Test cancelled view
    cancelled_view = GiveawayView(
        guild_id=111,
        prize="Nitro 1 Month",
        end_ts=1799999999,
        host_id=123,
        host_name="Owner",
        cancelled=True,
    )
    check_limits(cancelled_view)
