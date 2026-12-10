"""Deterministic checks between the LLM nodes and the state.

The rule everywhere: a model may choose among things we show it, and write words. It may not
introduce a place, an id, a time or a number we did not validate. Each function here takes the
model's output plus the trusted data and returns only what survived.
"""

import difflib
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.data.costs import default_cost, default_duration
from app.graph.schemas import BriefDraft, PickDraft, WriterDraft
from app.graph.state import (
    Brief,
    BriefHighlight,
    ShortlistEntry,
    TripCopy,
    WikiLink,
)
from app.models.group import MemberRef
from app.models.place import HoursConfidence, Place
from app.models.wiki import WikiSection
from app.planning.models import DayPlan, Dropped, DropReason, Violation, ViolationCode

MAX_CANDIDATES_IN_PROMPT = 80
MIN_DURATION_MIN, MAX_DURATION_MIN = 20, 300
MAX_SHORTLIST = 58  # hotel + 58 places = 59 points, the largest ORS matrix on the free tier
MAX_REASON_CHARS = 200
MAX_TEXT_CHARS = 600
MAX_PACKING_ITEMS = 15
MAX_PACKING_CHARS = 80
MUST_DO_MATCH_THRESHOLD = 0.85

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# ---- candidates shown to the picker ---------------------------------------


def candidate_view(
    places: list[Place], by_interest: dict[str, list[str]], first: Iterable[str] = ()
) -> list[tuple[str, Place, list[str]]]:
    """(short id, place, matching interests) for at most 80 candidates.

    Short ids "p01".."p80" are local to the pick prompt; they keep the prompt small and make
    it impossible for the model to emit a real id we did not show it. Interests are
    interleaved round-robin so a long list for one interest cannot crowd out the others.
    Ids in `first` (the traveller's must-dos) always lead, so the 80 cap cannot hide them.
    """
    known = {p.id: p for p in places if p.name.strip()}
    matched: dict[str, list[str]] = {}
    for interest, ids in by_interest.items():
        for pid in ids:
            matched.setdefault(pid, []).append(interest)

    order: list[str] = [pid for pid in first if pid in known]
    seen: set[str] = set(order)
    lists = [ids for ids in by_interest.values()]
    for rank in range(max((len(ids) for ids in lists), default=0)):
        for ids in lists:
            if rank < len(ids) and ids[rank] in known and ids[rank] not in seen:
                seen.add(ids[rank])
                order.append(ids[rank])
    for pid in known:  # anything not attached to an interest, in first-seen order
        if pid not in seen:
            order.append(pid)

    return [
        (f"p{n:02d}", known[pid], matched.get(pid, []))
        for n, pid in enumerate(order[:MAX_CANDIDATES_IN_PROMPT], start=1)
    ]


def hours_hint(place: Place) -> str:
    if place.hours_confidence != HoursConfidence.VERIFIED or place.opening_hours is None:
        return "hours unverified"
    days = sorted({w.weekday for w in place.opening_hours.windows})
    if len(days) == 7:
        return "verified hours, open daily"
    if not days:
        return "verified hours, always closed"
    return "verified hours, open " + ",".join(_WEEKDAYS[d] for d in days)


# ---- must-dos ---------------------------------------------------------------------------


def resolve_must_dos(names: list[str], places: list[Place]) -> tuple[dict[str, str], list[str]]:
    """Match the traveller's must-do names to candidates in code, not by asking the model.

    Returns ({name: place id}, [names with no match]). A name matches a place when one
    contains the other (at least 4 characters) or the two are very similar.
    """
    matches: dict[str, str] = {}
    unmatched: list[str] = []
    for name in names:
        wanted = " ".join(name.casefold().split())
        best_id, best_score = None, 0.0
        for place in places:
            have = " ".join(place.name.casefold().split())
            if wanted == have:
                score = 1.0
            elif min(len(wanted), len(have)) >= 4 and (wanted in have or have in wanted):
                score = 0.9
            else:
                score = difflib.SequenceMatcher(None, wanted, have).ratio()
            if score > best_score:
                best_id, best_score = place.id, score
        if best_id is not None and best_score >= MUST_DO_MATCH_THRESHOLD:
            matches[name] = best_id
        else:
            unmatched.append(name)
    return matches, unmatched


# ---- pick_places ----------------------------------------------------------


