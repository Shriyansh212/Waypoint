from datetime import UTC, datetime

from app.models.geo import GeocodeResult
from app.models.place import HoursConfidence, HoursParseStatus, Place
from app.services.candidates import CandidateSet
from app.tools.credits import CreditLedger
from scripts.fetch_city import (
    Row,
    format_table,
    hours_cell,
    make_row,
    most_specific_category,
    select_candidates,
)

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def place(pid, name="Place", categories=None, **kwargs):
    return Place(
        id=f"geoapify:{pid}",
        fetched_at=NOW,
        name=name,
        lat=26.9,
        lon=75.8,
        categories=categories or [],
        **kwargs,
    )


def candidate_set(by_interest, places):
    return CandidateSet(
        city=GeocodeResult(lat=0, lon=0, name="X", fetched_at=NOW),
        places=places,
        by_interest=by_interest,
        city_cache="miss",
        category_cache={},
        credits=CreditLedger(),
    )


def test_selection_takes_one_per_interest_in_turn():
    places = [place(i) for i in ["h1", "h2", "h3", "f1", "f2", "m1"]]
    result = candidate_set(
        {
            "history": ["geoapify:h1", "geoapify:h2", "geoapify:h3"],
            "food": ["geoapify:f1", "geoapify:f2"],
            "markets": ["geoapify:m1"],
        },
        places,
    )
    chosen = select_candidates(result, 5)
    assert [(p.id.split(":")[1], i) for p, i in chosen] == [
        ("h1", "history"),
        ("f1", "food"),
        ("m1", "markets"),
        ("h2", "history"),
        ("f2", "food"),
    ]


def test_selection_skips_places_already_taken_under_another_interest():
    places = [place("a"), place("b"), place("c")]
    result = candidate_set(
        {"shopping": ["geoapify:a", "geoapify:b"], "markets": ["geoapify:a", "geoapify:c"]},
        places,
    )
    ids = [p.id for p, _ in select_candidates(result, 10)]
    assert ids == ["geoapify:a", "geoapify:c", "geoapify:b"]
    assert len(ids) == len(set(ids))


def test_selection_stops_at_the_limit_and_when_candidates_run_out():
    places = [place(str(i)) for i in range(5)]
    result = candidate_set({"history": [p.id for p in places]}, places)
    assert len(select_candidates(result, 3)) == 3
    assert len(select_candidates(result, 40)) == 5


def test_logging_setup_keeps_httpx_from_logging_urls_with_api_keys(caplog):
    import logging

    from scripts.fetch_city import configure_logging

    configure_logging()
    # httpx logs "HTTP Request: GET <url>" at INFO; that URL contains the Geoapify key.
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpcore").isEnabledFor(logging.INFO)


def test_most_specific_category_prefers_the_deepest():
    assert most_specific_category(["tourism", "tourism.sights", "tourism.sights.fort"]) == (
        "tourism.sights.fort"
    )
    assert most_specific_category([]) == "-"


def test_hours_cell_shows_verified_hours_or_unverified():
    verified = place(
        "v",
        opening_hours_raw="Mo-Su 09:00-17:00",
        hours_confidence=HoursConfidence.VERIFIED,
        hours_parse_status=HoursParseStatus.PARSED,
    )
    unparsed = place("u", opening_hours_raw="Mo-Su sunrise-sunset")
    assert hours_cell(verified) == "Mo-Su 09:00-17:00"
    assert hours_cell(unparsed) == "unverified"  # raw string exists but is not verified
    assert hours_cell(place("m")) == "unverified"


def test_table_has_header_aligned_rows_and_truncates_long_cells():
    rows = [
        make_row(place("1", "Hawa Mahal", ["tourism.sights.fort"]), "yes"),
        Row("N" * 60, "c", "unverified", "1.00000, 2.00000", "no"),
    ]
    lines = format_table(rows).splitlines()
    assert lines[0].split() == ["#", "Name", "Category", "Hours", "Coordinates", "Photo"]
    assert "Hawa Mahal" in lines[2] and "tourism.sights.fort" in lines[2]
    assert "26.90000, 75.80000" in lines[2]
    assert lines[2].rstrip().endswith("yes")
    assert "N" * 30 + ".." in lines[3]  # truncated to the column width
    assert len({len(line.rstrip()) for line in lines[:2]}) == 1
