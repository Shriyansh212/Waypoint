"""What the traveller reads when a step of the plan fails: plain words, no URLs, status bodies or
keys. The technical detail stays in the log (see the node wrapper)."""

from app.planner.llm import LLMTransientError
from app.tools._http import MissingApiKeyError, NotFoundError, ProviderError, ToolError

# The start of a provider label (see request_json callers) -> what it does for the plan.
SERVICES = (
    ("geoapify", "the places and map search service"),
    ("ors", "the route planning service"),
    ("open-meteo", "the weather service"),
    ("wikivoyage", "the travel guide service"),
    ("wikipedia", "the travel guide service"),
    ("wikidata", "the travel guide service"),
    ("commons", "the photo service"),
)

RETRY = "Please try again in a few minutes."


def describe_failure(exc: ToolError) -> str:
    if isinstance(exc, LLMTransientError):
        return f"The AI service is busy right now. {RETRY}"
    if isinstance(exc, MissingApiKeyError):
        return "A service this planner needs is not set up on the server. Nothing you can fix."
    if isinstance(exc, NotFoundError):
        return "We could not find what the plan needs. Check the destination and try again."
    if isinstance(exc, ProviderError):
        label = str(exc).casefold()
        for prefix, what in SERVICES:
            if label.startswith(prefix):
                return f"We could not reach {what}. {RETRY}"
        return f"A data service we depend on is not responding. {RETRY}"
    return f"Planning could not continue. {RETRY}"


def short_reason(exc: ToolError) -> str:
    """The same cause in a few words, for a note beside a step that was skipped."""
    if isinstance(exc, LLMTransientError):
        return "the AI service is busy"
    if isinstance(exc, MissingApiKeyError):
        return "a service is not set up"
    if isinstance(exc, NotFoundError):
        return "nothing was found"
    if isinstance(exc, ProviderError):
        label = str(exc).casefold()
        for prefix, what in SERVICES:
            if label.startswith(prefix):
                return f"{what} did not respond"
    return "a data service did not respond"


def failure_reason(state) -> str | None:
    """Why a run failed, in the words the failing step gave the traveller: the last error
    event. Without it the page could only say that planning stopped."""
    if state.status != "failed":
        return None
    for event in reversed(state.progress):
        if event.status == "error":
            return event.message
    return None
