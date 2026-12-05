import json
import pytest
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ext import commands

from cogs.bumps import (
    DEFAULT_CONFIG,
    Bumps,
    BumpConfigView,
    compute_recovery_delay,
    format_guild_config,
    get_default_config,
    render_remind_text,
    render_thanks_text,
)
from utils import get_help_meta
from v2ui import OwnedLayoutView, check_limits


def test_default_config_keys():
    expected = {
        "enabled": False,
        "channel_id": None,
        "role_id": None,
        "ping": False,
        "remind_text": None,
        "thanks_text": None,
        "auto_clean": False,
        "auto_lock": False,
        "next_bump_at": None,
    }
    assert DEFAULT_CONFIG == expected
    copy_cfg = get_default_config()
    assert copy_cfg == expected
    # Verify returning a copy, not the mutable global
    copy_cfg["enabled"] = True
    assert DEFAULT_CONFIG["enabled"] is False


def test_format_guild_config():
    # None or empty dict returns default
    assert format_guild_config(None) == DEFAULT_CONFIG
    assert format_guild_config({}) == DEFAULT_CONFIG

    # Merging partial overrides
    partial = {"enabled": True, "ping": True, "channel_id": 123456789}
    merged = format_guild_config(partial)
    assert merged["enabled"] is True
    assert merged["ping"] is True
    assert merged["channel_id"] == 123456789
    assert merged["auto_clean"] is False
    assert merged["role_id"] is None


def test_config_json_serialization():
    cfg = get_default_config()
    cfg["enabled"] = True
    cfg["channel_id"] = 12345
    cfg["remind_text"] = "time to bump!"
    serialized = json.dumps(cfg)
    loaded = json.loads(serialized)
    assert loaded == cfg
    assert loaded["enabled"] is True
    assert loaded["channel_id"] == 12345


def test_render_thanks_text_safe_substitutions():
    template = "thanks {user} for bumping! count: {count}, streak: {streak}"
    rendered = render_thanks_text(template, "<@12345>", 10, 4)
    assert rendered == "thanks <@12345> for bumping! count: 10, streak: 4"

    # Safely preserves unknown keys without raising KeyError or evaluating
    template_extra = "thanks {user}! code: {unknown_placeholder}"
    rendered_extra = render_thanks_text(template_extra, "<@12345>", 1, 1)
    assert rendered_extra == "thanks <@12345>! code: {unknown_placeholder}"

    # Multiple identical placeholders
    multi = "{user} bumped! good job {user} ({count}/{count})"
    assert render_thanks_text(multi, "alice", 3, 1) == "alice bumped! good job alice (3/3)"


def test_render_remind_text():
    # Default text without role
    assert render_remind_text(None) == "-# time to bump! `/bump` is ready."
    assert render_remind_text("") == "-# time to bump! `/bump` is ready."

    # Default text with role
    assert render_remind_text(None, "<@&999>") == "-# <@&999> time to bump! `/bump` is ready."

    # Custom text with {role} placeholder
    custom_role = "wake up {role}, bump time!"
    assert render_remind_text(custom_role, "<@&999>") == "wake up <@&999>, bump time!"

    # Custom text without {role} placeholder
    custom_plain = "time to bump the server!"
    assert render_remind_text(custom_plain, "<@&999>") == "<@&999> time to bump the server!"
    assert render_remind_text(custom_plain, "") == "time to bump the server!"


def test_recovery_math():
    now = 1000.0

    # Overdue bump (next_bump_at in the past) -> fires immediately with delay=0.0
    overdue_at = 900.0
    assert compute_recovery_delay(overdue_at, now) == 0.0

    # Future bump -> computes remaining delay
    future_at = 1250.0
    assert compute_recovery_delay(future_at, now) == 250.0

    # Exact match -> 0.0
    assert compute_recovery_delay(1000.0, now) == 0.0

    # Unset next_bump_at -> None
    assert compute_recovery_delay(None, now) is None


def test_recovery_scheduling_logic():
    now = 1000.0
    all_guilds = {
        "101": {"enabled": False, "next_bump_at": 1500.0, "channel_id": 1},
        "102": {"enabled": True, "next_bump_at": None, "channel_id": 2},
        "103": {"enabled": True, "next_bump_at": 950.0, "channel_id": 3},
        "104": {"enabled": True, "next_bump_at": 1600.0, "channel_id": 4},
    }

    scheduled = {}
    for gid_str, gcfg in all_guilds.items():
        if not gcfg.get("enabled"):
            continue
        next_bump = gcfg.get("next_bump_at")
        delay = compute_recovery_delay(next_bump, now)
        if delay is not None:
            scheduled[int(gid_str)] = delay

    # 101 skipped (disabled)
    assert 101 not in scheduled
    # 102 skipped (next_bump_at is None)
    assert 102 not in scheduled
    # 103 overdue -> delay 0.0
    assert scheduled[103] == 0.0
    # 104 future -> delay 600.0
    assert scheduled[104] == 600.0


def test_command_permissions_cooldown_and_help_meta():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Bumps(bot)

    cmds = [
        cog.bumpreminder,
        cog.bumpreminder_on,
        cog.bumpreminder_off,
        cog.bumpreminder_config,
    ]

    for cmd in cmds:
        # Check permissions check: manage_guild
        has_manage_guild = False
        for check in cmd.checks:
            # check function closure contains perms dict
            closure_vars = getattr(check, "__closure__", None) or ()
            for cell in closure_vars:
                if isinstance(cell.cell_contents, dict) and cell.cell_contents.get("manage_guild"):
                    has_manage_guild = True
        assert has_manage_guild, f"{cmd.qualified_name} missing manage_guild check"

        # Check cooldown bucket: BucketType.guild
        cd = cmd._buckets._cooldown
        assert cd is not None, f"{cmd.qualified_name} missing cooldown"
        assert cmd._buckets.type == commands.BucketType.guild, f"{cmd.qualified_name} cooldown not BucketType.guild"

        # Check help_meta metadata
        meta = get_help_meta(cmd)
        assert meta is not None, f"{cmd.qualified_name} missing help_meta"
        usage = meta.get("usage", "")
        assert usage.strip("`").startswith("."), f"{cmd.qualified_name} usage must start with '.'"
        assert meta.get("section") == "Utility"
        assert meta.get("perm_tier") == "admin"
        desc = meta.get("desc", "")
        assert len(desc) <= 100, f"{cmd.qualified_name} desc too long ({len(desc)} chars)"
        assert desc == desc.lower(), f"{cmd.qualified_name} desc must be lowercase"


@pytest.mark.asyncio
async def test_owned_layout_view_invoker_check():
    view = OwnedLayoutView(author_id=12345)

    # Invoker interaction
    interaction_owner = MagicMock()
    interaction_owner.user.id = 12345
    assert await view.interaction_check(interaction_owner) is True

    # Non-invoker interaction
    interaction_other = MagicMock()
    interaction_other.user.id = 99999
    interaction_other.response.send_message = AsyncMock()

    assert await view.interaction_check(interaction_other) is False
    interaction_other.response.send_message.assert_awaited_once_with("-# not yours", ephemeral=True)


def test_bump_config_view_limits():
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
    cog = Bumps(bot)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 123456
    guild.me = None
    guild.get_channel.return_value = None
    guild.get_role.return_value = None

    cfg = get_default_config()
    view = BumpConfigView(author_id=123, cog=cog, guild=guild, cfg=cfg)

    # Component count limit guard <= 40
    assert view.total_children_count <= 40
    # Content length limit guard <= 4000
    assert view.content_length() <= 4000
    # check_limits does not raise
    check_limits(view)
