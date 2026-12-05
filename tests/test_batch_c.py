from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
import discord

from cogs.social import (
    AdoptProposalView,
    DisownConfirmView,
    DivorceConfirmView,
    EmancipateConfirmView,
    MakeParentProposalView,
    MarryProposalView,
    PINK_LOTUS,
    RED_LOTUS,
    RPSView,
    TriviaView,
    WYRView,
)
from v2ui import OwnedLayoutView, check_limits


def _make_member(user_id: int, name: str = "User", guild_id: int = 1):
    m = MagicMock(spec=discord.Member)
    m.id = user_id
    m.display_name = name
    m.mention = f"<@{user_id}>"
    m.name = name.lower()
    m.guild = SimpleNamespace(id=guild_id)
    return m


def test_marry_proposal_view():
    author = _make_member(101, "Proposer")
    target = _make_member(202, "Target")
    cog = MagicMock()

    view = MarryProposalView(author, target, cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {202}
    assert view.author_id == 202
    assert str(view.accept_btn.emoji) == PINK_LOTUS
    assert str(view.decline_btn.emoji) == RED_LOTUS
    assert view.accept_btn.style == discord.ButtonStyle.secondary
    assert view.decline_btn.style == discord.ButtonStyle.secondary
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_adopt_proposal_view():
    author = _make_member(101, "Parent")
    target = _make_member(202, "Child")
    cog = MagicMock()

    view = AdoptProposalView(author, target, cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {202}
    assert view.author_id == 202
    assert str(view.accept_btn.emoji) == PINK_LOTUS
    assert str(view.decline_btn.emoji) == RED_LOTUS
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_makeparent_proposal_view():
    author = _make_member(101, "Child")
    target = _make_member(202, "Parent")
    cog = MagicMock()

    view = MakeParentProposalView(author, target, cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {202}
    assert view.author_id == 202
    assert str(view.accept_btn.emoji) == PINK_LOTUS
    assert str(view.decline_btn.emoji) == RED_LOTUS
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_disown_confirm_view():
    author = _make_member(101, "Parent")
    cog = MagicMock()

    view = DisownConfirmView(author, 202, cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {101}
    assert view.confirm_btn.style == discord.ButtonStyle.secondary
    assert view.cancel_btn.style == discord.ButtonStyle.secondary
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_emancipate_confirm_view():
    author = _make_member(101, "Child")
    cog = MagicMock()

    view = EmancipateConfirmView(author, [201, 202], cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {101}
    assert view.confirm_btn.style == discord.ButtonStyle.secondary
    assert view.cancel_btn.style == discord.ButtonStyle.secondary
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_divorce_confirm_view():
    author = _make_member(101, "Spouse")
    cog = MagicMock()

    view = DivorceConfirmView(author, 202, cog)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {101}
    assert view.confirm_btn.style == discord.ButtonStyle.secondary
    assert view.cancel_btn.style == discord.ButtonStyle.secondary
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_rps_view():
    author = _make_member(101, "P1")
    opponent = _make_member(202, "P2")

    # 1. 2-player mode
    view = RPSView(author, opponent)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {101, 202}
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    # 2. Solo mode against bot
    solo_view = RPSView(author)
    assert isinstance(solo_view, OwnedLayoutView)
    assert solo_view.allowed_user_ids == {101}
    check_limits(solo_view)


def test_trivia_view():
    author = _make_member(101, "Quizzer")
    options = ["Paris", "London", "Berlin", "Rome"]
    view = TriviaView(author, "Paris", options, question="What is the capital of France?", category="Geography", difficulty="easy")

    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {101}
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


@pytest.mark.asyncio
async def test_wyr_view():
    view = WYRView("fly", "be invisible", guild_id=1)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids is None  # all users allowed
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    # Test voting interaction
    inter1 = MagicMock(spec=discord.Interaction)
    inter1.user = SimpleNamespace(id=555)
    inter1.response = MagicMock()
    inter1.response.is_done.return_value = False
    inter1.response.edit_message = AsyncMock()

    await view.btn_a(inter1)
    assert 555 in view.votes1
    assert 555 not in view.votes2

    await view.btn_b(inter1)
    assert 555 not in view.votes1
    assert 555 in view.votes2



from cogs.serverstats import EmojiLBView, LBPageView, StarboardConfigView
from cogs.leveling import LevelingConfigView
from cogs.profile import RPCConfigView, rpc


def test_lb_page_view():
    bot = MagicMock()
    ctx = MagicMock()
    ctx.author.id = 111
    ctx.guild.id = 999
    rows = [(i, 100 - i) for i in range(1, 25)]

    view = LBPageView(bot, ctx, rows, "Leaderboard", "subtitle", unit=" msgs", per_page=10)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {111}
    assert view.total == 3
    assert view.page == 0
    assert view.prev_btn.disabled is True
    assert view.next_btn.disabled is False
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


def test_emoji_lb_view():
    bot = MagicMock()
    ctx = MagicMock()
    ctx.author.id = 222
    ctx.guild.id = 999
    counts = [("⭐", 50), ("🔥", 30), ("❤️", 20)]

    view = EmojiLBView(bot, ctx, counts, "Emoji LB", "subtitle", per_page=10)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {222}
    assert view.total == 1
    assert view.prev_btn.disabled is True
    assert view.next_btn.disabled is True
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000


@pytest.mark.asyncio
async def test_starboard_config_view():
    guild = SimpleNamespace(id=888)
    view = StarboardConfigView(author_id=333, guild=guild)

    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {333}
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    inter = MagicMock(spec=discord.Interaction)
    inter.response = MagicMock()
    inter.response.is_done.return_value = False
    inter.response.edit_message = AsyncMock()

    # Toggle protect without channel set (in-memory)
    init_protect = view.protect
    await view._on_toggle_protect(inter)
    assert view.protect != init_protect

    # Select channel (persists to db)
    inter.data = {"values": ["12345"]}
    await view._on_channel_select(inter)
    assert view.channel_id == 12345

    # Toggle protect with channel set
    await view._on_toggle_protect(inter)


@pytest.mark.asyncio
async def test_leveling_config_view():
    cog = MagicMock()
    cog.is_guild_disabled.return_value = False
    cog.get_guild_notifications_enabled = AsyncMock(return_value=True)
    cog.set_guild_disabled = AsyncMock()
    cog.set_guild_notifications_enabled = AsyncMock()
    cog._disabled_guilds = set()
    guild = SimpleNamespace(id=777)

    view = LevelingConfigView(author_id=444, cog=cog, guild=guild)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {444}
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    inter = MagicMock(spec=discord.Interaction)
    inter.response = MagicMock()
    inter.response.is_done.return_value = False
    inter.response.edit_message = AsyncMock()

    await view._on_toggle_leveling(inter)
    await view._on_toggle_notify(inter)


@pytest.mark.asyncio
async def test_rpc_config_view():
    view = RPCConfigView(author_id=555, guild_id=123)
    assert isinstance(view, OwnedLayoutView)
    assert view.allowed_user_ids == {555}
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    inter = MagicMock(spec=discord.Interaction)
    inter.response = MagicMock()
    inter.response.is_done.return_value = False
    inter.response.edit_message = AsyncMock()

    await view._on_clear(inter)
    assert len(rpc.list_entries()) == 0
