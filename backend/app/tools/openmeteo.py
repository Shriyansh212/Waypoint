from collections import defaultdict
from datetime import date, timedelta

import httpx

from app.config import Settings
from app.models.climate import ClimateSummary, DayForecast, Forecast, MonthStats
from app.tools._http import client_scope, now, request_json, resolve_settings

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
YEARS = 10
RAINY_DAY_MM = 1.0

# "Best months" heuristic: lowest discomfort penalty wins, three months returned.
# Tune these once we see results for the target cities.
HOT_ABOVE_C, HOT_WEIGHT = 30.0, 2.0
COLD_BELOW_C, COLD_WEIGHT = 18.0, 1.0
RAINY_DAY_WEIGHT = 0.5
BEST_MONTH_COUNT = 3


ARCHIVE_TIMEOUT_S = 30.0  # ten years of daily values: the default 10 s is too short for it


def for_month(summary: ClimateSummary, month: int) -> ClimateSummary:
    """The same climate summary with `month` as the chosen month (the cache holds all twelve)."""
    chosen = summary.monthly[month - 1]
    return summary.model_copy(
        update={
            "month": month,
            "avg_max_c": chosen.avg_max_c,
            "avg_min_c": chosen.avg_min_c,
            "avg_rain_mm": chosen.avg_rain_mm,
            "rainy_days": chosen.rainy_days,
        }
    )


async def climate(
    lat: float,
    lon: float,
    month: int,
    *,
    today: date | None = None,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> ClimateSummary:
    """Average max/min temperature and rain for `month` over the last 10 complete years.

    Uses whole calendar years (the archive lags a few days behind), so the window is
    stable. Also returns all twelve months and the best months to visit.
    """
    if not 1 <= month <= 12:
        raise ValueError("month must be between 1 and 12")
    last_year = (today or date.today()).year - 1
    first_year = last_year - YEARS + 1
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            ARCHIVE_URL,
            label="open-meteo archive",
            timeout=ARCHIVE_TIMEOUT_S,
            params={
                "latitude": lat,
                "longitude": lon,
                "start_date": f"{first_year}-01-01",
                "end_date": f"{last_year}-12-31",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "auto",
            },
        )
    monthly = _monthly_stats(data["daily"])
    chosen = monthly[month - 1]
    return ClimateSummary(
        lat=lat,
        lon=lon,
        month=month,
        avg_max_c=chosen.avg_max_c,
        avg_min_c=chosen.avg_min_c,
        avg_rain_mm=chosen.avg_rain_mm,
        rainy_days=chosen.rainy_days,
        best_months=best_months(monthly),
        monthly=monthly,
        years=(first_year, last_year),
        fetched_at=now(),
    )


def _monthly_stats(daily: dict) -> list[MonthStats]:
    maxes, mins = defaultdict(list), defaultdict(list)
    rain_by_year_month: dict[tuple[int, int], float] = defaultdict(float)
    rainy_by_year_month: dict[tuple[int, int], int] = defaultdict(int)

    for day, tmax, tmin, rain in zip(
        daily["time"],
        daily["temperature_2m_max"],
        daily["temperature_2m_min"],
        daily["precipitation_sum"],
        strict=True,
    ):
        year, month = int(day[:4]), int(day[5:7])
        if tmax is not None:
            maxes[month].append(tmax)
        if tmin is not None:
            mins[month].append(tmin)
        if rain is not None:
            rain_by_year_month[(year, month)] += rain
            rainy_by_year_month[(year, month)] += rain >= RAINY_DAY_MM

    stats = []
    for month in range(1, 13):
        keys = [k for k in rain_by_year_month if k[1] == month]
        if not maxes[month] or not mins[month] or not keys:
            raise ValueError(f"archive response has no data for month {month}")
        stats.append(
            MonthStats(
                month=month,
                avg_max_c=_mean(maxes[month]),
                avg_min_c=_mean(mins[month]),
                avg_rain_mm=_mean([rain_by_year_month[k] for k in keys]),
                rainy_days=_mean([rainy_by_year_month[k] for k in keys]),
            )
        )
    return stats


def best_months(monthly: list[MonthStats]) -> list[int]:
    def penalty(m: MonthStats) -> float:
        return (
            HOT_WEIGHT * max(0.0, m.avg_max_c - HOT_ABOVE_C)
            + COLD_WEIGHT * max(0.0, COLD_BELOW_C - m.avg_max_c)
            + RAINY_DAY_WEIGHT * m.rainy_days
        )

    ranked = sorted(monthly, key=lambda m: (penalty(m), m.month))
    return sorted(m.month for m in ranked[:BEST_MONTH_COUNT])


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
FORECAST_HORIZON_DAYS = 16  # Open-Meteo's forecast covers today plus the next 15 days


async def forecast(
    lat: float,
    lon: float,
    start: date,
    end: date,
    *,
    today: date | None = None,
    client: httpx.AsyncClient | None = None,
    settings: Settings | None = None,
) -> Forecast:
    """Daily forecast for start..end, clipped to what Open-Meteo can forecast.

    Raises ValueError when none of the dates fall inside the horizon; callers should use the
    climate summary then.
    """
    today = today or date.today()
    last_forecastable = today + timedelta(days=FORECAST_HORIZON_DAYS - 1)
    start, end = max(start, today), min(end, last_forecastable)
    if start > end:
        raise ValueError("no requested date is inside the forecast horizon")
    settings = resolve_settings(settings)
    async with client_scope(client, settings) as http:
        data = await request_json(
            http,
            "GET",
            FORECAST_URL,
            label="open-meteo forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "daily": (
                    "temperature_2m_max,temperature_2m_min,precipitation_sum,"
                    "precipitation_probability_max"
                ),
                "hourly": "precipitation_probability",
                "timezone": "auto",
            },
        )
    daily = data["daily"]
    hourly: dict[str, list[int | None]] = {}
    block = data.get("hourly") or {}
    for stamp, pct in zip(
        block.get("time") or [], block.get("precipitation_probability") or [], strict=False
    ):
        hourly.setdefault(stamp[:10], []).append(pct)  # "2026-12-09T14:00" -> the date
    chance = daily.get("precipitation_probability_max") or [None] * len(daily["time"])
    return Forecast(
        lat=lat,
        lon=lon,
        days=[
            DayForecast(
                date=d,
                max_c=hi,
                min_c=lo,
                rain_mm=rain,
                rain_chance_pct=pct,
                hourly_rain_pct=hourly.get(d, []) if len(hourly.get(d, [])) == 24 else [],
            )
            for d, hi, lo, rain, pct in zip(
                daily["time"],
                daily["temperature_2m_max"],
                daily["temperature_2m_min"],
                daily["precipitation_sum"],
                chance,
                strict=True,
            )
        ],
        fetched_at=now(),
    )
