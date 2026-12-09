"""Roll per-call LLM usage up into the per-node and per-trip figures the API reports."""

from collections import defaultdict

from app.models.trip import NodeUsage, UsageSummary
from app.planner.llm import LLMUsage


def _sum_cost(items: list[LLMUsage]) -> float | None:
    known = [u.cost_usd for u in items if u.cost_usd is not None]
    return round(sum(known), 6) if known else None


def _basis(calls: list[LLMUsage]) -> str:
    sources = {u.cost_source for u in calls}
    if not calls:
        return "no model calls"
    if sources == {"reported"}:
        return (
            "reported by the claude CLI at list prices; includes Claude Code's own system "
            "prompt, so it overstates what the same call costs through the API"
        )
    if sources == {"estimated"}:
        return "estimated from token counts at list prices (see app/planner/pricing.py)"
    if "unknown" in sources:
        return "partial: some calls have no known price"
    return "mixed: reported by the CLI and estimated from token counts"


def summarize_usage(calls: list[LLMUsage]) -> UsageSummary:
    by_node: dict[str, list[LLMUsage]] = defaultdict(list)
    by_model: dict[str, list[LLMUsage]] = defaultdict(list)
    for call in calls:
        by_node[call.node or "unattributed"].append(call)
        by_model[call.model].append(call)

    nodes = [
        NodeUsage(
            node=node,
            calls=len(items),
            input_tokens=sum(u.input_tokens for u in items),
            output_tokens=sum(u.output_tokens for u in items),
            cache_read_tokens=sum(u.cache_read_tokens for u in items),
            cache_creation_tokens=sum(u.cache_creation_tokens for u in items),
            cost_usd=_sum_cost(items),
        )
        for node, items in by_node.items()
    ]
    return UsageSummary(
        calls=len(calls),
        input_tokens=sum(u.input_tokens for u in calls),
        output_tokens=sum(u.output_tokens for u in calls),
        cache_read_tokens=sum(u.cache_read_tokens for u in calls),
        cache_creation_tokens=sum(u.cache_creation_tokens for u in calls),
        cost_usd=_sum_cost(calls),
        cost_basis=_basis(calls),
        by_node=nodes,
        by_model={model: _sum_cost(items) for model, items in by_model.items()},
    )
