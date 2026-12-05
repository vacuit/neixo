import inspect
import pytest
from cogs.theme import ThemeCog
from cogs.misc import MiscCog
from cogs.userinfo import UserInfo
from cogs.leveling import Leveling
import utils

def test_theme_is_command_group():
    cmd = ThemeCog.theme
    assert hasattr(cmd, "commands") or hasattr(cmd, "invoke_without_command")
    assert cmd.name == "theme"

def test_status_command_exists():
    assert hasattr(MiscCog, "status")
    assert MiscCog.status.name == "status"


def test_userinfo_and_profile_alias():
    assert hasattr(UserInfo, "userinfo")
    assert "profile" in UserInfo.userinfo.aliases

def test_rank_is_read_only_structure():
    assert hasattr(Leveling, "rank")
    assert "level" in Leveling.rank.aliases

def test_manual_read_only_code_inspection():
    bad_kws = ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE")

    # 1. Rank callback & helper functions (get_user_xp, get_leaderboard)
    rank_src = inspect.getsource(Leveling.rank.callback)
    for bad_kw in bad_kws:
        assert bad_kw not in rank_src.upper()

    user_xp_src = inspect.getsource(utils.get_user_xp)
    for bad_kw in bad_kws:
        assert bad_kw not in user_xp_src.upper()
    assert "SELECT" in user_xp_src.upper()

    leaderboard_src = inspect.getsource(utils.get_leaderboard)
    for bad_kw in bad_kws:
        assert bad_kw not in leaderboard_src.upper()
    assert "SELECT" in leaderboard_src.upper()

    # 2. Userinfo callback & helper functions
    userinfo_src = inspect.getsource(UserInfo.userinfo.callback)
    for bad_kw in bad_kws:
        assert bad_kw not in userinfo_src.upper()

    from cogs.warns import _load_warns
    load_warns_src = inspect.getsource(_load_warns)
    for bad_kw in bad_kws:
        assert bad_kw not in load_warns_src.upper()
