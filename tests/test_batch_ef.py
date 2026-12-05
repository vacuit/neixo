from __future__ import annotations

import unittest.mock as mock
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.admin import BaitConfigView
from cogs.ai import ModelSelectView, NvidiaModelView
from cogs.theme_views import (
    ConfirmView,
    PreviewPaginatorView,
    PreviewView,
    RolePickerView,
    ThemeConfirmView,
)
from v2ui import OwnedLayoutView, check_limits


def test_nvidia_model_view():
    ctx = MagicMock()
    ctx.author.id = 123
    ctx.guild.id = 456
    models = [{"id": f"model-{i}"} for i in range(50)]

    view = NvidiaModelView(ctx, models)
    assert isinstance(view, OwnedLayoutView)
    assert view.total == 2
    assert view.page == 0

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_model_select_view():
    cog = MagicMock()
    user = MagicMock(spec=discord.User)
    user.id = 123

    view = ModelSelectView(cog, "stepfun-ai/step-5-preview", guild_id=456, is_dm_menu=False, user=user)
    assert isinstance(view, OwnedLayoutView)
    assert view.current_model == "stepfun-ai/step-5-preview"

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_role_picker_view():
    guild = MagicMock(spec=discord.Guild)
    guild.id = 123
    role1 = MagicMock(spec=discord.Role)
    role1.id = 1
    role1.name = "Admin"
    role2 = MagicMock(spec=discord.Role)
    role2.id = 2
    role2.name = "Mod"
    guild.roles = [role1, role2]

    cb = AsyncMock()
    view = RolePickerView(guild, "Owner", author_id=999, on_pick=cb, prompt="-# choose role")
    assert isinstance(view, OwnedLayoutView)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_theme_confirm_view():
    view = ThemeConfirmView(author_id=123, prompt="-# confirm reset?", guild_id=456)
    assert isinstance(view, OwnedLayoutView)
    assert view.confirmed is False

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_preview_view():
    changes = [("general", "★-general"), ("chat", "★-chat"), ("memes", "★-memes"), ("bot", "★-bot")]
    view = PreviewView(author_id=123, op_label="prefix add ★", changes=changes, warn="", guild_id=456)
    assert isinstance(view, OwnedLayoutView)
    assert view.build_embed() is not None

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_preview_paginator_view():
    changes = [(f"chan-{i}", f"★-chan-{i}") for i in range(25)]
    view = PreviewPaginatorView(author_id=123, op_label="full preview", changes=changes, guild_id=456)
    assert isinstance(view, OwnedLayoutView)
    assert view.total == 3
    assert view.page == 0
    assert view.build_embed() is not None

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_bait_config_view(monkeypatch):
    guild = MagicMock(spec=discord.Guild)
    guild.id = 456

    mock_settings = {
        "enabled": True,
        "channel_id": "111",
        "logs_channel_id": "222",
        "jailed_role_id": "333",
        "action": "jail",
        "delay_seconds": 43200,
    }

    import utils
    monkeypatch.setattr(utils, "get_bait_settings", lambda gid: dict(mock_settings))
    monkeypatch.setattr(utils, "save_bait_settings", lambda gid, s: None)

    view = BaitConfigView(author_id=123, guild=guild)
    assert isinstance(view, OwnedLayoutView)

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)
