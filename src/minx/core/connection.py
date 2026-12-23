"""The connection held open to the Responses API: over it a request carries only what the API does not hold yet; HTTP serves whatever it does not."""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterator
from typing import Any

import httpx2
from openai import APIConnectionError, APIError, OpenAIError
from websockets.exceptions import ConnectionClosed

from minx import ui
from minx.core.conversation import dump_item, history_items

_ENDS = ("response.completed", "response.incomplete", "response.failed")
_REQUEST = httpx2.Request("GET", "wss://api.openai.com/v1/responses")  # what the SDK's errors name; never sent


class _Reply:
    """One response's events, closed as an HTTP stream is."""

    def __init__(self, connection: Connection, events: Iterator) -> None:
        self._connection = connection
        self._events = events

    def __iter__(self) -> Iterator:
        return self._events

    def close(self) -> None:
        self._connection.reopen()


class Connection:
    """Stands in for client.responses: create sends over the open connection, and over HTTP while none stands."""

    def __init__(self, client) -> None:
        self._client = client
        self._socket: Any = None  # openai's ResponsesConnection, set by the opening thread
        self._opening: threading.Thread | None = None
        self._error: OpenAIError | None = None  # why the last opening failed, until the user is told
        self._told = False
        self._busy = False  # a response is under way, or was left before its end
        self._held: list[dict] = []  # the history the API holds on this connection, and its last response's id
        self._last: str | None = None
        self.reopen()

    def reopen(self) -> None:
        """Lets the connection go, with whatever is still under way on it, and opens the next in the background."""
        old, self._socket = self._socket, None
        self._busy, self._held, self._last = False, [], None
        if old is not None:
            # closing waits for the other end, up to 10 s while it still sends
            threading.Thread(target=old.close, daemon=True).start()
        if self._opening is None or not self._opening.is_alive():
            self._opening = threading.Thread(target=self._open, daemon=True)
            self._opening.start()

    def _open(self) -> None:
        try:
            self._socket = self._client.responses.connect(
                websocket_connection_options={"use_sdk_errors": True}
            ).enter()
        except OpenAIError as exc:
            self._error = exc

    def create(self, **request):
        """The stream client.responses.create returns; what the connection gives no response to goes over HTTP, whose errors and retries hold."""
        socket = self._socket
        if socket is not None and not self._busy:
            self._busy = True
            try:
                first = self._ask(socket, request)
            except BaseException:
                self.reopen()
                raise
            if first is not None:
                return _Reply(self, self._events(socket, first, request["input"]))
        self.reopen()
        if self._error is not None and not self._told:
            self._told = True
            ui.warn(f"no open connection to the API, so each request opens its own: {self._error}")
        return self._client.responses.create(**request)

    def _ask(self, socket, request: dict):
        """The first event of the response to a request, or None where the connection is gone or refused it."""
        sent = {key: value for key, value in request.items() if key != "stream"}
        items, held = request["input"], len(self._held)
        # an eviction or a compaction changed the history the API holds: it is sent anew
        if self._last is not None and len(items) > held and items[:held] == self._held:
            sent["input"], sent["previous_response_id"] = items[held:], self._last
        try:
            socket.response.create(**sent)
            event = socket.recv()
        except ConnectionClosed:
            return None
        return None if event.type == "error" else event

    def _events(self, socket, event, items: list[dict]) -> Iterator:
        while event.type not in _ENDS:
            if event.type == "error":
                raise APIError(event.error.message or "the response failed", _REQUEST, body=dump_item(event.error))
            yield event
            try:
                event = socket.recv()
            except ConnectionClosed as exc:
                raise APIConnectionError(message=f"the connection closed: {exc}", request=_REQUEST) from exc
        self._held, self._last = [], None
        if event.type == "response.completed":
            # copied: an eviction later edits the history's own items, not what the API holds
            self._held = [*copy.deepcopy(items), *history_items(event.response.output)]
            self._last = event.response.id
        self._busy = False
        yield event
