from datetime import date, timedelta
from statistics import mean

import httpx
import pytest

from app.models.climate import MonthStats
from app.tools import climate
from app.tools.openmeteo import best_months

TODAY = date(2026, 12, 9)  # last complete year = 2025, so the window is 2016-2025


def run_climate(run_async, make_client, settings, payload, month=1, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=payload)

    async def go():
        async with make_client(handler) as client:
            return await climate(
                26.9124, 75.7873, month, today=TODAY, client=client, settings=settings
            )

    return run_async(go())


def test_recorded_jaipur_response_matches_an_independent_calculation(
    run_async, make_client, settings, load_fixture
):
    payload = load_fixture("climate_jaipur.1.json")
    seen = []
    result = run_climate(run_async, make_client, settings, payload, month=1, seen=seen)

    daily = payload["daily"]
    january = [i for i, day in enumerate(daily["time"]) if day[5:7] == "01"]
    assert result.avg_max_c == pytest.approx(mean(daily["temperature_2m_max"][i] for i in january))
    assert result.avg_min_c == pytest.approx(mean(daily["temperature_2m_min"][i] for i in january))
    january_rain = sum(daily["precipitation_sum"][i] for i in january)
    assert result.avg_rain_mm == pytest.approx(january_rain / 10)  # 10 Januaries

    params = seen[0].url.params
    assert params["start_date"] == "2016-01-01"
    assert params["end_date"] == "2025-12-31"
    assert params["latitude"] == "26.9124"
    assert result.years == (2016, 2025)
    assert result.source == "open-meteo-archive"
    assert result.fetched_at.tzinfo is not None


def test_recorded_jaipur_shape_is_plausible(run_async, make_client, settings, load_fixture):
    result = run_climate(run_async, make_client, settings, load_fixture("climate_jaipur.1.json"))
    by_month = {m.month: m for m in result.monthly}

    assert len(result.monthly) == 12
    assert by_month[5].avg_max_c > by_month[1].avg_max_c + 10  # May is far hotter than January
    assert by_month[7].avg_rain_mm > by_month[1].avg_rain_mm * 10  # monsoon
    assert len(result.best_months) == 3
    assert result.best_months == sorted(result.best_months)
    assert not {4, 5, 6, 7, 8} & set(result.best_months)  # no peak heat, no monsoon


def test_every_month_can_be_requested(run_async, make_client, settings, load_fixture):
    payload = load_fixture("climate_jaipur.1.json")
    june = run_climate(run_async, make_client, settings, payload, month=6)
    assert june.month == 6 and june.avg_max_c > 35


def test_missing_daily_values_are_skipped(run_async, make_client, settings):
    days, tmax, tmin, rain = [], [], [], []
    day = date(2025, 1, 1)
    while day.year == 2025:
        days.append(day.isoformat())
        tmax.append(20.0 + day.month)
        tmin.append(10.0 + day.month)
        rain.append(5.0 if day.day == 1 else 0.0)  # one rainy day (5 mm) a month
        day += timedelta(days=1)
    march_3, march_2 = 31 + 28 + 2, 31 + 28 + 1  # day-of-year indexes in 2025
    tmax[march_3] = None  # a gap must not drag the mean down
    rain[march_2] = None
    payload = {
        "daily": {
            "time": days,
            "temperature_2m_max": tmax,
            "temperature_2m_min": tmin,
            "precipitation_sum": rain,
        }
    }

    result = run_climate(run_async, make_client, settings, payload, month=3)
    assert result.avg_max_c == pytest.approx(23.0)
    assert result.avg_min_c == pytest.approx(13.0)
    assert result.avg_rain_mm == pytest.approx(5.0)
    assert result.rainy_days == pytest.approx(1.0)


def test_month_without_data_is_an_error(run_async, make_client, settings):
    payload = {
        "daily": {
            "time": ["2025-01-01"],
            "temperature_2m_max": [20.0],
            "temperature_2m_min": [10.0],
            "precipitation_sum": [0.0],
        }
    }
    with pytest.raises(ValueError, match="no data for month 2"):
        run_climate(run_async, make_client, settings, payload)


@pytest.mark.parametrize("month", [0, 13])
def test_month_out_of_range(run_async, settings, month):
    async def go():
        await climate(0, 0, month, settings=settings)

    with pytest.raises(ValueError):
        run_async(go())


