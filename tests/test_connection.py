"""The open connection: what a request over it carries, and HTTP in its place whenever it gives no response."""

import threading
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIConnectionError, APIError
from openai._models import construct_type_unchecked
from openai.resources.responses.responses import ResponsesServerEvent
from websockets.exceptions import ConnectionClosedError

from minx.core import engine
from minx.core.connection import Connection
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import Settings


def _message(text):
    return {"type": "message", "id": f"m_{text}", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def _event(kind, **fields):
    return construct_type_unchecked(value={"type": kind, **fields}, type_=ResponsesServerEvent)


def _response(name, *output, status="completed"):
    """The events of one response, as the API sends them."""
    body = {"id": name, "status": status, "output": list(output)}
    return [_event("response.created", response={**body, "output": []}), _event(f"response.{status}", response=body)]


def _error(code):
    return _event("error", status=400, error={"type": "invalid_request_error", "code": code, "message": "bad", "param": None})


class _Socket:
    """A connection that plays scripted events, an exception among them raised, and keeps what it was sent."""

    def __init__(self, script=()):
        self.script = list(script)
        self.sent = []
        self.closed = threading.Event()
        self.response = SimpleNamespace(create=lambda **request: self.sent.append(request))

    def recv(self):
        event = self.script.pop(0)
        if isinstance(event, BaseException):
            raise event
        return event

    def close(self):
        self.closed.set()


class _Responses:
    """client.responses: hands out the sockets in order, then fails to connect, and records what comes over HTTP."""

    def __init__(self, *sockets):
        self.sockets = list(sockets)
        self.http = []

    def connect(self, **_options):
        if not self.sockets:
            raise APIConnectionError(request=httpx2.Request("GET", "wss://api.openai.com/v1/responses"))
        return SimpleNamespace(enter=lambda: self.sockets.pop(0))

    def create(self, **request):
        self.http.append(request)
        return SimpleNamespace(__iter__=lambda: iter(()), close=lambda: None)


def _opened(*sockets):
    responses = _Responses(*sockets)
    connection = Connection(SimpleNamespace(responses=responses))
    connection._opening.join()
    return connection, responses


def _user(text):
    return {"role": "user", "content": text}


GONE = ConnectionClosedError(None, None)


def test_a_request_carries_only_what_the_api_does_not_hold():
    socket = _Socket([*_response("r1", _message("hi")), *_response("r2", _message("fine"))])
    connection, responses = _opened(socket)
    first = [event.type for event in connection.create(input=[_user("a")], model="m", stream=True)]
    assert first == ["response.created", "response.completed"]
    history = [_user("a"), _message("hi")]
    list(connection.create(input=[*history, _user("b")], model="m", stream=True))
    assert socket.sent == [
        {"input": [_user("a")], "model": "m"},
        {"input": [_user("b")], "model": "m", "previous_response_id": "r1"},
    ]
    assert responses.http == []


def test_a_history_edited_since_is_sent_whole():
    output = {"type": "function_call_output", "call_id": "c1", "output": "a picture"}
    socket = _Socket([*_response("r1", _message("a cat")), *_response("r2")])
    connection, _ = _opened(socket)
    history = [_user("look"), output]
    list(connection.create(input=[*history]))
    output["output"] = "dropped"  # the history's own item, as an eviction edits it
    whole = [*history, _message("a cat"), _user("b")]
    list(connection.create(input=whole))
    assert socket.sent[1] == {"input": whole}


def test_only_a_completed_response_is_continued():
    socket = _Socket([*_response("r1", status="incomplete"), *_response("r2")])
    connection, _ = _opened(socket)
    list(connection.create(input=[_user("a")]))
    list(connection.create(input=[_user("a"), _user("b")]))
    assert "previous_response_id" not in socket.sent[1]


@pytest.mark.parametrize("answer", [GONE, _error("previous_response_not_found"), _error("websocket_connection_limit_reached")])
def test_what_the_connection_gives_no_response_to_goes_over_http_and_the_next_over_a_new_one(answer):
    old, new = _Socket([answer]), _Socket(_response("r1"))
    connection, responses = _opened(old, new)
    connection.create(input=[_user("a")], stream=True)
    assert responses.http == [{"input": [_user("a")], "stream": True}]
    assert old.closed.wait(5)
    connection._opening.join()
    list(connection.create(input=[_user("a")]))
    assert len(new.sent) == 1 and len(responses.http) == 1


def test_a_response_left_before_its_end_is_never_read_as_the_next_ones():
    left, new = _Socket(_response("r1")), _Socket(_response("r2"))
    connection, _ = _opened(left, new)
    reply = connection.create(input=[_user("a")])
    next(iter(reply))
    reply.close()
    assert left.closed.wait(5)
    connection._opening.join()
    ends = list(connection.create(input=[_user("a")]))
    assert ends[-1].response.id == "r2"

    left, new = _Socket(_response("r1")), _Socket()
    connection, responses = _opened(left, new)
    connection.create(input=[_user("a")])  # an interrupt before anything read or closed it
    connection.create(input=[_user("b")])
    assert len(left.sent) == 1 and len(responses.http) == 1


def test_an_interrupt_while_it_waits_lets_the_connection_go():
    socket = _Socket([KeyboardInterrupt()])
    connection, responses = _opened(socket)
    with pytest.raises(KeyboardInterrupt):
        connection.create(input=[_user("a")])
    assert socket.closed.wait(5) and responses.http == []


def test_a_response_cut_off_raises_what_the_turn_answers():
    created = _response("r1")[0]
    for cut, code in ((_error("server_error"), "server_error"), (GONE, None)):
        connection, responses = _opened(_Socket([created, cut]))
        with pytest.raises(APIError) as raised:
            list(connection.create(input=[_user("a")]))
        assert raised.value.code == code
        assert responses.http == []  # a response had begun: asked again, it would be billed twice


def test_no_connection_is_told_once_and_http_serves(capsys):
    connection, responses = _opened()
    for _ in range(3):
        connection.create(input=[_user("a")])
        connection._opening.join()
    assert len(responses.http) == 3
    assert capsys.readouterr().out.count("no open connection") == 1


def test_a_turn_runs_over_the_connection_and_the_next_continues_it():
    socket = _Socket([*_response("r1", _message("hi")), *_response("r2", _message("fine"))])
    connection, responses = _opened(socket)
    settings = Settings()
    settings.stall_notice_seconds = 0
    repl = engine.Repl(SimpleNamespace(responses=responses), settings, StatelessState(), SessionUsage(), connection=connection)
    assert engine.run_turn(repl, [_user("a")]) is True
    assert engine.run_turn(repl, [_user("b")]) is True
    assert (socket.sent[1]["previous_response_id"], socket.sent[1]["input"]) == ("r1", [_user("b")])
    assert [item.get("role") for item in repl.state.history] == ["user", "assistant", "user", "assistant"]
