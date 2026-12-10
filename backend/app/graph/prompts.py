"""Prompt builders. Plain functions of trusted data, so they are easy to read and to test."""

from datetime import date, timedelta

from app.data.interests import INTEREST_CATEGORIES
from app.graph.guards import hours_hint
from app.graph.state import Brief, ShortlistEntry, UserRequest
from app.models.climate import ClimateSummary
from app.models.place import Place
from app.models.wiki import WikiSection
from app.planning.models import DayPlan, Dropped, DropReason, Pace, Violation, ViolationCode

PACE_GUIDE = {
    Pace.RELAXED: "relaxed: exactly 3 stops per day",
    Pace.BALANCED: "balanced: 4 to 5 stops per day",
    Pace.PACKED: "packed: 6 stops per day",
}


def parse_request_prompt(request: UserRequest) -> str:
    return f"""Extract trip preferences from the traveller's message.

Rules:
- Use only what the message says. Use null or an empty list for anything it does not state.
- Do NOT output dates; they are collected separately.
- interests: choose only from this list: {", ".join(sorted(INTEREST_CATEGORIES))}.
- pace: relaxed, balanced or packed.
- budget_usd: a total for the whole trip in US dollars, only if the message gives an amount.
  If the amount is in rupees (₹, Rs, INR, lakh), convert it at 88 rupees to the dollar.
- must_do: names of specific places the traveller insists on seeing.

Message:
\"\"\"{request.free_text}\"\"\""""


def research_prompt(
    destination: str, request: UserRequest, sections: list[tuple[str, WikiSection]]
) -> str:
    blocks = "\n\n".join(f"[{sid}] {s.path}\n{s.text}" for sid, s in sections)
    interests = ", ".join(request.interests)
    return f"""Summarise what a visitor to {destination} should know, for a traveller interested
in: {interests}.

Use ONLY the Wikivoyage excerpts below. Write a summary of at most 120 words, then up to 5
highlights. Each highlight is one sentence and cites the excerpt it came from by its id (for
example "s2"). Do not cite an id that is not listed. Do not invent facts, prices or hours.

{blocks}"""


def _weekday_list(request: UserRequest) -> str:
    assert request.start_date
    return ", ".join(
        (request.start_date + timedelta(days=i)).strftime("%a %Y-%m-%d")
        for i in range(request.n_days)
    )


def climate_line(climate: ClimateSummary | None) -> str:
    if climate is None:
        return "Weather: unknown."
    return (
        f"Typical weather that month: highs {climate.avg_max_c:.0f}C, lows "
        f"{climate.avg_min_c:.0f}C, about {climate.rainy_days:.0f} rainy days."
    )


def _money(x: float) -> str:
    return f"${x:.2f}".rstrip("0").rstrip(".")


def retry_block(
    budget: float | None,
    previous: list[ShortlistEntry],
    violations: list[Violation],
    dropped: list[Dropped],
    short_of: dict[str, str],
) -> str:
    """What the picker is told when its last shortlist failed validation.

    It sees the previous picks with their cost, priority and length (so it can choose what to
    cut), what failed, and for each failure a concrete instruction, including the numbers the
    validator worked from.
    """

    def row(e: ShortlistEntry) -> str:
        tag = "  MUST-DO" if e.must_do else ""
        return (
            f"{short_of.get(e.place_id, e.place_id)} | {e.name} | {_money(e.est_cost)} | "
            f"priority {e.priority} | {e.duration_min} min{tag}"
        )

    why_dropped = {d.place_id: d.reason for d in dropped}
    fixes: list[str] = []
    for v in violations:
        line = f"- [{v.code.value}] {v.message}"
        if v.code == ViolationCode.BUDGET and budget is not None:
            total = sum(e.est_cost for e in previous)
            fixed = sum(e.est_cost for e in previous if e.must_do)
            cuttable = sorted((e for e in previous if not e.must_do), key=lambda e: -e.est_cost)
            line += (
                f" You were {_money(total - budget)} over. Must-dos cost {_money(fixed)} of that "
                f"and cannot be cut, so remove at least {_money(total - budget)} from the rest, "
                "starting with the most expensive: "
                + ", ".join(
                    f"{short_of.get(e.place_id, e.place_id)} {_money(e.est_cost)}"
                    for e in cuttable[:5]
                )
                + ". Remove places; do not lower est_cost to make the total fit."
            )
        elif v.code == ViolationCode.MUST_DO_MISSING:
            reason = why_dropped.get(v.item)
            if reason == DropReason.NO_ROOM:
                line += " It was open but did not fit: drop two or three other stops."
        fixes.append(line)

    return (
        "\n\nYOUR PREVIOUS ATTEMPT WAS REJECTED.\n"
        "Previous picks (id | name | est cost | priority | duration):\n"
        + "\n".join(row(e) for e in previous)
        + "\nIt failed validation:\n"
        + "\n".join(fixes)
        + "\nChoose a different set that fixes every problem above, keeping the must-dos."
    )


