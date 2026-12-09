import httpx
import pytest

from app.tools import geocode, place_details, search_places
from app.tools.credits import CreditLedger, places_credits


@pytest.mark.parametrize(
    ("results", "credits"), [(0, 1), (1, 1), (20, 1), (21, 2), (40, 2), (41, 3), (500, 25)]
)
def test_places_requests_are_billed_per_block_of_20(results, credits):
    assert places_credits(results) == credits


def test_ledger_totals_by_endpoint_and_tags_the_trip():
    ledger = CreditLedger(trip_id="t1")
    ledger.record("geoapify.geocode", 1, text="Jaipur")
    ledger.record("geoapify.places", 2)
    ledger.record("geoapify.places", 1)
    assert ledger.total == 4
    assert ledger.by_endpoint() == {"geoapify.geocode": 1, "geoapify.places": 3}
    assert {e.trip_id for e in ledger.events} == {"t1"}


def test_tools_record_what_they_spend(run_async, make_client, settings, load_fixture):
    ledger = CreditLedger()

    def handler(request):
        path = request.url.path
        name = (
            "geocode_jaipur"
            if "geocode" in path
            else "place_details_jaipur"
            if "place-details" in path
            else "search_places_jaipur"
        )
        return httpx.Response(200, json=load_fixture(f"{name}.1.json"))

    async def go():
        async with make_client(handler) as client:
            kwargs = {"client": client, "settings": settings, "ledger": ledger}
            await geocode("Jaipur", **kwargs)
            await search_places(26.9, 75.8, ["tourism.attraction"], **kwargs)
            await place_details("geoapify:fixture-hawa-mahal", **kwargs)

    run_async(go())
    assert ledger.by_endpoint() == {
        "geoapify.geocode": 1,
        "geoapify.places": 1,
        "geoapify.place_details": 1,
    }
    places_event = next(e for e in ledger.events if e.endpoint == "geoapify.places")
    assert places_event.detail["results"] == 5
    assert places_event.detail["categories"] == ["tourism.attraction"]


def test_failed_requests_record_nothing(run_async, make_client, settings):
    from app.tools import ProviderError

    ledger = CreditLedger()

    async def go():
        async with make_client(lambda r: httpx.Response(500)) as client:
            await geocode("Jaipur", client=client, settings=settings, ledger=ledger)

    with pytest.raises(ProviderError):
        run_async(go())
    assert ledger.events == []
