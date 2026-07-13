"""run_turn exit paths: every way a turn can die must leave the thread free of
unanswered tool calls (rollback) and never advance state on a non-completed
response."""

from types import SimpleNamespace

import httpx

from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import Settings


class _Item:
    """Response output item stand-in: attribute access plus model_dump."""

    def __init__(self, payload):
        self.__dict__.update(payload)
        self._payload = payload

    def model_dump(self, **kwargs):
        return dict(self._payload)


class _Stream:
    """Event iterable that can raise mid-iteration, like the SDK stream."""

    def __init__(self, events=(), raises=None):
        self.events = list(events)
        self.raises = raises
        self.closed = False

    def __iter__(self):
        yield from self.events
        if self.raises is not None:
            raise self.raises

    def close(self):
        self.closed = True


class _FakeResponses:
    def __init__(self, script=()):
        self.script = list(script)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        action = self.script.pop(0)
        if isinstance(action, BaseException):  # KeyboardInterrupt included
            raise action
        return action


def _repl(script=(), **overrides):
    settings = Settings()
    settings.stall_notice_seconds = 0  # no watchdog threads in tests
    for key, value in overrides.items():
        setattr(settings, key, value)
    client = SimpleNamespace(responses=_FakeResponses(script))
    repl = engine.Repl(client, settings, StatelessState(), SessionUsage())
    repl.state.history = [{"role": "user", "content": "old"}]
    return repl


def _final(status="completed", output=(), output_text="", usage=None, **extra):
    return _Item({
        "status": status, "output": list(output), "output_text": output_text,
        "usage": usage, **extra,
    })


def _completed_events(output=(), output_text=""):
    return [SimpleNamespace(type="response.completed",
                            response=_final(output=output, output_text=output_text))]


def _fc_item(call_id="c1"):
    return _Item({
        "type": "function_call", "id": "fc1", "call_id": call_id,
        "name": "get_local_time", "arguments": '{"timezone": null}',
    })


ORIGINAL = [{"role": "user", "content": "old"}]
PENDING = [{"role": "user", "content": "hi"}]


def test_interrupt_mid_stream_abandons_before_commit(capsys):
    stream = _Stream(raises=KeyboardInterrupt())
    repl = _repl(script=[stream])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL  # nothing committed, nothing to undo
    assert stream.closed  # the SSE connection is not left dangling
    out = capsys.readouterr().out
    assert "interrupted; turn abandoned" in out
    assert "rolled back" not in out


def test_interrupt_mid_tool_loop_rolls_back(capsys):
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         KeyboardInterrupt()])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL  # commit of round 1 undone
    assert "turn rolled back" in capsys.readouterr().out


def test_stream_error_event_leaves_state_untouched(capsys):
    events = [SimpleNamespace(type="error", code="x", message="boom")]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL
    out = capsys.readouterr().out
    assert "stream error" in out
    assert "rolled back" not in out  # committed never became True


def test_failed_response_never_commits(capsys):
    events = [SimpleNamespace(type="response.failed",
                              response=_final(status="failed", error=None))]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL
    assert "response failed" in capsys.readouterr().out


def test_incomplete_response_never_commits(capsys):
    events = [SimpleNamespace(type="response.incomplete",
                              response=_final(status="incomplete"))]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL
    assert "response incomplete: unknown reason" in capsys.readouterr().out


def test_midloop_stream_error_rolls_back(capsys):
    error_events = [SimpleNamespace(type="error", code="x", message="late boom")]
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         _Stream(error_events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL
    assert "turn rolled back" in capsys.readouterr().out


def test_midloop_transport_error_rolls_back(capsys):
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         _Stream(raises=httpx.ReadError("net down"))])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL
    out = capsys.readouterr().out
    assert "stream failed" in out
    assert "turn rolled back" in out


def test_clean_tool_loop_commits_in_order():
    message = _Item({"type": "message", "id": "m1"})
    repl = _repl(script=[
        _Stream(_completed_events(output=[_fc_item("c9")])),
        _Stream(_completed_events(output=[message], output_text="done")),
    ])
    engine.run_turn(repl, list(PENDING))
    kinds = [item.get("type") or item.get("role") for item in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output", "message"]
    outputs = [i for i in repl.state.history if i.get("type") == "function_call_output"]
    assert outputs[0]["call_id"] == "c9"
    assert ("minx", "done") in repl.transcript
    assert repl.compact_pending is False


def test_fetch_news_output_evicted_after_turn(monkeypatch):
    from minx.tools import news
    monkeypatch.setattr(
        news, "_fetch_all",
        lambda feeds: ([{"title": "T", "link": "L", "published": "P",
                         "summary": "S", "source_domain": "d.com"}], len(feeds)),
    )
    fc = _Item({"type": "function_call", "id": "fc1", "call_id": "n1",
                "name": "fetch_news", "arguments": '{"categories": ["news"]}'})
    message = _Item({"type": "message", "id": "m1"})
    repl = _repl(script=[
        _Stream(_completed_events(output=[fc])),
        _Stream(_completed_events(output=[message], output_text="rundown")),
    ], auto_memory=False)
    repl.last_context_tokens = 999  # would arm a spurious auto-compact after eviction
    engine.run_turn(repl, list(PENDING))
    out = next(i for i in repl.state.history if i.get("type") == "function_call_output")
    assert "Title: T" not in out["output"]          # raw firehose dropped from history
    assert "dropped from history" in out["output"]   # replaced by the stub
    assert out["call_id"] == "n1"                     # still pairs its function_call
    assert ("minx", "rundown") in repl.transcript     # the model's summary stays
    assert repl.last_context_tokens == 0              # reset so no needless compaction


def test_news_guidance_rides_the_tool_not_the_prompt():
    req = engine.build_request(Settings(), StatelessState(), [])
    assert "fetch_news" not in req["instructions"]  # engine does not special-case it
    tool = next(t for t in req["tools"] if t.get("name") == "fetch_news")
    assert "call fetch_news immediately" in tool["description"]
    assert "grouped by theme" in tool["description"]


def test_no_exit_path_sets_compact_pending():
    for script in (
        [_Stream(raises=KeyboardInterrupt())],
        [_Stream([SimpleNamespace(type="error", code="x", message="boom")])],
        [_Stream(_completed_events(output=[_fc_item()])), KeyboardInterrupt()],
    ):
        repl = _repl(script=script)
        engine.run_turn(repl, list(PENDING))
        assert repl.compact_pending is False  # only mid-turn overflow may arm it
