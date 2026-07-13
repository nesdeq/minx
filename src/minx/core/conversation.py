"""Conversation state: the three official Responses API patterns behind one
interface, plus session-level usage accounting.

chain        previous_response_id points at the last completed response;
             only new items are sent, the server replays history.
stateless    store=false; the full item history (including reasoning items
             with encrypted content) is resent every call.
conversation server-side Conversations API object; the server appends
             both input and output items automatically.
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


class ChainState:
    mode = "chain"

    def __init__(self) -> None:
        self.last_id: str | None = None

    def build_input(self, pending: list[dict]) -> list[dict]:
        return pending

    def request_extras(self) -> dict:
        extras: dict = {"store": True}
        if self.last_id:
            extras["previous_response_id"] = self.last_id
        return extras

    def commit(self, sent: list[dict], response) -> None:
        self.last_id = response.id

    def snapshot(self):
        return self.last_id

    def restore(self, snap) -> None:
        self.last_id = snap

    def reset(self) -> None:
        self.last_id = None

    def evict_ephemeral(self, call_ids: set[str]) -> int:
        return 0

    def describe(self) -> str:
        return f"chain (previous_response_id={self.last_id or 'none yet'})"


class StatelessState:
    mode = "stateless"

    def __init__(self) -> None:
        self.history: list[dict] = []

    def build_input(self, pending: list[dict]) -> list[dict]:
        return self._trimmed_history() + pending

    def request_extras(self) -> dict:
        return {"store": False}

    def commit(self, sent: list[dict], response) -> None:
        self.history.extend(sent)
        self.history.extend(dump_item(item) for item in response.output)

    def _trimmed_history(self) -> list[dict]:
        """History for resending, with every generated image's base64 dropped
        except the newest.

        store=false resends the whole history every call; without trimming,
        each generated image would be re-uploaded on every later turn. Trimming
        produces a copy at send time and never mutates stored history, so a
        mid-turn rollback (which truncates history by length) can never lose an
        older image's payload. The newest image keeps its result so
        edit-the-last-image flows keep working.
        """
        newest_image = None
        for i, item in enumerate(self.history):
            if item.get("type") == "image_generation_call" and item.get("result"):
                newest_image = i
        trimmed: list[dict] = []
        for i, item in enumerate(self.history):
            if (
                i != newest_image
                and item.get("type") == "image_generation_call"
                and item.get("result")
            ):
                item = {k: v for k, v in item.items() if k != "result"}
            trimmed.append(item)
        return trimmed

    def snapshot(self):
        return len(self.history)

    def restore(self, snap) -> None:
        del self.history[snap:]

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


class ConversationState:
    mode = "conversation"

    def __init__(self, client) -> None:
        self.client = client
        self.conversation_id: str | None = None
        self._ensure()  # eager: the conversation exists before the first prompt

    def _ensure(self) -> str:
        if self.conversation_id is None:
            self.conversation_id = self.client.conversations.create().id
            ui.status(f"conversation created: {self.conversation_id}")
        return self.conversation_id

    def build_input(self, pending: list[dict]) -> list[dict]:
        return pending

    def request_extras(self) -> dict:
        return {"conversation": self._ensure()}

    def commit(self, sent: list[dict], response) -> None:
        pass  # the server appends items to the conversation itself

    def snapshot(self):
        return None

    def restore(self, snap) -> None:
        # Server-side history cannot be rolled back; the thread may hold
        # tool calls that never received outputs.
        ui.warn("conversation thread may be inconsistent; /new starts a clean one")

    def reset(self) -> None:
        self.conversation_id = None

    def evict_ephemeral(self, call_ids: set[str]) -> int:
        return 0

    def describe(self) -> str:
        return f"conversation ({self.conversation_id or 'created on first turn'})"


def make_state(mode: str, client):
    if mode == "chain":
        return ChainState()
    if mode == "stateless":
        return StatelessState()
    if mode == "conversation":
        return ConversationState(client)
    raise ValueError(f"unknown state mode {mode!r}")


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
