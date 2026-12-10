"""Group trips: which places a member's dealbreakers rule out, and which interest a place is.

Kept free of graph imports: the planning graph uses it (pick_places) as well as the group code.
"""

import re
from collections.abc import Iterable, Sequence

from app.data.interests import INTEREST_CATEGORIES
from app.models.place import Place

# ---- interests of a place -----------------------------------------------------------------


def interests_of(categories: Iterable[str]) -> set[str]:
    """Which of our interests a place's Geoapify categories belong to."""
    cats = list(categories)
    return {
        interest
        for interest, wanted in INTEREST_CATEGORIES.items()
        if any(c == w or c.startswith(w + ".") for c in cats for w in wanted)
    }


# ---- dealbreakers: hard filters -----------------------------------------------------------


def _hit(term: str, name: str, categories: Iterable[str], interests: set[str]) -> bool:
    wanted = " ".join(term.casefold().split())
    if not wanted:
        return False
    if wanted in interests:
        return True
    segments = {seg for c in categories for seg in re.split(r"[._]", c.casefold())}
    if wanted in segments:
        return True
    return re.search(rf"\b{re.escape(wanted)}\b", name.casefold()) is not None


def violates(place: Place, dealbreakers: Iterable[str], listed_as: Iterable[str] = ()) -> bool:
    """True when the place breaks any dealbreaker. A term can name an interest ("nightlife"),
    a category word ("museum", "bar") or a word in the place's name ("zoo")."""
    interests = set(listed_as) | interests_of(place.categories)
    return any(_hit(t, place.name, place.categories, interests) for t in dealbreakers)


def filter_candidates(
    places: list[Place], by_interest: dict[str, list[str]], dealbreakers: Sequence[str]
) -> tuple[list[Place], dict[str, list[str]], list[str]]:
    """The candidates that survive the dealbreakers: (places, by_interest, removed place ids)."""
    if not dealbreakers:
        return places, by_interest, []
    listed: dict[str, set[str]] = {}
    for interest, ids in by_interest.items():
        for pid in ids:
            listed.setdefault(pid, set()).add(interest)
    removed = [p.id for p in places if violates(p, dealbreakers, listed.get(p.id, ()))]
    gone = set(removed)
    return (
        [p for p in places if p.id not in gone],
        {i: [pid for pid in ids if pid not in gone] for i, ids in by_interest.items()},
        removed,
    )
