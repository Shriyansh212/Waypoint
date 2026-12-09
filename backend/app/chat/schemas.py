from typing import Literal

from pydantic import BaseModel, Field

ToolName = Literal["get_trip", "search_guide", "get_weather"]


class ToolCall(BaseModel):
    tool: ToolName
    question: str | None = Field(default=None, max_length=300)  # only for search_guide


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
