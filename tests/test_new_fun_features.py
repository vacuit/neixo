import asyncio
import os
import sqlite3
import pytest
from cogs.acromania import validate_phrase, generate_acronym
from cogs.hangman import HangmanView, WORDS


def test_acromania_phrase_validation():
    # Valid 3-letter acronym expansion
    valid, formatted = validate_phrase("BLT", "Bacon Lettuce Tomato")
    assert valid is True
    assert formatted == "Bacon Lettuce Tomato"

    # Valid case-insensitive and extra spaces
    valid, formatted = validate_phrase("NEI", "  nice   energetic   iguana  ")
    assert valid is True
    assert formatted == "Nice Energetic Iguana"

    # Wrong word count
    valid, err = validate_phrase("BLT", "Bacon Lettuce")
    assert valid is False
    assert "3 words" in err

    # Wrong starting letter
    valid, err = validate_phrase("BLT", "Bacon Apple Tomato")
    assert valid is False
    assert "must start with 'L'" in err


def test_acromania_generator():
    acro = generate_acronym(3)
    assert len(acro) == 3
    assert acro.isalpha()

    acro4 = generate_acronym(4)
    assert len(acro4) == 4


def test_hangman_logic():
    view = HangmanView(author_id=123, word="TEST", category="general")
    assert view.display_word() == "\\_ \\_ \\_ \\_"
    assert view.is_won() is False
    assert view.is_lost() is False

    # Guess correct letter
    view.guessed.add("T")
    assert "T \\_ \\_ T" == view.display_word()
    assert view.is_won() is False

    # Guess remaining letters
    view.guessed.add("E")
    view.guessed.add("S")
    assert view.is_won() is True
    assert view.is_lost() is False

    # Loss condition
    loss_view = HangmanView(author_id=123, word="CAT", category="general")
    loss_view.wrong_guesses = loss_view.max_wrong
    assert loss_view.is_lost() is True


@pytest.mark.asyncio
async def test_action_stats_sqlite(tmp_path):
    import aiosqlite
    db_file = tmp_path / "test_actions.db"
    async with aiosqlite.connect(str(db_file)) as conn:
        await conn.execute("""
            CREATE TABLE action_stats (
                action TEXT,
                sender_id INTEGER,
                receiver_id INTEGER,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (action, sender_id, receiver_id)
            )
        """)
        # A hugs B 3 times
        await conn.execute("""
            INSERT INTO action_stats (action, sender_id, receiver_id, count)
            VALUES ('hug', 101, 202, 3)
        """)
        # B hugs A 2 times
        await conn.execute("""
            INSERT INTO action_stats (action, sender_id, receiver_id, count)
            VALUES ('hug', 202, 101, 2)
        """)
        await conn.commit()

        # Check bidirectional count between 101 and 202
        async with conn.execute("""
            SELECT SUM(count) FROM action_stats
            WHERE action = 'hug' AND (
                (sender_id = 101 AND receiver_id = 202) OR
                (sender_id = 202 AND receiver_id = 101)
            )
        """) as cursor:
            row = await cursor.fetchone()
            assert row[0] == 5
