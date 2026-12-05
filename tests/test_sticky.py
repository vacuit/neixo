from cogs.sticky import STICKY_EVERY, sanitize_content, should_repost


def test_sticky_every_is_six():
    assert STICKY_EVERY == 6


def test_should_repost_every_six():
    assert should_repost(0) is False
    for n in (1, 2, 3, 4, 5, 7, 11):
        assert should_repost(n) is False
    for n in (6, 12, 18):
        assert should_repost(n) is True


def test_sanitize_mass_mentions():
    # inserts U+200B after the "@" so mentions stop pinging
    assert sanitize_content("@everyone hello @here") == "@\u200beveryone hello @\u200bhere"


def test_sanitize_truncates():
    out = sanitize_content("x" * 5000)
    assert len(out) <= 1000
