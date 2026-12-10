from typing import Literal

from pydantic import BaseModel, Field

ToolName = Literal["get_trip", "search_guide", "get_weather", "modify_plan", "find_places"]


class ChatOp(BaseModel):
    """An edit operation in the same shape as PATCH /api/trips/{id}/items, flattened for the
    model. `place_id` holds a short ref from get_trip ("p3", "x1") or find_places ("c2"); the
    server swaps in the real id. Fields an operation does not use are left out."""

    op: Literal["move", "remove", "pin", "add"]
    place_id: str = Field(max_length=20)
    day: int | None = Field(default=None, ge=1)  # trip day number, 1 = the first day
    position: int | None = Field(default=None, ge=1)  # move / add: nth stop of that day
    time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")  # pin: "HH:MM"; null unpins
    duration_min: int | None = Field(default=None, ge=15, le=300)  # add only


class ToolCall(BaseModel):
    tool: ToolName
    question: str | None = Field(default=None, max_length=300)  # only for search_guide
    operations: list[ChatOp] = Field(default_factory=list, max_length=10)  # only for modify_plan
    category: str | None = Field(default=None, max_length=40)  # only for find_places
    city: str | None = Field(default=None, max_length=80)  # only for find_places


class AgentStep(BaseModel):
    """One turn of the agent: ask for tools, or give the final answer."""

    action: Literal["use_tools", "answer"]
    calls: list[ToolCall] = Field(default_factory=list, max_length=3)
    answer: str | None = None
    used_chunks: list[str] = Field(default_factory=list)  # guide chunk ids the answer relied on


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    history: list[ChatTurn] = Field(default_factory=list, max_length=10)