def make_month(month, tmax, rainy_days=0.0):
    return MonthStats(
        month=month, avg_max_c=tmax, avg_min_c=tmax - 10, avg_rain_mm=0, rainy_days=rainy_days
    )


def test_best_months_penalises_heat_cold_and_rain_and_breaks_ties_by_month():
    monthly = [
        make_month(1, 12),  # cold: penalty 6
        make_month(2, 22),  # ideal: 0
        make_month(3, 25),  # ideal: 0
        make_month(4, 41),  # hot: 22
        make_month(5, 24, rainy_days=20),  # ideal temp but wet: 10
        make_month(6, 22),  # ideal: 0
        *(make_month(m, 35) for m in range(7, 13)),  # hot: 10
    ]
    assert best_months(monthly) == [2, 3, 6]  # three zero-penalty months, ascending


def test_forecast_asks_only_for_dates_inside_the_horizon(run_async, make_client, settings):
    from app.tools import forecast

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": ["2026-12-09", "2026-12-10"],
                    "temperature_2m_max": [24.0, 25.5],
                    "temperature_2m_min": [10.0, None],
                    "precipitation_sum": [0.0, 1.2],
                    "precipitation_probability_max": [3, 40],
                }
            },
        )

    async def go(start, end):
        async with make_client(handler) as client:
            return await forecast(
                26.9, 75.8, start, end, today=TODAY, client=client, settings=settings
            )

    result = run_async(go(date(2026, 12, 9), date(2026, 12, 30)))  # far end is out of range

    params = seen[0].url.params
    assert (params["start_date"], params["end_date"]) == ("2026-12-09", "2026-12-24")
    assert [d.rain_chance_pct for d in result.days] == [3, 40] and result.days[1].min_c is None
    with pytest.raises(ValueError):
        run_async(go(date(2027, 3, 1), date(2027, 3, 3)))


def test_forecast_keeps_the_hourly_rain_chance_per_day(run_async, make_client, settings):
    from app.tools import forecast

    seen = []
    hours = [f"2026-12-09T{h:02d}:00" for h in range(24)] + [
        f"2026-12-10T{h:02d}:00" for h in range(5)
    ]

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": ["2026-12-09", "2026-12-10"],
                    "temperature_2m_max": [24.0, 25.5],
                    "temperature_2m_min": [10.0, 11.0],
                    "precipitation_sum": [0.0, 1.2],
                    "precipitation_probability_max": [3, 40],
                },
                # a full first day and a cut-off second one
                "hourly": {"time": hours, "precipitation_probability": list(range(24)) + [9] * 5},
            },
        )

    async def go():
        async with make_client(handler) as client:
            return await forecast(
                26.9,
                75.8,
                date(2026, 12, 9),
                date(2026, 12, 10),
                today=TODAY,
                client=client,
                settings=settings,
            )

    result = run_async(go())
    assert seen[0].url.params["hourly"] == "precipitation_probability"
    assert result.days[0].hourly_rain_pct == list(range(24))
    assert (
        result.days[1].hourly_rain_pct == []
    )  # incomplete: not trusted, callers use the daily chance


def test_the_ten_year_archive_gets_a_longer_timeout_than_the_default(
    run_async, make_client, settings, load_fixture
):
    """Found live: the default 10 s timed out on the archive and the trip had no climate."""
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json=load_fixture("climate_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            return await climate(26.9, 75.8, 12, today=TODAY, client=client, settings=settings)

    run_async(go())
    assert seen[0]["read"] == 30.0


def test_climate_is_cached_for_the_place_and_served_for_any_month(
    run_async, make_client, settings, load_fixture, fake_db
):
    from app.graph.deps import default_tools

    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=load_fixture("climate_jaipur.1.json"))

    async def go():
        async with make_client(handler) as client:
            tools = default_tools(fake_db, settings=settings, client=client)
            first = await tools.climate(26.9124, 75.7873, 12)
            again = await tools.climate(26.9124, 75.7873, 12)
            july = await tools.climate(26.9124, 75.7873, 7)  # another month, same place
            return first, again, july

    first, again, july = run_async(go())

    assert len(calls) == 1  # one archive request served all three
    assert again == first
    assert july.month == 7 and july.avg_rain_mm > first.avg_rain_mm * 5
    assert july.monthly == first.monthly
