"""Request and response shapes for editing a finished plan (PATCH /api/trips/{id}/items)."""

from datetime import datetime
from datetime import time as clock
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.planning.models import Violation


class MoveOp(BaseModel):
    """Put a stop on trip day `day` (1 = the first day), optionally as its `position`-th stop."""

    op: Literal["move"]
    place_id: str
    day: int = Field(ge=1)
    position: int | None = Field(default=None, ge=1)


class RemoveOp(BaseModel):
    op: Literal["remove"]
    place_id: str


class PinOp(BaseModel):
    """Start the visit exactly at `time`. `time: null` removes the pin. `day` also moves it."""

    op: Literal["pin"]
    place_id: str
    time: clock | None = None
    day: int | None = Field(default=None, ge=1)


class AddOp(BaseModel):
    """Put a place that is not in the plan (one the traveller or the chat assistant found) on
    trip day `day`. `place_id` is a place we already hold ("geoapify:..."); the visit lasts
    `duration_min` minutes. Its cost is unknown, so it adds nothing to the estimate."""

    op: Literal["add"]
    place_id: str
    day: int = Field(ge=1)
    position: int | None = Field(default=None, ge=1)
    duration_min: int = Field(default=60, ge=15, le=300)


EditOp = Annotated[MoveOp | RemoveOp | PinOp | AddOp, Field(discriminator="op")]


def describe(op: "AddOp | MoveOp | RemoveOp | PinOp", name: str) -> str:
    """One plain sentence for an operation, written by code from the operation itself."""
    if isinstance(op, MoveOp):
        where = f", as stop {op.position}" if op.position else ""
        return f"Move {name} to day {op.day}{where}"
    if isinstance(op, RemoveOp):
        return f"Remove {name} from the plan"
    if isinstance(op, AddOp):
        return f"Add {name} to day {op.day} ({op.duration_min} min)"
    if op.time is None:
        return f"Let {name} start whenever suits the day (remove its pinned time)"
    return f"Start {name} at {op.time:%H:%M}" + (f" on day {op.day}" if op.day else "")


class EditRequest(BaseModel):
    operations: list[EditOp] = Field(min_length=1, max_length=10)


class EditProblem(BaseModel):
    place_id: str
    name: str
    day: int | None = None  # trip day number
    message: str


class SuggestedFix(BaseModel):
    """A change that was tried and works. Send `operation` to apply it."""

    message: str
    operation: EditOp


class EditRejection(BaseModel):
    """Body of the 409 for an edit that cannot be scheduled. Nothing was saved."""

    rejected: Literal[True] = True
    detail: str
    problems: list[EditProblem]
    violations: list[Violation]
    suggestions: list[SuggestedFix]


class VersionInfo(BaseModel):
    n: int  # 1 = the oldest kept state; undo restores the highest
    label: str  # the edit that replaced this state
    at: datetime
