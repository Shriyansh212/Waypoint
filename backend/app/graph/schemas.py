"""Structured-output schemas for the LLM nodes. These are untrusted until guards.py has
checked them; nothing here ever reaches TripState directly."""

from typing import Literal

from pydantic import BaseModel, Field


class Preferences(BaseModel):
    """parse_request: free text -> structured preferences. Dates are deliberately absent."""

    destination: str | None = None
    interests: list[str] = Field(default_factory=list)
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    budget_usd: float | None = None
    must_do: list[str] = Field(default_factory=list)
    travellers: int | None = None


class BriefHighlightDraft(BaseModel):
    text: str
    section_id: str  # one of the "s1".."sN" ids shown in the prompt


class BriefDraft(BaseModel):
    summary: str
    highlights: list[BriefHighlightDraft]


class PickItem(BaseModel):
    id: str  # the prompt's short id, "p01".."p80"
    duration_min: int
    priority: int  # 1 (nice to have) .. 5 (essential)
    est_cost: float | None = None  # USD for the whole party; null if unsure
    reason: str  # one line
    serves: list[str] = Field(default_factory=list)  # group trips: member ids ("m1") it is for


class PickDraft(BaseModel):
    picks: list[PickItem]


class DayIntroDraft(BaseModel):
    id: str  # "day:YYYY-MM-DD"
    text: str


class PlaceTipDraft(BaseModel):
    id: str  # a place id from the plan
    text: str


class WriterDraft(BaseModel):
    day_intros: list[DayIntroDraft]
    tips: list[PlaceTipDraft]
    packing_list: list[str]
