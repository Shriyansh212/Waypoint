"""Group trips: merge what members asked for, filter, score fairness and set up votes.

All of it is plain code. The picker (an LLM) is only shown the merged result, and everything it
says about whom a stop serves is checked against the members we know.
"""

from collections.abc import Iterable, Sequence
from typing import Protocol

from app.graph.guards import resolve_must_dos
from app.models.group import (
    Ballot,
    GroupContext,
    InterestShare,
    Member,
    MemberFairness,
    MemberRef,
    MustDo,
    MustDoShare,
    Option,
)
from app.models.place import Place
from app.planning.models import DayPlan
from app.services.group_filter import filter_candidates, interests_of, violates  # noqa: F401

MAX_INTERESTS = 5  # every interest is another Geoapify search, so the merged list is short
MAX_BALLOTS = 3
MAX_ALTERNATIVES = 2  # plus the stop that is in the plan: 2 or 3 options per ballot


# ---- merging ----------------------------------------------------------------------------


def merge_profiles(members: Sequence[Member]) -> GroupContext | None:
    """One profile for the whole group, or None if nobody has submitted yet.

    - budget: the lowest member maximum (per person), so nobody is priced out;
    - interests: weights added up across members, highest first, dealbreaker topics removed;
    - dealbreakers: everyone's, as hard filters;
    - must-dos: everyone's, remembering who asked for each (the same place from two members
      is one must-do with two owners).
    """
    ready = [m for m in members if m.profile is not None]
    if not ready:
        return None

    weights: dict[str, int] = {}
    for m in ready:
        assert m.profile
        for interest, weight in m.profile.interests.items():
            weights[interest] = weights.get(interest, 0) + weight

    dealbreakers: dict[str, str] = {}
    must: dict[str, MustDo] = {}
    for m in ready:
        assert m.profile
        for term in m.profile.dealbreakers:
            dealbreakers.setdefault(term.casefold(), term)
        for name in m.profile.must_dos:
            entry = must.setdefault(name.casefold(), MustDo(name=name, members=[]))
            if m.id not in entry.members:
                entry.members.append(m.id)

    banned = set(dealbreakers)
    ranked = sorted((i for i in weights if i not in banned), key=lambda i: (-weights[i], i))[
        :MAX_INTERESTS
    ]
    ceilings = [
        m.profile.budget_max for m in ready if m.profile and m.profile.budget_max is not None
    ]
    return GroupContext(
        members=[
            MemberRef(id=m.id, name=m.name, interests=dict(m.profile.interests))  # type: ignore[union-attr]
            for m in ready
        ],
        interest_weights={i: weights[i] for i in ranked},
        must_dos=list(must.values()),
        dealbreakers=list(dealbreakers.values()),
        budget_per_person=min(ceilings) if ceilings else None,
    )


# ---- fairness -----------------------------------------------------------------------------


class _Entry(Protocol):
    place_id: str
    serves: list[str]


class _PlaceLike(Protocol):
    id: str
    name: str
    categories: list[str]


def _pct(part: float, whole: float) -> int | None:
    return round(100 * part / whole) if whole else None


