"""Stateless threading (store=false, the whole item history resent every call) and session usage totals."""

from __future__ import annotations

from minx.settings import turn_cost


def dump_item(item) -> dict:
    """An SDK model as a dict in the wire's own spelling, which minx resends and logs: by alias since the wire's async is the SDK's async_; warnings=False for union variants newer than the SDK."""
    return item.model_dump(mode="json", exclude_none=True, warnings=False, by_alias=True)


def history_items(output) -> list[dict]:
    """Output items as history; store=false cannot round-trip an image_generation_call (404 stale reference, 400 on its action field), and the file and reply carry it."""
    return [dumped for dumped in map(dump_item, output) if dumped.get("type") != "image_generation_call"]


_EVICTED_STUB = (
    "[tool output dropped from history to save context; "
    "call the tool again for fresh results]"
)


class StatelessState:
    def __init__(self) -> None:
        self.history: list[dict] = []

    def build_input(self, pending: list[dict]) -> list[dict]:
        return self.history + pending

    def commit(self, sent: list[dict], response) -> None:
        # one extend, so an interrupt leaves the whole exchange or none of it
        self.history.extend([*sent, *history_items(response.output)])

    def reset(self) -> None:
        self.history.clear()

    def evict_ephemeral(self, call_ids: set[str]) -> int:
        """Stub out the bulky outputs of the given ephemeral calls; return how many."""
        if not call_ids:
            return 0
        evicted = 0
        for item in self.history:
            if (
                item.get("type") == "function_call_output"
                and item.get("call_id") in call_ids
            ):
                item["output"] = _EVICTED_STUB
                evicted += 1
        return evicted

    def describe(self) -> str:
        return f"stateless ({len(self.history)} history items, store=false)"


class SessionUsage:
    """Running totals across every API call of the session."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.cached_tokens = 0
        self.output_tokens = 0
        self.reasoning_tokens = 0
        self.web_calls = 0
        self.images = 0
        self.cost = 0.0
        self.unpriced = 0  # calls whose cost is unknown: no usage block, or a model or tier the tables do not price

    @property
    def cost_complete(self) -> bool:
        return self.unpriced == 0

    def add(self, usage, model: str, web_calls: int, images: int, service_tier: str | None = None) -> None:
        self.calls += 1
        self.web_calls += web_calls
        self.images += images
        if usage is None:
            # a round trip without a usage block: totals and cost are partial
            self.unpriced += 1
            return
        self.input_tokens += usage.input_tokens
        self.cached_tokens += getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
        self.output_tokens += usage.output_tokens
        self.reasoning_tokens += (
            getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
        )
        cost = turn_cost(usage, model, web_calls, service_tier)
        if cost is None:
            self.unpriced += 1
        else:
            self.cost += cost

    def summary(self) -> str:
        cost = f"${self.cost:.4f}" + ("" if self.cost_complete else " (partial)")
        return (
            f"{self.calls} API calls | in {self.input_tokens:,} "
            f"({self.cached_tokens:,} cached) | out {self.output_tokens:,} "
            f"({self.reasoning_tokens:,} reasoning) | web {self.web_calls} | "
            f"images {self.images} | est {cost}"
        )
