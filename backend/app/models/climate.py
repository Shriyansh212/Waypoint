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
