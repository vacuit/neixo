import pytest
from unittest.mock import AsyncMock, MagicMock

import discord
from discord import ui

from v2ui import (
    ConfirmLayoutView,
    OwnedLayoutView,
    PaginatorLayoutView,
    action_button,
    check_limits,
    edit_button,
    panel,
    refresh,
    send_panel,
    sep,
    setting_row,
    title_row,
    toggle_button,
    truncate_text,
)


@pytest.mark.asyncio
async def test_owned_layout_view_allowed_user_ids():
    # 1. Single author_id
    view_single = OwnedLayoutView(author_id=100)
    assert view_single.allowed_user_ids == {100}

    mock_owner = MagicMock()
    mock_owner.user.id = 100
    assert await view_single.interaction_check(mock_owner) is True

    mock_other = MagicMock()
    mock_other.user.id = 200
    mock_other.response.send_message = AsyncMock()
    assert await view_single.interaction_check(mock_other) is False
    mock_other.response.send_message.assert_awaited_once_with("-# not yours", ephemeral=True)

    # 2. Multi-user whitelist (allowed_user_ids)
    view_multi = OwnedLayoutView(allowed_user_ids=[101, 102, 103])
    assert view_multi.allowed_user_ids == {101, 102, 103}

    for uid in (101, 102, 103):
        m = MagicMock()
        m.user.id = uid
        assert await view_multi.interaction_check(m) is True

    m_stranger = MagicMock()
    m_stranger.user.id = 999
    m_stranger.response.send_message = AsyncMock()
    assert await view_multi.interaction_check(m_stranger) is False

    # 3. None allowed_user_ids (public view)
    view_public = OwnedLayoutView(author_id=None, allowed_user_ids=None)
    assert view_public.allowed_user_ids is None
    m_anyone = MagicMock()
    m_anyone.user.id = 555
    assert await view_public.interaction_check(m_anyone) is True


@pytest.mark.asyncio
async def test_confirm_layout_view():
    view = ConfirmLayoutView(author_id=42, prompt="delete this channel?", guild_id=123)
    check_limits(view)
    assert view.value is None

    # Verify children structure
    assert view.total_children_count <= 40
    assert view.content_length() <= 4000

    # Interaction check
    m_wrong = MagicMock()
    m_wrong.user.id = 99
    m_wrong.response.send_message = AsyncMock()
    assert await view.interaction_check(m_wrong) is False

    # Confirm action
    m_right = MagicMock()
    m_right.user.id = 42
    m_right.response.is_done.return_value = False
    m_right.response.edit_message = AsyncMock()

    await view._on_confirm(m_right)
    assert view.value is True
    assert view.interaction == m_right
    m_right.response.edit_message.assert_awaited_once()

    # Cancel action on fresh view
    view2 = ConfirmLayoutView(author_id=42, prompt="cancel test")
    m_right2 = MagicMock()
    m_right2.user.id = 42
    m_right2.response.is_done.return_value = False
    m_right2.response.edit_message = AsyncMock()

    await view2._on_cancel(m_right2)
    assert view2.value is False
    assert view2.interaction == m_right2


@pytest.mark.asyncio
async def test_paginator_layout_view():
    pages = ["page one content", "page two content", "page three content"]
    view = PaginatorLayoutView(author_id=10, pages=pages, title="test paginator", guild_id=999)
    check_limits(view)
    assert view.index == 0

    # Next page
    m_user = MagicMock()
    m_user.user.id = 10
    m_user.response.is_done.return_value = False
    m_user.response.edit_message = AsyncMock()

    await view._on_next(m_user)
    assert view.index == 1

    await view._on_next(m_user)
    assert view.index == 2

    # Cannot exceed max page
    await view._on_next(m_user)
    assert view.index == 2

    # Prev page
    await view._on_prev(m_user)
    assert view.index == 1

    await view._on_prev(m_user)
    assert view.index == 0

    # Cannot go below 0
    await view._on_prev(m_user)
    assert view.index == 0


