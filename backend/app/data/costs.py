"""Fixed per-category fallbacks for visit cost and duration.

Used when the picker gives no cost, and for must-dos that code adds itself. Costs are rough
ESTIMATES in USD per person, not prices; they exist so a budget check always has a number.
Matching is by the longest category prefix, so "tourism.sights.fort" falls under
"tourism.sights".
"""

from app.models.place import Place

# category prefix -> (estimated cost USD per person, typical visit minutes)
CATEGORY_DEFAULTS: dict[str, tuple[float, int]] = {
    "tourism.sights": (8.0, 90),
    "tourism.attraction.viewpoint": (0.0, 30),
    "building.historic": (4.0, 60),
    "entertainment.museum": (10.0, 90),
    "entertainment.culture": (8.0, 75),
    "catering.restaurant": (18.0, 75),
    "catering.cafe": (6.0, 45),
    "catering.bar": (14.0, 90),
    "adult.nightclub": (18.0, 120),
    "commercial.marketplace": (0.0, 60),
    "commercial.shopping_mall": (0.0, 75),
    "leisure.park": (0.0, 60),
    "natural": (0.0, 75),
    "religion": (0.0, 45),
}
FALLBACK_DEFAULT = (5.0, 60)


def _match(place: Place) -> tuple[float, int]:
    best = ""
    for category in place.categories:
        for prefix in CATEGORY_DEFAULTS:
            if category.startswith(prefix) and len(prefix) > len(best):
                best = prefix
    return CATEGORY_DEFAULTS.get(best, FALLBACK_DEFAULT)


def default_cost(place: Place) -> float:
    return _match(place)[0]


def default_duration(place: Place) -> int:
    return _match(place)[1]
