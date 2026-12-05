# tests/test_dashboard_commands.py
import pytest
from utils import (
    get_disabled_cogs,
    set_cog_disabled,
    get_global_disabled_commands,
    set_global_command_disabled,
    is_command_disabled,
    get_maintenance_mode,
    set_maintenance_mode,
    get_command_stats,
    record_command_stat,
    ALIASES_FILE,
    get_aliases,
    invalidate_aliases,
    load_json,
    save_json,
)


def test_disabled_cogs_toggle():
    ext = "cogs.test_mock_cog"
    # Ensure initially disabled is False
    set_cog_disabled(ext, False)
    assert ext not in get_disabled_cogs()

    # Enable disabled state (startup disable)
    set_cog_disabled(ext, True)
    assert ext in get_disabled_cogs()

    # Re-enable
    set_cog_disabled(ext, False)
    assert ext not in get_disabled_cogs()


def test_global_disabled_commands_and_check():
    cmd = "mock_test_cmd"
    set_global_command_disabled(cmd, False)
    assert cmd not in get_global_disabled_commands()
    assert is_command_disabled(999999, cmd) is False

    # Disable globally
    set_global_command_disabled(cmd, True)
    assert cmd in get_global_disabled_commands()
    assert is_command_disabled(999999, cmd) is True
    assert is_command_disabled(0, cmd) is True
    assert is_command_disabled(999999, f"{cmd} subarg") is True

    # Re-enable
    set_global_command_disabled(cmd, False)
    assert is_command_disabled(999999, cmd) is False


def test_maintenance_mode():
    set_maintenance_mode(False)
    assert get_maintenance_mode() is False

    set_maintenance_mode(True)
    assert get_maintenance_mode() is True

    set_maintenance_mode(False)
    assert get_maintenance_mode() is False


def test_command_telemetry():
    before = get_command_stats().get("test_telemetry_cmd", 0)
    record_command_stat("test_telemetry_cmd")
    after = get_command_stats().get("test_telemetry_cmd", 0)
    assert after == before + 1


def test_custom_aliases():
    alias_name = "test_custom_alias_mock"
    target = "help"

    aliases = load_json(ALIASES_FILE) or {}
    aliases[alias_name] = target
    save_json(ALIASES_FILE, aliases)
    invalidate_aliases()

    assert get_aliases().get(alias_name) == target

    # Cleanup
    aliases.pop(alias_name, None)
    save_json(ALIASES_FILE, aliases)
    invalidate_aliases()

    assert alias_name not in get_aliases()