def _group_notes(
    request: UserRequest, short_of: dict[str, str], must_do_matches: dict[str, str]
) -> list[str]:
    group = request.group
    assert group
    people = "; ".join(
        f"{m.id} ({m.name}): "
        + (", ".join(f"{i} {w}" for i, w in m.interests.items()) or "no stated interests")
        for m in group.members
    )
    notes = [
        f"GROUP TRIP for {len(group.members)} people, interests weighted 1-5 per person: {people}.",
        "Spread the picks so that EVERY member gets places they care about; do not serve only "
        "the person with the strongest weights. For each pick, put in `serves` the ids of the "
        "members (m1, m2, ...) the place is chosen for, only those it really suits.",
    ]
    if group.must_dos:
        asked = [
            f"{m.name} ({', '.join(m.members)})"
            + (f" = {short_of[must_do_matches[m.name]]}" if m.name in must_do_matches else "")
            for m in group.must_dos
        ]
        notes.append("Who asked for each must-do: " + "; ".join(asked) + ".")
    if group.dealbreakers:
        notes.append(
            "Dealbreakers (already removed from the candidates; never work around them): "
            + ", ".join(group.dealbreakers)
            + "."
        )
    return notes


def pick_prompt(
    request: UserRequest,
    destination: str,
    view: list[tuple[str, Place, list[str]]],
    must_do_matches: dict[str, str],
    unmatched_must_dos: list[str],
    brief: Brief | None,
    climate: ClimateSummary | None,
    previous: list[ShortlistEntry],
    violations: list[Violation],
    stops_range: tuple[int, int],
    dropped: list[Dropped] | None = None,
) -> str:
    assert request.pace
    lo, hi = stops_range
    n = request.n_days
    short_of = {place.id: short for short, place, _ in view}
    lines = [
        f"{short} | {place.name} | {', '.join(interests) or 'other'} | {hours_hint(place)}"
        for short, place, interests in view
    ]

    notes = []
    if request.budget:
        notes.append(
            f"Budget: about ${request.budget:.0f} in total for {request.travellers} traveller(s). "
            "Costs you give are ESTIMATES."
        )
    if must_do_matches:
        listed = ", ".join(f"{short_of[pid]} ({name})" for name, pid in must_do_matches.items())
        notes.append(f"MUST-DO places (include every one): {listed}.")
    if unmatched_must_dos:
        notes.append(
            f"Must-dos with no matching candidate (ignore): {', '.join(unmatched_must_dos)}."
        )
    if request.group:
        notes.extend(_group_notes(request, short_of, must_do_matches))
    if brief:
        notes.append("Local brief: " + brief.summary)

    retry = ""
    if violations:
        retry = retry_block(request.budget, previous, violations, dropped or [], short_of)

    return f"""You are choosing which places to visit on a {n}-day trip to {destination}.
Dates: {_weekday_list(request)}
Interests: {", ".join(request.interests)}
Pace: {PACE_GUIDE[request.pace]}.
Choose {lo * n} to {hi * n} places in total ({lo} to {hi} per day).
{climate_line(climate)}
{chr(10).join(notes)}

Pick ONLY from the candidates below, referring to them by their id (p01, p02, ...).
Prefer places with verified opening hours, and avoid places whose open days do not fit the trip
dates. Group places that are close together; do not worry about the exact order or times,
which are decided later. For each pick give duration_min (a realistic visit length in
minutes), priority (1 = nice to have, 5 = essential), est_cost (your ESTIMATE in USD for the
whole party, 0 if free, null if unsure) and a one-line reason.

Candidates (id | name | interests | hours):
{chr(10).join(lines)}{retry}"""


def write_prompt(
    destination: str,
    plan: list[DayPlan],
    shortlist: list[ShortlistEntry],
    climate: ClimateSummary | None,
    start: date,
) -> str:
    by_id = {e.place_id: e for e in shortlist}
    days = []
    for d in plan:
        stops = "\n".join(
            f"  - id={s.place_id} | {by_id[s.place_id].name} | {by_id[s.place_id].reason}"
            for s in d.stops
            if s.place_id in by_id
        )
        days.append(f"id=day:{d.date.isoformat()} ({d.date:%A})\n{stops or '  (no stops)'}")
    return f"""Write short, friendly copy for a {len(plan)}-day trip to {destination}.
{climate_line(climate)}

The itinerary below is final. Write text ONLY. Do not add, remove or reorder places, and do
not state any times, opening hours or prices.

For every day id, write a 1-2 sentence intro. For up to 6 places, write a one-sentence tip.
Give a packing list of 6 to 12 short items suited to the weather. Refer to days and places
only by the ids shown.

{chr(10).join(days)}"""
