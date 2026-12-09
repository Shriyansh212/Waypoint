"""List prices per million tokens, used only to ESTIMATE cost when a client reports none.

The `claude` CLI reports its own cost, so these matter for the Anthropic API client. Values
are the published list prices as of 2026-11 and will drift; check them before quoting a bill.
Haiku 5.5 is priced for prompts up to 100K tokens, which every prompt here is. Cache reads are
billed at 5% of the input price and 5-minute cache writes at 125%.
"""

# model -> (input USD per 1M tokens, output USD per 1M tokens)
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
CACHE_READ_FACTOR = 0.05
CACHE_WRITE_FACTOR = 1.25


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float | None:
    """USD for one call, or None when the model has no known price."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    price_in, price_out = prices
    total = (
        input_tokens * price_in
        + output_tokens * price_out
        + cache_read_tokens * price_in * CACHE_READ_FACTOR
        + cache_creation_tokens * price_in * CACHE_WRITE_FACTOR
    )
    return total / 1_000_000
