import sqlite3

from cogs.serverstats import (
    STARBOARD_SCHEMA_SQL,
    _should_ignore_star,
)


def _init(path=":memory:"):
    conn = sqlite3.connect(path)
    conn.executescript(STARBOARD_SCHEMA_SQL)
    return conn


def test_ignore_star_predicate():
    assert _should_ignore_star(reactor_id=1, author_id=1, protect=True) is True       # self-star blocked
    assert _should_ignore_star(reactor_id=2, author_id=1, protect=True) is False
    assert _should_ignore_star(reactor_id=2, author_id=1, protect=False) is False     # self-stars allowed when off
    assert _should_ignore_star(reactor_id=999, author_id=999, protect=True) is True


def test_schema_has_protect_and_board_columns():
    conn = _init()
    cfg_cols = {r[1] for r in conn.execute("PRAGMA table_info(starboard_config)")}
    assert {"channel_id", "emoji", "threshold", "protect"} <= cfg_cols
    ent_cols = {r[1] for r in conn.execute("PRAGMA table_info(starboard_entries)")}
    assert {"message_id", "board_message_id"} <= ent_cols


def test_claim_row_roundtrip():
    conn = _init()
    conn.execute(
        "INSERT OR IGNORE INTO starboard_entries (guild_id, message_id, board_message_id) VALUES (?, ?, ?)",
        (1, 100, 999),
    )
    row = conn.execute(
        "SELECT board_message_id FROM starboard_entries WHERE guild_id=? AND message_id=?",
        (1, 100),
    ).fetchone()
    assert row == (999,)
