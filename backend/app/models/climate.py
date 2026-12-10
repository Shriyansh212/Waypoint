from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MonthStats(BaseModel):
    month: int = Field(ge=1, le=12)
    avg_max_c: float
    avg_min_c: float
    avg_rain_mm: float  # mean monthly total
    rainy_days: float  # mean days per month with >= 1 mm


class ClimateSummary(BaseModel):
    lat: float
    lon: float
    month: int
    avg_max_c: float
    avg_min_c: float
    avg_rain_mm: float
    rainy_days: float
    best_months: list[int]  # ascending month numbers; see openmeteo.py for the heuristic
    monthly: list[MonthStats]
    years: tuple[int, int]  # first and last year averaged
    source: Literal["open-meteo-archive"] = "open-meteo-archive"
    fetched_at: datetime


class DayForecast(BaseModel):
    date: str  # YYYY-MM-DD, local to the place
    max_c: float | None
    min_c: float | None
    rain_mm: float | None
    rain_chance_pct: int | None
    # Chance of rain for each local hour 0..23, when the provider gave it. Lets a check ask
    # "will it rain while I am at this stop" instead of "will it rain today".
    hourly_rain_pct: list[int | None] = Field(default_factory=list)


class Forecast(BaseModel):
    lat: float
    lon: float
    days: list[DayForecast]
    source: Literal["open-meteo-forecast"] = "open-meteo-forecast"
    fetched_at: datetime
