"""Interest -> Geoapify category mapping used by find_candidates.

Geoapify rejects unknown category names with HTTP 400, so a wrong name fails loudly.
Every name below was accepted by the live API on 2026-12-09 and returned places for
Jaipur, except where noted. Two earlier choices were replaced after probing:
`heritage` returned nothing for Jaipur (replaced by `building.historic`) and
`entertainment.nightclub` is not a valid category (replaced by `adult.nightclub`).

Coverage is per-city and OSM-dependent: re-check a new city with
`python -m scripts.fetch_city`. Each extra category is another places request (and
credits), so keep lists short.
"""

INTEREST_CATEGORIES: dict[str, list[str]] = {
    "history": ["tourism.sights", "building.historic"],
    "museums": ["entertainment.museum"],
    "art": ["entertainment.culture", "entertainment.culture.gallery"],
    "food": ["catering.restaurant", "catering.cafe"],
    "markets": ["commercial.marketplace"],
    "shopping": ["commercial.shopping_mall", "commercial.marketplace"],
    "nature": ["leisure.park", "natural"],
    "religion": ["religion.place_of_worship"],
    "nightlife": ["catering.bar", "adult.nightclub"],
    "viewpoints": ["tourism.attraction.viewpoint"],
    # Added for the chat assistant ("a beach afternoon"): Geoapify's `beach` category. Not yet
    # probed against the live API like the others; check with scripts.fetch_city first.
    "beaches": ["beach"],
}
