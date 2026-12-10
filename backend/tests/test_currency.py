"""Rupees for the traveller, dollars inside."""

import re
from pathlib import Path

import pytest

from app.data.currency import (
    INR_PER_USD,
    format_rupees,
    group_indian,
    round_estimate_inr,
    usd_to_inr,
)

FRONTEND_CURRENCY = Path(__file__).parents[2] / "frontend" / "src" / "lib" / "currency.js"


def test_the_page_and_the_server_use_the_same_rate():
    declared = re.search(r"INR_PER_USD\s*=\s*([\d.]+)", FRONTEND_CURRENCY.read_text("utf-8"))
    assert declared and float(declared.group(1)) == INR_PER_USD


@pytest.mark.parametrize(
    ("number", "text"),
    [(0, "0"), (999, "999"), (1000, "1,000"), (12345, "12,345"), (123456, "1,23,456"),
     (1234567, "12,34,567"), (-5000, "-5,000")],
)  # fmt: skip
def test_indian_digit_grouping(number, text):
    assert group_indian(number) == text
    assert format_rupees(1500) == "₹1,500"


def test_estimates_round_like_the_page_does():
    assert usd_to_inr(10) == 880
    assert round_estimate_inr(10) == 880  # to the nearest 10 from ₹100 up
    assert round_estimate_inr(1.0) == 90  # to the nearest 5 below ₹100 (88 -> 90)
    assert round_estimate_inr(1.31) == 120  # 115.28 is past ₹100: to the nearest 10
    assert round_estimate_inr(0.01) == 5  # never rounds a real cost down to nothing
    assert round_estimate_inr(231) == 20330
