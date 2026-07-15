"""Conversation state: stateless Responses API threading (store=false), plus
session-level usage accounting.

The full item history, including reasoning items with encrypted content, is
resent every call, minus generated-image items the API refuses on input;
nothing retrievable is stored server-side.
"""

from __future__ import annotations

from minx import ui


def dump_item(item) -> dict:
    """Output item -> input-compatible dict (output items may be echoed back).

    warnings=False: the server emits union variants newer than the installed
    SDK's type literals; pydantic serializes them fine but would warn.
    """
    return item.model_dump(mode="json", exclude_none=True, warnings=False)


_EVICTED_STUB = (
    "[tool output summarized in the reply above and dropped from history to "
    "save context; call the tool again for fresh results]"
)


class StatelessState:
    def __init__(self) -> None:
        self.history: list[dict] = []

    def build_input(self, pending: list[dict]) -> list[dict]:
        return self.history + pending

    def request_extras(self) -> dict:
        return {"store": False}

    def commit(self, sent: list[dict], response) -> None:
        self.history.extend(sent)
        for item in response.output:
            dumped = dump_item(item)
            # store=false cannot round-trip an image_generation_call: the server
            # reads it as a stale reference (404) and it carries server-only
            # fields the input schema rejects (action -> 400). Never resend it;
            # the saved file and the model's own reply carry the context.
            if dumped.get("type") != "image_generation_call":
                self.history.append(dumped)

    def reset(self) -> None:
        self.history.clear()

    def evict_ephemeral(self, call_ids: set[str]) -> int:
        """Stub out bulky tool outputs already answered from; return how many."""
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
        self.cost_complete = True  # False once an unpriced model contributed

    def add(self, usage, model: str, web_calls: int, images: int) -> None:
        self.calls += 1
        self.web_calls += web_calls
        self.images += images
        if usage is None:
            # a round trip without a usage block: totals and cost are partial
            self.cost_complete = False
            return
        self.input_tokens += usage.input_tokens
        self.cached_tokens += getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
        self.output_tokens += usage.output_tokens
        self.reasoning_tokens += (
            getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
        )
        cost = ui.turn_cost(usage, model, web_calls)
        if cost is None:
            self.cost_complete = False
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
