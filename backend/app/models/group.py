"""Group trips (Phase 10.5): what members submit, what is merged, and what the API returns.

No imports from the planning graph: the graph imports `GroupContext` from here.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.data.interests import INTEREST_CATEGORIES
from app.models.account import Quota

MAX_MEMBERS = 12
MAX_TEXT = 80
MAX_LIST = 10

GroupStatus = Literal["collecting", "planning", "planned", "failed"]
Role = Literal["organiser", "member"]


def _clean_names(values: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for raw in values:
        text = " ".join(raw.split())[:MAX_TEXT]
        if text:
            seen.setdefault(text.casefold(), text)
    return list(seen.values())


class MemberProfile(BaseModel):
    """What one member wants. Budget is per person, in USD, for the whole trip."""

    budget_min: float | None = Field(default=None, ge=0)
    budget_max: float | None = Field(default=None, gt=0)
    interests: dict[str, int] = Field(default_factory=dict)  # interest -> weight 1 (a little) .. 5
    must_dos: list[str] = Field(default_factory=list, max_length=MAX_LIST)
    dealbreakers: list[str] = Field(default_factory=list, max_length=MAX_LIST)

    @field_validator("interests")
    @classmethod
    def _known_interests(cls, value: dict[str, int]) -> dict[str, int]:
        unknown = sorted(set(value) - set(INTEREST_CATEGORIES))
        if unknown:
            raise ValueError(f"unknown interests: {', '.join(unknown)}")
        if any(not 1 <= w <= 5 for w in value.values()):
            raise ValueError("interest weights go from 1 to 5")
        return value

    @field_validator("must_dos", "dealbreakers")
    @classmethod
    def _tidy(cls, value: list[str]) -> list[str]:
        return _clean_names(value)

    @model_validator(mode="after")
    def _range_makes_sense(self) -> "MemberProfile":
        if (
            self.budget_min is not None
            and self.budget_max is not None
            and self.budget_min > self.budget_max
        ):
            raise ValueError("budget_min is above budget_max")
        return self


class Member(BaseModel):
    id: str  # "m1", "m2", ... in join order; also what pick_places refers to
    name: str
    role: Role = "member"
    joined_at: datetime
    profile: MemberProfile | None = None  # None until they submit


class MemberRef(BaseModel):
    id: str
    name: str
    interests: dict[str, int] = Field(default_factory=dict)  # their own weights, 1..5


class MustDo(BaseModel):
    name: str
    members: list[str]  # ids of the members who asked for it


class GroupContext(BaseModel):
    """The merged profile the planner sees. Built by `merge_profiles`, stored in the request."""

    members: list[MemberRef]
    interest_weights: dict[str, int]  # summed weights, highest first
    must_dos: list[MustDo]
    dealbreakers: list[str]  # hard filters; every member's list together
    budget_per_person: float | None = None  # the lowest member maximum


# ---- the plan's story for each member -------------------------------------------------


class InterestShare(BaseModel):
    interest: str
    weight: int
    stops: int  # scheduled stops of this interest


class MustDoShare(BaseModel):
    name: str
    covered: bool
    place: str | None = None  # the scheduled stop that satisfies it


class MemberFairness(BaseModel):
    member_id: str
    name: str
    interest_pct: int | None  # weighted share of their interests with at least one stop
    must_do_pct: int | None  # share of their must-dos that are in the plan
    stops_serving: int  # stops the picker marked as serving them
    interests: list[InterestShare]
    must_dos: list[MustDoShare]


# ---- voting ---------------------------------------------------------------------------


class Option(BaseModel):
    place_id: str
    name: str
    serves: list[str]  # member ids this place suits (from their interests)
    current: bool = False  # the stop that is in the plan now


class Ballot(BaseModel):
    id: str  # "b1", ...
    day: int  # trip day number of the slot
    position: int  # 1-based position in that day
    start: str  # "HH:MM", when the slot's stop starts now
    duration_min: int
    options: list[Option] = Field(min_length=2, max_length=3)
    votes: dict[str, str] = Field(default_factory=dict)  # member id -> place id
    voted: list[str] = Field(default_factory=list)  # who has voted (shown while it is open)
    status: Literal["open", "closed", "applied", "failed"] = "open"
    winner: str | None = None
    note: str | None = None  # why it failed, in words


# ---- requests and responses -----------------------------------------------------------


class CreateGroupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_TEXT)  # the organiser's own name
    destination: str = Field(min_length=1, max_length=120)
    start_date: date
    end_date: date
    pace: Literal["relaxed", "balanced", "packed"] | None = None
    free_text: str | None = Field(default=None, max_length=1000)

    @field_validator("name", "destination")
    @classmethod
    def _stripped(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("must not be blank")
        return value


class CreateGroupResponse(BaseModel):
    id: str
    member_id: str
    organiser_token: str  # keep it: it is how the organiser comes back
    invite_token: str  # goes in the link you share


class JoinRequest(BaseModel):
    token: str
    name: str = Field(min_length=1, max_length=MAX_TEXT)


class JoinResponse(BaseModel):
    group_id: str
    member_id: str
    member_token: str


class VoteRequest(BaseModel):
    place_id: str


class PlanResponse(BaseModel):
    trip_id: str
    quota: Quota | None = None


class MemberView(BaseModel):
    id: str
    name: str
    role: Role
    submitted: bool
    you: bool = False


class GroupView(BaseModel):
    id: str
    status: GroupStatus
    destination: str
    start_date: date
    end_date: date
    pace: str | None
    you: MemberView
    your_profile: MemberProfile | None
    members: list[MemberView]
    merged: GroupContext | None  # built from the profiles submitted so far
    trip_id: str | None
    fairness: list[MemberFairness] = Field(default_factory=list)
    ballots: list[Ballot] = Field(default_factory=list)
    invite_token: str | None = None  # organiser only
    last_event: int = 0
    error: str | None = None
