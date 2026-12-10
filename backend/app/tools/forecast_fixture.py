"""A canned forecast for staging deploys (FORECAST_FIXTURE=rain), so the rain-swap flow can be
seen without waiting for real rain. Every day is wet from 08:00 to 19:00. Never enable it on
the production deployment: travellers would be shown weather that is not real."""

from datetime import UTC, date, datetime, timedelta

from app.models.climate import DayForecast, Forecast

WET_HOURS = range(8, 20)


def rain_forecast(lat: float, lon: float, start: date, end: date) -> Forecast:
    days = []
    for n in range((end - start).days + 1):
        day = start + timedelta(days=n)
        days.append(
            DayForecast(
                date=day.isoformat(),
                max_c=21.0,
                min_c=14.0,
                rain_mm=14.0,
                rain_chance_pct=92,
                hourly_rain_pct=[90 if h in WET_HOURS else 10 for h in range(24)],
            )
        )
    return Forecast(lat=lat, lon=lon, days=days, fetched_at=datetime.now(UTC))
