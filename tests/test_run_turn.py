"""run_turn exit paths: every way a turn can die must leave the thread free of
unanswered tool calls (rollback) and never advance state on a non-completed
response."""

from types import SimpleNamespace

import httpx2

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


def test_interrupt_mid_stream_keeps_the_message(capsys):
    stream = _Stream(raises=KeyboardInterrupt())
    repl = _repl(script=[stream])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL + PENDING  # the typed message survives
    assert stream.closed  # the SSE connection is not left dangling
    out = capsys.readouterr().out
    assert "interrupted" in out
    assert "kept in context" in out


def test_interrupt_mid_tool_loop_keeps_executed_outputs(capsys):
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         KeyboardInterrupt()])
    engine.run_turn(repl, list(PENDING))
    kinds = [item.get("type") or item.get("role") for item in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output"]
    output = repl.state.history[-1]
    assert output["call_id"] == "c1"
    assert "interrupted" not in output["output"]  # the real result, not a stub
    assert "kept in context" in capsys.readouterr().out


def test_interrupt_during_execution_stubs_the_dangling_call(monkeypatch, capsys):
    from minx.tools import executors

    def boom(work, settings):
        raise KeyboardInterrupt

    monkeypatch.setattr(executors, "execute_all", boom)
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item("c7")]))])
    engine.run_turn(repl, list(PENDING))
    output = repl.state.history[-1]
    assert output["type"] == "function_call_output" and output["call_id"] == "c7"
    assert "interrupted by the user" in output["output"]
    assert "kept in context" in capsys.readouterr().out


def test_stream_error_event_keeps_the_message(capsys):
    events = [SimpleNamespace(type="error", code="x", message="boom")]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL + PENDING
    assert "stream error" in capsys.readouterr().out


def test_failed_response_never_commits_but_keeps_the_message(capsys):
    events = [SimpleNamespace(type="response.failed",
                              response=_final(status="failed", error=None))]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL + PENDING
    assert "response failed" in capsys.readouterr().out


def test_incomplete_response_never_commits_but_keeps_the_message(capsys):
    events = [SimpleNamespace(type="response.incomplete",
                              response=_final(status="incomplete"))]
    repl = _repl(script=[_Stream(events)])
    engine.run_turn(repl, list(PENDING))
    assert repl.state.history == ORIGINAL + PENDING
    assert "response incomplete: unknown reason" in capsys.readouterr().out


def test_midloop_stream_error_keeps_executed_outputs(capsys):
    error_events = [SimpleNamespace(type="error", code="x", message="late boom")]
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         _Stream(error_events)])
    engine.run_turn(repl, list(PENDING))
    kinds = [item.get("type") or item.get("role") for item in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output"]
    assert "stream error" in capsys.readouterr().out


def test_midloop_transport_error_keeps_executed_outputs(capsys):
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         _Stream(raises=httpx2.ReadError("net down"))])
    engine.run_turn(repl, list(PENDING))
    kinds = [item.get("type") or item.get("role") for item in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output"]
    out = capsys.readouterr().out
    assert "stream failed" in out
    assert "kept in context" in out


def test_stream_failure_catches_the_transport_family_the_sdk_raises():
    # The SDK wraps in-band SSE errors only, so a mid-stream network failure
    # surfaces as its transport's own error, and httpx and httpx2 are disjoint
    # trees: catching the wrong one crashes a turn no scripted test would catch.
    import openai._streaming

    assert openai._streaming.httpx2 is httpx2
    assert issubclass(httpx2.ReadError, httpx2.HTTPError)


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
    ])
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


def test_instructions_name_the_output_folder_as_the_working_directory():
    # The model must know where its files land; the path is fixed for the
    # session, so it rides the cached prefix without breaking it.
    settings = Settings()
    text = engine.build_request(settings, StatelessState(), [])["instructions"]
    assert f"Your working directory is {settings.out_dir}" in text


def test_default_instructions_carry_all_39_reasoning_modules():
    text = engine.build_request(Settings(), StatelessState(), [])["instructions"]
    assert "1. How could I devise an experiment to help solve that problem?" in text
    assert ("39. Let's make a step by step plan and implement it with good "
            "notion and explanation.") in text
    assert "SELF-DISCOVER" in text


def test_no_exit_path_sets_compact_pending():
    for script in (
        [_Stream(raises=KeyboardInterrupt())],
        [_Stream([SimpleNamespace(type="error", code="x", message="boom")])],
        [_Stream(_completed_events(output=[_fc_item()])), KeyboardInterrupt()],
    ):
        repl = _repl(script=script)
        engine.run_turn(repl, list(PENDING))
        assert repl.compact_pending is False  # only mid-turn overflow may arm it