def fairness(
    members: Sequence[Member],
    days: Sequence[DayPlan],
    places: Sequence[_PlaceLike],
    shortlist: Sequence[_Entry],
) -> list[MemberFairness]:
    """For each member who submitted: how much of what they asked for is in the plan.

    Interests: the weighted share of their interests that have at least one scheduled stop.
    Must-dos: the share of their must-do places that are scheduled, matched by the same rule
    the planner used. `stops_serving` counts the stops the picker said it chose for them.
    """
    scheduled_ids = [s.place_id for d in days for s in d.stops]
    by_id = {p.id: p for p in places}
    stops = [by_id[pid] for pid in scheduled_ids if pid in by_id]
    per_interest: dict[str, int] = {}
    for p in stops:
        for interest in interests_of(p.categories):
            per_interest[interest] = per_interest.get(interest, 0) + 1
    served_by: dict[str, int] = {}
    for e in shortlist:
        if e.place_id in scheduled_ids:
            for mid in e.serves:
                served_by[mid] = served_by.get(mid, 0) + 1

    out: list[MemberFairness] = []
    for m in members:
        prof = m.profile
        if prof is None:
            continue
        interest_rows = [
            InterestShare(interest=i, weight=w, stops=per_interest.get(i, 0))
            for i, w in sorted(prof.interests.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        matched, _ = resolve_must_dos(prof.must_dos, stops)  # type: ignore[arg-type]
        must_rows = [
            MustDoShare(
                name=name,
                covered=name in matched,
                place=by_id[matched[name]].name if name in matched else None,
            )
            for name in prof.must_dos
        ]
        out.append(
            MemberFairness(
                member_id=m.id,
                name=m.name,
                interest_pct=_pct(
                    sum(r.weight for r in interest_rows if r.stops), sum(prof.interests.values())
                ),
                must_do_pct=_pct(sum(r.covered for r in must_rows), len(must_rows)),
                stops_serving=served_by.get(m.id, 0),
                interests=interest_rows,
                must_dos=must_rows,
            )
        )
    return out


# ---- voting -------------------------------------------------------------------------------


def _fit(place: Place, weights: dict[str, dict[str, int]]) -> dict[str, int]:
    """member id -> how much this place suits them (sum of the weights of matching interests)."""
    interests = interests_of(place.categories)
    scores = {mid: sum(w for i, w in own.items() if i in interests) for mid, own in weights.items()}
    return {mid: s for mid, s in scores.items() if s > 0}


def build_ballots(
    days: Sequence[DayPlan],
    shortlist: Sequence[_Entry],
    pool: Sequence[Place],
    group: GroupContext,
) -> list[Ballot]:
    """Up to three contested slots, each with the stop that is in the plan and one or two
    alternatives. A slot is contested when its stop is not a must-do and leaves some member
    out; an alternative has to suit at least one member that stop does not. `pool` should
    already have the dealbreakers applied."""
    profiles = {m.id: m.interests for m in group.members}
    if len(profiles) < 2:
        return []
    entries = {e.place_id: e for e in shortlist}
    scheduled = {s.place_id for d in days for s in d.stops}

    slots = []
    for day_no, day in enumerate(days, start=1):
        for position, stop in enumerate(day.stops, start=1):
            entry = entries.get(stop.place_id)
            if entry is None or getattr(entry, "must_do", False):
                continue
            left_out = [mid for mid in profiles if mid not in entry.serves]
            if left_out:
                slots.append((len(entry.serves), getattr(entry, "priority", 3), day_no, position))
    slots.sort()

    ballots: list[Ballot] = []
    taken: set[str] = set()
    for _, _, day_no, position in slots:
        if len(ballots) >= MAX_BALLOTS:
            break
        stop = days[day_no - 1].stops[position - 1]
        entry = entries[stop.place_id]
        ranked: list[tuple[int, str, Place, dict[str, int]]] = []
        for place in pool:
            if place.id in scheduled or place.id in taken or not place.name.strip():
                continue
            fit = _fit(place, profiles)
            gain = sum(s for mid, s in fit.items() if mid not in entry.serves)
            if gain > 0:
                ranked.append((-gain, place.name, place, fit))
        ranked.sort(key=lambda r: (r[0], r[1]))
        picked: list[tuple[Place, dict[str, int]]] = []
        favoured: set[str] = set()
        for _, _, place, fit in ranked:  # first pass: favour different members
            lead = max(fit, key=lambda mid: (fit[mid], mid))
            if lead not in favoured and len(picked) < MAX_ALTERNATIVES:
                picked.append((place, fit))
                favoured.add(lead)
        for _, _, place, fit in ranked:  # second pass: fill up with the next best
            if len(picked) >= MAX_ALTERNATIVES:
                break
            if all(p.id != place.id for p, _ in picked):
                picked.append((place, fit))
        if not picked:
            continue
        taken.update(p.id for p, _ in picked)
        options = [
            Option(
                place_id=entry.place_id,
                name=getattr(entry, "name", ""),
                serves=list(entry.serves),
                current=True,
            )
        ] + [Option(place_id=p.id, name=p.name, serves=sorted(fit)) for p, fit in picked]
        ballots.append(
            Ballot(
                id=f"b{len(ballots) + 1}",
                day=day_no,
                position=position,
                start=f"{stop.start:%H:%M}",
                duration_min=getattr(entry, "duration_min", 60),
                options=options,
            )
        )
    return ballots


def winner_of(ballot: Ballot, voters: Iterable[str]) -> str:
    """Plurality among the members who vote. A tie goes to the stop already in the plan, then to
    the option listed first; no votes at all keeps the plan as it is."""
    allowed = set(voters)
    counts: dict[str, int] = {o.place_id: 0 for o in ballot.options}
    for member_id, place_id in ballot.votes.items():
        if member_id in allowed and place_id in counts:
            counts[place_id] += 1
    best = max(counts.values())
    leaders = [o for o in ballot.options if counts[o.place_id] == best]
    return next((o for o in leaders if o.current), leaders[0]).place_id
