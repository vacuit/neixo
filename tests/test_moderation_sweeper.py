import time
from cogs.warns import parse_duration, format_duration

def test_parse_duration():
    assert parse_duration("10s") == 10
    assert parse_duration("5m") == 300
    assert parse_duration("2h") == 7200
    assert parse_duration("1d") == 86400
    assert parse_duration("7d") == 604800
    assert parse_duration("1h30m") == 5400
    assert parse_duration("invalid") is None
    assert parse_duration("") is None
    assert parse_duration("-5m") is None

def test_format_duration():
    assert format_duration(30) == "30s"
    assert format_duration(300) == "5m"
    assert format_duration(7200) == "2h"
    assert format_duration(5400) == "1h 30m"
    assert format_duration(86400) == "1d"
    assert format_duration(90000) == "1d 1h"