def test_helper_primitives():
    btn_toggle = toggle_button(True, text="enabled")
    assert "●" in btn_toggle.label
    assert btn_toggle.style == discord.ButtonStyle.secondary

    btn_toggle_off = toggle_button(False, text="disabled")
    assert "○" in btn_toggle_off.label
    assert btn_toggle_off.style == discord.ButtonStyle.secondary

    btn_edit = edit_button()
    assert btn_edit.label == "✎"

    btn_act = action_button("refresh")
    assert btn_act.label == "refresh"

    s = sep()
    assert isinstance(s, ui.Separator)

    # title_row with and without accessory
    tr_plain = title_row("Plain Title")
    assert isinstance(tr_plain, ui.TextDisplay)

    tr_section = title_row("Section Title", accessory=btn_edit)
    assert isinstance(tr_section, ui.Section)

    sr = setting_row("Setting", "Subtext", accessory=btn_edit)
    assert isinstance(sr, ui.Section)

    p = panel(1234, tr_plain)
    assert isinstance(p, ui.Container)


def test_paginator_from_items_and_char_budget():
    items = [f"item {i}: " + ("x" * 600) for i in range(15)]
    view = PaginatorLayoutView.from_items(
        author_id=1,
        items=items,
        per_page=10,
        title="large list",
        guild_id=123,
    )
    check_limits(view)
    assert len(view.pages) >= 3
    for p in view.pages:
        assert len(p) <= 3500

    # Backward-compatible items=/per_page= kwargs
    compat_view = PaginatorLayoutView(author_id=1, items=["a", "b", "c"], per_page=2, title="compat")
    check_limits(compat_view)
    assert len(compat_view.pages) == 2

    # Truncates huge single-page string safely
    assert len(truncate_text("a" * 5000, 4000)) == 4000
    huge_view = PaginatorLayoutView(author_id=1, pages=["z" * 5000], title="title")
    check_limits(huge_view)


def test_check_limits_catches_invalid_layouts():
    empty_container_view = ui.LayoutView()
    empty_container_view.add_item(ui.Container())
    with pytest.raises(ValueError):
        check_limits(empty_container_view)

    bad_row_view = ui.LayoutView()
    row = ui.ActionRow(*[ui.Button(label=str(i)) for i in range(5)])
    row._children.append(ui.Button(label="6"))
    bad_row_view.add_item(row)
    with pytest.raises(ValueError):
        check_limits(bad_row_view)


@pytest.mark.asyncio
async def test_refresh_and_send_panel_legacy_clearing():
    view = PaginatorLayoutView(author_id=10, pages=["hello"], guild_id=1)

    # Normal V2 interaction does not force content/embeds keys unnecessarily
    inter_v2 = MagicMock(spec=discord.Interaction)
    inter_v2.message = MagicMock(spec=discord.Message)
    inter_v2.message.content = ""
    inter_v2.message.embeds = []
    inter_v2.response.is_done.return_value = False
    inter_v2.response.edit_message = AsyncMock()
    await refresh(inter_v2, view)
    assert inter_v2.response.edit_message.await_args.kwargs == {"view": view}

    # Legacy message with content/embeds gets cleared cleanly
    inter_legacy = MagicMock(spec=discord.Interaction)
    inter_legacy.message = MagicMock(spec=discord.Message)
    inter_legacy.message.content = "-# loading..."
    inter_legacy.message.embeds = []
    inter_legacy.response.is_done.return_value = False
    inter_legacy.response.edit_message = AsyncMock()
    await refresh(inter_legacy, view)
    assert inter_legacy.response.edit_message.await_args.kwargs == {
        "view": view,
        "content": None,
        "embeds": [],
    }

    # send_panel rejects non-empty content alongside V2 view
    ctx = MagicMock()
    ctx.send = AsyncMock()
    with pytest.raises(ValueError):
        await send_panel(ctx, view, content="invalid")

    # send_panel with Mock ctx works normally
    msg = await send_panel(ctx, view)
    ctx.send.assert_awaited_once_with(view=view)
    assert view.message == msg