@dataclass
class PickResult:
    entries: list[ShortlistEntry]
    rejected_ids: list[str] = field(default_factory=list)  # ids the model made up
    forced_must_dos: list[str] = field(default_factory=list)  # added by code
    trimmed: list[str] = field(default_factory=list)  # removed to respect the pace maximum
    serves_filled: list[str] = field(default_factory=list)  # group: stops whose members code chose


def _clean_cost(value: float | None, place: Place) -> tuple[float, str]:
    if value is None or not math.isfinite(value) or value < 0:
        return default_cost(place), "category_default"
    return round(value, 2), "llm"


def accept_picks(
    draft: PickDraft,
    view: list[tuple[str, Place, list[str]]],
    must_do_ids: Iterable[str],
    max_total: int,
    travellers: int = 1,
    members: Sequence[MemberRef] = (),
    must_do_owners: dict[str, list[str]] | None = None,
) -> PickResult:
    """Turn the model's picks into shortlist entries, keeping only what we can vouch for.

    Must-dos are costed from the category table, never from the model's guess: they cannot be
    dropped, so a noisy price (the same fort came back at $2, $8 and $14) would decide whether
    a feasible trip passes the budget check. Table costs are per person, hence `travellers`.
    """
    by_short = {short: place for short, place, _ in view}
    must_ids = set(must_do_ids)
    result = PickResult(entries=[])
    seen: set[str] = set()
    interests_of_place = {place.id: found for _, place, found in view}
    owners = must_do_owners or {}

    def serves_for(place: Place, claimed: Sequence[str]) -> tuple[list[str], bool]:
        """Group trips: the members a stop is for. Only known ids survive; whoever asked for a
        must-do is always included; when the model named nobody, members whose interests
        match are used instead (and the caller is told)."""
        if not members:
            return [], False
        known = {m.id for m in members}
        chosen = [m for m in dict.fromkeys(claimed) if m in known]
        chosen += [m for m in owners.get(place.id, []) if m in known and m not in chosen]
        derived = False
        if not chosen:
            found = set(interests_of_place.get(place.id, []))
            chosen = [m.id for m in members if found & set(m.interests)]
            derived = True
        return chosen, derived

    for pick in draft.picks:
        place = by_short.get(pick.id.strip().lower())
        if place is None:
            result.rejected_ids.append(pick.id)
            continue
        if place.id in seen:
            continue
        seen.add(place.id)
        if place.id in must_ids:
            cost, source = default_cost(place) * travellers, "category_default"
        else:
            cost, source = _clean_cost(pick.est_cost, place)
        serves, derived = serves_for(place, pick.serves)
        if derived:
            result.serves_filled.append(place.id)
        result.entries.append(
            ShortlistEntry(
                place_id=place.id,
                name=place.name,
                duration_min=min(max(pick.duration_min, MIN_DURATION_MIN), MAX_DURATION_MIN),
                priority=min(max(pick.priority, 1), 5),
                est_cost=cost,
                cost_source=source,  # type: ignore[arg-type]
                reason=" ".join(pick.reason.split())[:MAX_REASON_CHARS],
                must_do=place.id in must_ids,
                serves=serves,
            )
        )

    # A must-do the model left out is added back by code: the traveller asked for it.
    by_id = {place.id: place for _, place, _ in view}
    for pid in must_ids - seen:
        place = by_id.get(pid)
        if place is None:
            continue
        result.forced_must_dos.append(pid)
        result.entries.append(
            ShortlistEntry(
                place_id=pid,
                name=place.name,
                duration_min=default_duration(place),
                priority=5,
                est_cost=default_cost(place) * travellers,
                cost_source="category_default",
                reason="Requested by the traveller.",
                must_do=True,
                serves=serves_for(place, [])[0],
            )
        )

    # Pace maximum: drop the lowest priority first, latest-listed first on ties. Must-dos
    # are never trimmed.
    while len(result.entries) > max_total:
        victims = [e for e in result.entries if not e.must_do]
        if not victims:
            break
        victim = min(
            reversed(victims), key=lambda e: e.priority
        )  # reversed: on a tie the later entry goes
        result.entries.remove(victim)
        result.trimmed.append(victim.place_id)
    return result


# ---- research -------------------------------------------------------------


