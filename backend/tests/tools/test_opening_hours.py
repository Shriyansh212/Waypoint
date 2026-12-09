from datetime import time

import pytest

from app.models.place import HoursParseStatus
from app.tools.opening_hours import parse_opening_hours


def windows(raw: str):
    parsed = parse_opening_hours(raw)
    assert parsed.status is HoursParseStatus.PARSED, raw
    return [
        (w.weekday, w.open.strftime("%H:%M"), w.close.strftime("%H:%M"), w.close_next_day)
        for w in parsed.hours.windows
    ]


def test_every_day_one_range():
    assert windows("Mo-Su 09:00-17:00") == [(d, "09:00", "17:00", False) for d in range(7)]


def test_split_ranges_several_rules_and_off_day():
    result = windows("Mo-Fr 09:00-12:00,14:00-18:00; Sa 10:00-14:00; Su off")
    assert result[:2] == [(0, "09:00", "12:00", False), (0, "14:00", "18:00", False)]
    assert (5, "10:00", "14:00", False) in result
    assert all(w[0] != 6 for w in result)  # Sunday closed
    assert len(result) == 5 * 2 + 1


def test_24_7_is_all_day_every_day():
    assert windows("24/7") == [(d, "00:00", "00:00", True) for d in range(7)]


def test_end_of_day_24_00_closes_at_midnight_next_day():
    assert windows("Mo 17:00-24:00") == [(0, "17:00", "00:00", True)]


def test_overnight_range_belongs_to_the_starting_day():
    assert windows("Fr-Sa 20:00-02:00") == [
        (4, "20:00", "02:00", True),
        (5, "20:00", "02:00", True),
    ]


def test_day_range_wraps_past_sunday():
    assert [w[0] for w in windows("Sa-Mo 10:00-12:00")] == [0, 5, 6]


def test_comma_separated_days():
    assert [w[0] for w in windows("Mo,We,Fr 10:00-12:00")] == [0, 2, 4]


def test_later_rule_replaces_the_days_it_names():
    result = windows("Mo-Su 09:00-17:00; Sa off")
    assert [w[0] for w in result] == [0, 1, 2, 3, 4, 6]
    assert windows("Mo-Fr 09:00-17:00; We 10:00-12:00").count((2, "10:00", "12:00", False)) == 1
    assert (2, "09:00", "17:00", False) not in windows("Mo-Fr 09:00-17:00; We 10:00-12:00")


def test_time_range_without_day_selector_applies_to_all_days():
    assert len(windows("09:00-17:00")) == 7


def test_tolerates_spacing_dashes_case_and_single_digit_hours():
    expected = [(d, "09:00", "17:00", False) for d in range(5)]
    assert windows("Mo - Fr 09:00 – 17:00") == expected
    assert windows("mo-fr 9:00-17:00") == expected
    assert windows("Mo-Fr 09:00-17:00;") == expected  # trailing separator


def test_public_holiday_off_is_recorded_as_a_caveat():
    parsed = parse_opening_hours("Mo-Sa 09:00-18:00; PH off")
    assert parsed.status is HoursParseStatus.PARSED
    assert parsed.hours.ph_off is True
    assert len(parsed.hours.windows) == 6


def test_plain_off_is_parsed_and_always_closed():
    parsed = parse_opening_hours("off")
    assert parsed.status is HoursParseStatus.PARSED
    assert parsed.hours.windows == []


def test_window_times_are_time_objects():
    parsed = parse_opening_hours("Mo 09:30-17:45")
    assert parsed.hours.windows[0].open == time(9, 30)
    assert parsed.hours.windows[0].close == time(17, 45)


@pytest.mark.parametrize(
    "raw",
    [
        "Jan-Mar Mo-Su 09:00-17:00",  # months
        "Mo-Su sunrise-sunset",
        "Mo-Fr 09:00+",  # open ended
        "Su[1] 10:00-12:00",  # nth weekday
        '"by appointment"',
        "Mo-Fr 09:00-17:00 || open",
        "Mo-Fr 09:00-17:00; PH 10:00-12:00",  # PH with times
        "Mo-Fr 09:00-17:00; SH off",
        "Mo-Fr 25:00-26:00",
        "Mo-Fr 09:60-17:00",
        "Mo-Su 09:00-09:00",
        "Xx 09:00-17:00",
        "week 1-4 Mo-Su 09:00-17:00",
        "2024 Mo-Su 09:00-17:00",
        "gibberish",
    ],
)
def test_unsupported_forms_are_marked_unparsed(raw):
    parsed = parse_opening_hours(raw)
    assert parsed.status is HoursParseStatus.UNPARSED
    assert parsed.hours is None


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_missing(raw):
    parsed = parse_opening_hours(raw)
    assert parsed.status is HoursParseStatus.MISSING
    assert parsed.hours is None
