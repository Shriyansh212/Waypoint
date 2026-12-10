"""Rupees for the traveller; dollars inside.

The planner's cost estimates, the budget the API takes and the saved demo trips are all in US
dollars. Everything a person reads is shown in rupees, converted at one fixed rate: the amounts
are rough estimates, so a live exchange rate would only add false precision.

Keep INR_PER_USD equal to frontend/src/lib/currency.js (a test checks it).
"""

INR_PER_USD = 88.0


def usd_to_inr(usd: float) -> float:
    return usd * INR_PER_USD


def round_estimate_inr(usd: float) -> int:
    """A cost estimate in whole rupees, rounded the way the page rounds it (to 5 below ₹100,
    to 10 above), so what the chat or the PDF says matches what the screen shows."""
    inr = usd_to_inr(usd)
    step = 5 if inr < 100 else 10
    return max(step, round(inr / step) * step)


def group_indian(n: int) -> str:
    """1234567 -> "12,34,567" (lakh/crore grouping)."""
    digits = str(abs(n))
    if len(digits) <= 3:
        out = digits
    else:
        head, tail = digits[:-3], digits[-3:]
        pairs = []
        while len(head) > 2:
            pairs.insert(0, head[-2:])
            head = head[:-2]
        if head:
            pairs.insert(0, head)
        out = ",".join([*pairs, tail])
    return f"-{out}" if n < 0 else out


def format_rupees(inr: int) -> str:
    return f"₹{group_indian(inr)}"
