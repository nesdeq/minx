"""run_turn exit paths: every death keeps the turn with no call unanswered, and only a completed response commits."""

from types import SimpleNamespace

import httpx2
from openai import APIConnectionError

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


def _message(text, item_id="m1"):
    return _Item({"type": "message", "id": item_id,
                  "content": [SimpleNamespace(type="output_text", text=text)]})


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

    def boom(work, settings, done):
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


def test_midloop_wrapped_transport_error_keeps_executed_outputs(capsys):
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item()])),
                         _Stream(raises=APIConnectionError(request=request))])
    engine.run_turn(repl, list(PENDING))
    kinds = [item.get("type") or item.get("role") for item in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output"]
    out = capsys.readouterr().out
    assert "stream failed" in out
    assert "kept in context" in out


def test_stream_failure_catches_the_transport_family_the_sdk_raises():
    # a stream raises a transport failure wrapped (APIConnectionError) or raw (httpx2) by SDK release, and httpx and httpx2 are disjoint trees: catching the wrong one crashes a turn
    import openai._streaming

    assert openai._streaming.httpx2 is httpx2
    assert issubclass(httpx2.ReadError, httpx2.HTTPError)


def test_clean_tool_loop_commits_in_order():
    repl = _repl(script=[
        _Stream(_completed_events(output=[_fc_item("c9")])),
        _Stream(_completed_events(output=[_message("done")], output_text="done")),
    ])
    assert engine.run_turn(repl, list(PENDING)) is True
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
    repl = _repl(script=[
        _Stream(_completed_events(output=[fc])),
        _Stream(_completed_events(output=[_message("rundown")], output_text="rundown")),
    ])
    repl.last_context_tokens = 999  # would arm a spurious auto-compact after eviction
    engine.run_turn(repl, list(PENDING))
    out = next(i for i in repl.state.history if i.get("type") == "function_call_output")
    assert "Title: T" not in out["output"]          # raw firehose dropped from history
    assert "dropped from history" in out["output"]   # replaced by the stub
    assert out["call_id"] == "n1"                     # still pairs its function_call
    assert ("minx", "rundown") in repl.transcript     # the model's summary stays
    assert repl.last_context_tokens == 0              # reset so no needless compaction


def test_an_interrupted_fetch_keeps_its_output_until_the_next_clean_turn(monkeypatch):
    from minx.tools import news
    monkeypatch.setattr(
        news, "_fetch_all",
        lambda feeds: ([{"title": "T", "link": "L", "published": "P",
                         "summary": "S", "source_domain": "d.com"}], len(feeds)),
    )
    fc = _Item({"type": "function_call", "id": "fc1", "call_id": "n1",
                "name": "fetch_news", "arguments": '{"categories": ["news"]}'})
    repl = _repl(script=[
        _Stream(_completed_events(output=[fc])),
        KeyboardInterrupt(),
        _Stream(_completed_events(output=[_message("ok")], output_text="ok")),
    ])

    def fetched_output():
        return next(i for i in repl.state.history if i.get("type") == "function_call_output")["output"]

    assert engine.run_turn(repl, list(PENDING)) is False
    assert "Title: T" in fetched_output()  # kept for a retry: no reply summarized it
    assert repl.ephemeral_ids == {"n1"}

    repl.last_context_tokens = 999  # would arm a spurious auto-compact after eviction
    assert engine.run_turn(repl, [{"role": "user", "content": "again"}]) is True
    assert "Title: T" not in fetched_output()
    assert "dropped from history" in fetched_output()
    assert "summarized" not in fetched_output()  # the stub is true whether or not a reply read the output
    assert repl.ephemeral_ids == set()
    assert repl.last_context_tokens == 0


def test_an_ephemeral_call_interrupted_before_it_ran_keeps_its_interrupt_note(monkeypatch):
    from minx.tools import builtin_tools

    answers = iter(["Title: T\n", KeyboardInterrupt()])

    def call_function(name, arguments):
        answer = next(answers)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(builtin_tools, "call_function", call_function)
    batch = [
        _Item({"type": "function_call", "id": f"fc{n}", "call_id": f"n{n}", "name": "fetch_news",
               "arguments": '{"categories": ["news"]}'})
        for n in (1, 2)
    ]
    repl = _repl(script=[
        _Stream(_completed_events(output=batch)),
        _Stream(_completed_events(output=[_message("ok")], output_text="ok")),
    ])
    assert engine.run_turn(repl, list(PENDING)) is False
    assert repl.ephemeral_ids == {"n1"}  # n2 never ran, and its stub is no bulky output to evict

    assert engine.run_turn(repl, [{"role": "user", "content": "again"}]) is True
    outputs = {i["call_id"]: i["output"] for i in repl.state.history if i.get("type") == "function_call_output"}
    assert "dropped from history" in outputs["n1"]
    assert "interrupted by the user" in outputs["n2"]  # eviction would claim an output that never existed
    assert "dropped" not in outputs["n2"]


def test_a_response_from_another_service_tier_gets_no_cost_estimate(capsys):
    usage = SimpleNamespace(
        input_tokens=100, output_tokens=10, total_tokens=110,
        input_tokens_details=SimpleNamespace(cached_tokens=0),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )
    for tier, priced in (("flex", False), ("default", True)):
        events = [SimpleNamespace(type="response.completed", response=_final(usage=usage, service_tier=tier))]
        repl = _repl(script=[_Stream(events)], stats=True)
        engine.run_turn(repl, list(PENDING))
        out = capsys.readouterr().out
        assert "in 100 (0 cached) | out 10" in out
        assert ("$" in out) is priced, tier  # the standard tier's rates do not describe another tier's bill
        assert repl.usage.cost_complete is priced, tier
        assert repl.usage.input_tokens == 100  # the tokens count whatever the tier


def test_news_guidance_rides_the_tool_not_the_prompt():
    req = engine.build_request(Settings(), StatelessState(), [])
    assert "fetch_news" not in req["instructions"]  # engine does not special-case it
    tool = next(t for t in req["tools"] if t.get("name") == "fetch_news")
    assert "call fetch_news immediately" in tool["description"]
    assert "grouped by theme" in tool["description"]


def test_instructions_name_the_output_folder_as_the_working_directory():
    # the model must know where its files land; the path is fixed for the session, so it rides the cached prefix
    settings = Settings()
    text = engine.build_request(settings, StatelessState(), [])["instructions"]
    assert f"Your working directory is {settings.out_dir}" in text


def test_default_instructions_carry_all_39_reasoning_modules():
    text = engine.build_request(Settings(), StatelessState(), [])["instructions"]
    assert "1. How could I devise an experiment to help solve that problem?" in text
    assert ("39. Let's make a step by step plan and implement it with good "
            "notion and explanation.") in text
    assert "SELF-DISCOVER" in text


def test_an_interrupt_mid_batch_keeps_every_output_that_finished(monkeypatch, capsys):
    from minx.tools import builtin_tools

    answers = iter(["noon", KeyboardInterrupt()])

    def call_function(name, arguments):
        answer = next(answers)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(builtin_tools, "call_function", call_function)
    repl = _repl(script=[_Stream(_completed_events(output=[_fc_item("c1"), _fc_item("c2")]))])
    assert engine.run_turn(repl, list(PENDING)) is False
    outputs = {i["call_id"]: i["output"] for i in repl.state.history if i.get("type") == "function_call_output"}
    assert outputs == {"c1": "noon", "c2": "interrupted by the user before this call finished"}
    assert "kept in context" in capsys.readouterr().out


def test_a_crashing_executor_answers_its_own_call_and_the_turn_goes_on(monkeypatch, capsys):
    from minx.tools import executors

    def crash(item, settings):
        raise RuntimeError("executor bug")

    monkeypatch.setattr(executors, "_function_call", crash)
    repl = _repl(script=[
        _Stream(_completed_events(output=[_fc_item("c3")])),
        _Stream(_completed_events(output=[_message("recovered")])),
    ])
    assert engine.run_turn(repl, list(PENDING)) is True
    output = next(i for i in repl.state.history if i.get("type") == "function_call_output")
    assert output == {"type": "function_call_output", "call_id": "c3", "output": "error: RuntimeError: executor bug"}
    assert "function_call failed: RuntimeError: executor bug" in capsys.readouterr().out


def test_a_required_tool_choice_binds_only_the_first_request():
    repl = _repl(script=[
        _Stream(_completed_events(output=[_fc_item()])),
        _Stream(_completed_events(output=[_message("done")])),
    ], tool_choice="required")
    engine.run_turn(repl, list(PENDING))
    first, second = repl.client.responses.calls
    assert first["tool_choice"] == "required"
    assert "tool_choice" not in second  # forcing another call would loop the turn forever


def test_sampling_rides_only_an_explicit_effort_none():
    # an omitted effort is the model default, a reasoning effort on gpt-6, which rejects temperature (verified live)
    s = Settings()
    s.temperature, s.top_p = 0.5, 0.9
    for effort, sent in ((None, False), ("xhigh", False), ("none", True)):
        s.effort = effort
        req = engine.build_request(s, StatelessState(), [])
        assert ("temperature" in req, "top_p" in req) == (sent, sent), effort


def _status_error(status, param):
    from openai import APIStatusError

    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    body = {"message": "bad", "type": "invalid_request_error", "param": param, "code": "invalid_value"}
    return APIStatusError("bad", response=httpx2.Response(status, request=request), body=body)


def test_a_refused_new_message_is_not_kept(capsys):
    # an unreadable image comes back as param "input", no index (verified live 2026-09-30)
    for param in ("input[1].content[1].image_url", "input"):
        repl = _repl(script=[_status_error(400, param)])
        assert engine.run_turn(repl, list(PENDING)) is False
        assert repl.state.history == ORIGINAL, param  # kept, it would fail every later request the same way
        out = capsys.readouterr().out
        assert "refused this message" in out and "kept in context" not in out


def test_a_rejection_that_is_not_the_new_message_keeps_it():
    for error in (
        _status_error(400, "input[0].content"),  # the history, not the new message
        _status_error(400, "temperature"),       # a setting
        _status_error(500, None),                # the server
    ):
        repl = _repl(script=[error])
        assert engine.run_turn(repl, list(PENDING)) is False
        assert repl.state.history == ORIGINAL + PENDING, error.param


def test_a_stream_without_a_terminal_event_says_so(capsys):
    repl = _repl(script=[_Stream([SimpleNamespace(type="response.output_text.delta", delta="half")])])
    assert engine.run_turn(repl, list(PENDING)) is False
    out = capsys.readouterr().out
    assert "the stream ended before the response finished" in out
    assert "half" in out
    assert repl.state.history == ORIGINAL + PENDING


def test_the_messages_of_one_reply_are_kept_apart():
    output = [_message("first", "m1"), _message("second", "m2")]
    repl = _repl(script=[_Stream(_completed_events(output=output, output_text="firstsecond"))])
    engine.run_turn(repl, list(PENDING))
    assert repl.transcript == [("minx", "first\n\nsecond")]


def test_the_stall_notice_covers_the_wait_for_response_headers(capsys):
    import time

    from minx.core import events

    class _SlowResponses(_FakeResponses):
        def create(self, **kwargs):
            time.sleep(0.3)  # the server is thinking before its first byte
            return super().create(**kwargs)

    repl = _repl(stall_notice_seconds=0.05)
    repl.client.responses = _SlowResponses([_Stream(_completed_events(output=[_message("hi")]))])
    engine.run_turn(repl, list(PENDING))
    out = capsys.readouterr().out
    assert any(line in out for line in events._STALL_LINES)


def test_no_exit_path_sets_compact_pending():
    for script in (
        [_Stream(raises=KeyboardInterrupt())],
        [_Stream([SimpleNamespace(type="error", code="x", message="boom")])],
        [_Stream(_completed_events(output=[_fc_item()])), KeyboardInterrupt()],
    ):
        repl = _repl(script=script)
        engine.run_turn(repl, list(PENDING))
        assert repl.compact_pending is False  # only mid-turn overflow may arm it
