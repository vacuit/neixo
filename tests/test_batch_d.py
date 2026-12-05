from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
import discord
from discord import ui

from cogs.acromania import AcroSubmitView, AcroVoteView
from cogs.battleroyale import BattleRoyaleLobby
from cogs.hangman import HangmanView
from cogs.lastword import LetterSelectView, LobbyView
from cogs.minigames import (
    BJView,
    BombLobbyView,
    C4View,
    GameChallengeView,
    TTTView,
)
from v2ui import OwnedLayoutView, check_limits


class DummyUser:
    def __init__(self, uid: int, name: str, guild_id: int = 1):
        self.id = uid
        self.display_name = name
        self.mention = f"<@{uid}>"
        self.name = name.lower()
        self.guild = SimpleNamespace(id=guild_id)
        self.bot = False


def test_ttt_view():
    p1 = DummyUser(1, "Alice")
    p2 = DummyUser(2, "Bob")
    view = TTTView(cog=MagicMock(), host_id=p1.id, players={"X": p1, "O": p2}, bot_duel=False)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    content = view._content()
    assert "Alice" in content
    assert "Bob" in content
    assert "❌" in content

    # Check button mark update
    view.cells[0] = "X"
    view.rebuild_labels()
    b0 = view.mark_button(0)
    assert b0.label == "❌"


def test_c4_view():
    p1 = DummyUser(1, "Alice")
    p2 = DummyUser(2, "Bob")
    view = C4View(cog=MagicMock(), host_id=p1.id, players={"X": p1, "O": p2}, bot_duel=False)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    rendered = view._render()
    assert "1️⃣ 2️⃣ 3️⃣ 4️⃣ 5️⃣ 6️⃣ 7️⃣" in rendered
    assert "⚫" in rendered
    view.board[5][0] = "X"
    rendered_drop = view._render()
    assert "🔴" in rendered_drop


def test_bj_view():
    player = DummyUser(1, "Gambler")
    view = BJView(cog=MagicMock(), player=player, stake=100)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    assert view.hit_button.label == "hit"
    assert view.stand_button.label == "stand"
    assert view.double_button.label == "double"
    assert view.hit_button.style == discord.ButtonStyle.secondary
    assert view.stand_button.style == discord.ButtonStyle.secondary
    assert view.double_button.style == discord.ButtonStyle.secondary


def test_bomb_lobby_view():
    cog = MagicMock()
    view = BombLobbyView(cog=cog, channel_id=10, host_id=1, guild_id=123)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    assert view.join_button.style == discord.ButtonStyle.secondary
    assert view.leave_button.style == discord.ButtonStyle.secondary
    assert view.start_button.style == discord.ButtonStyle.success
    assert view.cancel_button.style == discord.ButtonStyle.danger


def test_hangman_view():
    view = HangmanView(author_id=123, word="PYTHON", category="general", guild_id=999)

    assert isinstance(view, OwnedLayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    assert view.display_word() == "\\_ \\_ \\_ \\_ \\_ \\_"
    assert view.is_won() is False
    assert view.is_lost() is False

    view.guessed.add("P")
    assert "P" in view.display_word()


def test_lastword_lobby_view():
    channel = MagicMock(spec=discord.TextChannel)
    channel.guild = SimpleNamespace(id=123)
    channel.id = 10
    cog = MagicMock()
    cog._lobby_players = {10: []}
    cog._lobby_host = {10: 1}

    view = LobbyView(cog, channel)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    assert view.join_button.style == discord.ButtonStyle.secondary
    assert view.leave_button.style == discord.ButtonStyle.secondary
    assert view.start_button.style == discord.ButtonStyle.success
    assert view.cancel_button.style == discord.ButtonStyle.danger


def test_lastword_letter_select_view():
    view = LetterSelectView(options=["A", "B", "C"], author_id=1, guild_id=123)

    assert isinstance(view, OwnedLayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    assert len(view.buttons) == 3


def test_acromania_submit_view():
    view = AcroSubmitView(acronym="BLT", guild_id=123)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    assert view.submit_button.style == discord.ButtonStyle.secondary


def test_acromania_vote_view():
    user = DummyUser(2, "Bob")
    entries = [(1, "Bacon Lettuce Tomato", user)]
    view = AcroVoteView(acronym="BLT", numbered_entries=entries, guild_id=123)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    assert len(view.vote_buttons) == 1
    assert view.vote_buttons[0].style == discord.ButtonStyle.secondary


def test_battleroyale_lobby():
    host = DummyUser(1, "Host", guild_id=123)
    view = BattleRoyaleLobby(host=host, guild_id=123)

    assert isinstance(view, ui.LayoutView)
    check_limits(view)
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    assert view.join_btn.style == discord.ButtonStyle.secondary
    assert view.leave_btn.style == discord.ButtonStyle.secondary
    assert view.start_btn.style == discord.ButtonStyle.success
    assert view.cancel_btn.style == discord.ButtonStyle.danger

