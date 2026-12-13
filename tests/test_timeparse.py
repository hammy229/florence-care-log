from datetime import datetime

from florence.timeparse import parse_duration, parse_when

NOW = datetime.fromisoformat("2026-11-23T22:40:00-06:00")


def test_vague_stays_vague():
    w = parse_when("this morning", NOW)
    assert w.precision == "part_of_day"


def test_count_is_not_a_clock_time():
    assert parse_when("2 seizures", NOW).precision == "unknown"
    assert parse_when("like 45 sec", NOW).precision == "unknown"


def test_unsaid_ampm_is_approx():
    assert parse_when("around 3", NOW).precision == "approx"
    assert parse_when("at 3:15pm", NOW).precision == "exact"


def test_durations():
    assert parse_duration("about 2 minutes")[:2] == (120, True)
    assert parse_duration("90 sec")[:2] == (90, False)
    assert parse_duration("a few minutes")[0] is None  # never turned into a number