def build_brief(draft: BriefDraft, sections: list[tuple[str, WikiSection]]) -> Brief:
    """Attach real links to the summary. A highlight citing an unknown section is dropped."""
    by_id = {sid: s for sid, s in sections}
    highlights = []
    for h in draft.highlights:
        section = by_id.get(h.section_id.strip().lower())
        if section is None or not h.text.strip():
            continue
        highlights.append(
            BriefHighlight(
                text=" ".join(h.text.split())[:MAX_TEXT_CHARS],
                source=WikiLink(title=section.path, url=section.url),
            )
        )
    return Brief(
        summary=" ".join(draft.summary.split())[: MAX_TEXT_CHARS * 3],
        highlights=highlights,
        sources=[WikiLink(title=s.path, url=s.url) for _, s in sections],
    )


# ---- retry ----------------------------------------------------------------


def must_do_cost(shortlist: list[ShortlistEntry]) -> float:
    return sum(e.est_cost for e in shortlist if e.must_do)


def retry_can_help(
    violations: list[Violation],
    shortlist: list[ShortlistEntry],
    dropped: list[Dropped],
    budget: float | None,
) -> bool:
    """Whether asking the picker again could clear at least one error.

    Some errors are not the picker's to fix: a must-do that costs more than the whole budget,
    or a must-do that is closed on every trip day. Retrying those only burns tokens, so the
    graph skips straight to drop_and_continue and tells the traveller.
    """
    closed_everywhere = {d.place_id for d in dropped if d.reason == DropReason.CLOSED_ALL_DAYS}
    for v in violations:
        if v.severity != "error":
            continue
        if v.code == ViolationCode.BUDGET and budget is not None:
            if must_do_cost(shortlist) <= budget:
                return True
        elif v.code == ViolationCode.MUST_DO_MISSING:
            if v.item not in closed_everywhere:
                return True
        else:
            return True
    return False


# ---- drop_and_continue ----------------------------------------------------


def select_drops(
    violations: list[Violation],
    plan: list[DayPlan],
    shortlist: list[ShortlistEntry],
    budget: float | None,
) -> set[str]:
    """Which places to drop to clear what is wrong. Must-dos are never dropped."""
    by_id = {e.place_id: e for e in shortlist}
    droppable = {e.place_id for e in shortlist if not e.must_do}
    drops: set[str] = set()

    def worst(candidates: Iterable[str]) -> str | None:
        pool = [c for c in candidates if c in droppable and c not in drops]
        # lowest priority first; among equals, the most expensive
        return min(pool, key=lambda c: (by_id[c].priority, -by_id[c].est_cost), default=None)

    for v in violations:
        if v.severity != "error":
            continue
        if v.code in (ViolationCode.CLOSED, ViolationCode.TRANSFER, ViolationCode.UNKNOWN_PLACE):
            if v.item in droppable:
                drops.add(v.item)
        elif v.code == ViolationCode.DAY_TOO_LONG:
            day = next((d for d in plan if v.day == d.date), None)
            if day and (victim := worst(s.place_id for s in day.stops)):
                drops.add(victim)
        elif v.code == ViolationCode.BUDGET and budget is not None:
            total = sum(
                by_id[s.place_id].est_cost for d in plan for s in d.stops if s.place_id in by_id
            )
            while total > budget and (victim := worst(s.place_id for d in plan for s in d.stops)):
                drops.add(victim)
                total -= by_id[victim].est_cost
    return drops


# ---- write ----------------------------------------------------------------


def merge_copy(draft: WriterDraft, plan: list[DayPlan]) -> TripCopy:
    """Keep only text addressed to a day or place that exists in the plan.

    The writer never contributes places, times or order; anything keyed by an unknown id is
    discarded, and text is length-capped.
    """
    day_ids = {f"day:{d.date.isoformat()}" for d in plan}
    place_ids = {s.place_id for d in plan for s in d.stops}

    def clean(text: str, limit: int) -> str:
        return " ".join(text.split())[:limit]

    intros = {i.id: clean(i.text, MAX_TEXT_CHARS) for i in draft.day_intros if i.id in day_ids}
    tips = {t.id: clean(t.text, MAX_TEXT_CHARS) for t in draft.tips if t.id in place_ids}
    packing = [clean(p, MAX_PACKING_CHARS) for p in draft.packing_list if p.strip()]
    return TripCopy(
        day_intros={k: v for k, v in intros.items() if v},
        place_tips={k: v for k, v in tips.items() if v},
        packing_list=packing[:MAX_PACKING_ITEMS],
    )
