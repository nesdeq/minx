"""Auto-compaction: window lookup, overflow detection, threshold and forced paths, and run_turn's overflow recovery."""

import json
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIConnectionError, APIError, APIStatusError

from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import Settings, window_for
from minx.tools import clienttools, executors


class _Item:
    """Response output item stand-in: attribute access plus model_dump."""

    def __init__(self, payload):
        self.__dict__.update(payload)
        self._payload = payload

    def model_dump(self, **kwargs):
        return dict(self._payload)


def _usage(input_tokens, output_tokens):
    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=0),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )


class _FakeResponses:
    """Scripted responses.create (streams or exceptions) plus responses.compact."""

    def __init__(self, script=()):
        self.script = list(script)
        self.calls = []
        self.compact_calls = []
        self.compact_result = SimpleNamespace(
            output=[_Item({"role": "user", "content": "compacted summary"})],
            usage=_usage(700, 77),
        )
        self.compact_error = None

    def create(self, **kwargs):
        self.calls.append(kwargs)
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action

    def compact(self, **kwargs):
        self.compact_calls.append(kwargs)
        if self.compact_error is not None:
            raise self.compact_error
        return self.compact_result


def _repl(script=(), state=None, **settings_overrides):
    settings = Settings()
    for key, value in settings_overrides.items():
        setattr(settings, key, value)
    client = SimpleNamespace(responses=_FakeResponses(script))
    return engine.Repl(client, settings, state or StatelessState(), SessionUsage())


def _overflow_error(message="Your input exceeds the context window of this model.",
                    status=400, code="context_length_exceeded"):
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx2.Response(status, request=request)
    body = {"code": code} if code else None
    return APIStatusError(message, response=response, body=body)


def _completed_stream(output=(), usage=None):
    response = SimpleNamespace(status="completed", output=list(output), output_text="", usage=usage)
    return [SimpleNamespace(type="response.completed", response=response)]


def test_window_for_exact_snapshot_and_unknown():
    assert window_for("gpt-5.1") == 400_000
    assert window_for("gpt-5.1-2026-03-01") == 400_000
    assert window_for("gpt-5.4") == 1_050_000
    assert window_for("mystery-model") is None


def test_is_context_overflow_detection():
    assert engine._is_context_overflow(_overflow_error())
    assert engine._is_context_overflow(_overflow_error(code=None))  # message match
    assert engine._is_context_overflow(
        _overflow_error(message="maximum context length is 400000 tokens", code=None)
    )
    assert not engine._is_context_overflow(
        _overflow_error(message="invalid parameter", code=None)
    )
    assert not engine._is_context_overflow(_overflow_error(status=429))


def test_overflow_text_fallback_is_visible(capsys):
    # the English-wording fallback is not contractual, so detecting through it must be visible
    assert engine._is_context_overflow(_overflow_error(code=None))
    assert "no structured error code" in capsys.readouterr().out
    assert engine._is_context_overflow(_overflow_error())  # code path stays silent
    assert "no structured error code" not in capsys.readouterr().out


def test_compact_history_swaps_and_resets_counter():
    repl = _repl()
    repl.state.history = [{"role": "user", "content": f"m{i}"} for i in range(4)]
    repl.last_context_tokens = 300_000
    before, after, used = engine.compact_history(repl)
    assert (before, after, used) == (4, 1, 777)
    assert repl.state.history == [{"role": "user", "content": "compacted summary"}]
    assert repl.last_context_tokens == 0
    # the compaction is an API call like any other, so /usage and the exit summary count it
    assert (repl.usage.calls, repl.usage.input_tokens, repl.usage.output_tokens) == (1, 700, 77)
    assert repl.usage.cost > 0


def test_compaction_sees_the_instructions_every_turn_carries():
    # the digest and the working directory ride the instructions, and the cache key keeps the call on the session's cache
    repl = _repl(memory_digest="- lives in Berlin")
    repl.state.history = [{"role": "user", "content": "old"}]
    engine.compact_history(repl)
    sent = repl.client.responses.compact_calls[0]
    assert sent["instructions"] == engine.instructions(repl.settings)
    assert "- lives in Berlin" in sent["instructions"]
    assert sent["prompt_cache_key"] == repl.settings.cache_key
    assert sent["prompt_cache_retention"] == repl.settings.cache_retention


def test_compaction_drops_an_image_call_as_commit_does():
    repl = _repl()
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.client.responses.compact_result = SimpleNamespace(
        output=[_Item({"role": "user", "content": "summary"}),
                _Item({"type": "image_generation_call", "id": "ig1", "result": "AAA"})],
        usage=_usage(3, 2),
    )
    engine.compact_history(repl)
    assert repl.state.history == [{"role": "user", "content": "summary"}]


def test_an_overflow_with_no_history_blames_the_message(capsys):
    repl = _repl(script=[_overflow_error()])
    engine.run_turn(repl, [{"role": "user", "content": "giant paste"}])
    out = capsys.readouterr().out
    assert "this message alone exceeds the context window, so it is not kept" in out
    assert "/compact or /new" not in out  # there is nothing to compact
    assert repl.client.responses.compact_calls == []
    # kept, the message would ride every later request and overflow each one
    assert repl.state.history == []
    assert "kept in context" not in out


def test_a_message_that_overflowed_alone_is_not_sent_again_with_the_next():
    repl = _repl(script=[_overflow_error(), _completed_stream()])
    engine.run_turn(repl, [{"role": "user", "content": "giant paste"}])
    engine.run_turn(repl, [{"role": "user", "content": "small"}])
    assert repl.client.responses.calls[1]["input"] == [{"role": "user", "content": "small"}]
    assert repl.state.history == [{"role": "user", "content": "small"}]


def test_maybe_auto_compact_triggers_at_threshold():
    # the model is pinned so the arithmetic holds whatever DEFAULT_MODEL is
    repl = _repl(model="gpt-5.1")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 330_000  # >= 0.8 * 400k
    engine.maybe_auto_compact(repl)
    assert len(repl.client.responses.compact_calls) == 1
    assert repl.state.history == [{"role": "user", "content": "compacted summary"}]


def test_maybe_auto_compact_noop_below_threshold():
    repl = _repl(model="gpt-5.4")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 839_999  # < 0.8 * 1,050k
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []


def test_the_fraction_never_waits_past_the_input_the_model_takes():
    # gpt-5.4-mini takes 272,000 of its 400,000 as input: at 0.8 of the window the request would already have failed
    repl = _repl(model="gpt-5.4-mini")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 271_999
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []
    repl.last_context_tokens = 272_000
    engine.maybe_auto_compact(repl)
    assert len(repl.client.responses.compact_calls) == 1


def test_maybe_auto_compact_disabled_by_zero_threshold():
    repl = _repl(model="gpt-5.1", auto_compact_threshold=0.0)
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 399_000
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []


def test_maybe_auto_compact_noop_for_unknown_model():
    repl = _repl(model="mystery-model")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 999_999
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []


def test_a_token_bound_arms_compaction_whatever_the_model_and_its_window(capsys):
    # a fraction of the window moves with every model change; a count given in tokens does not
    for model, said in (("gpt-5.1", "(25,000 of 400,000 token window)"), ("mystery-model", "(25,000 tokens)")):
        repl = _repl(model=model, auto_compact_tokens=25_000)
        repl.state.history = [{"role": "user", "content": "old"}]
        repl.last_context_tokens = 24_999
        engine.maybe_auto_compact(repl)
        assert repl.client.responses.compact_calls == [], model
        repl.last_context_tokens = 25_000
        engine.maybe_auto_compact(repl)
        assert len(repl.client.responses.compact_calls) == 1, model
        assert said in capsys.readouterr().out


def test_a_zero_fraction_still_turns_a_token_bound_off():
    repl = _repl(model="gpt-5.1", auto_compact_tokens=1_000, auto_compact_threshold=0.0)
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 399_000
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []


def test_a_token_bound_keeps_an_unknown_model_compacting():
    s = Settings(model="mystery-model", auto_compact_tokens=25_000)
    assert s.model_data_notes() == ["costs will not be estimated (no price data)"]


def test_maybe_auto_compact_forced_ignores_threshold():
    repl = _repl()
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.compact_pending = True
    repl.last_context_tokens = 0
    engine.maybe_auto_compact(repl)
    assert len(repl.client.responses.compact_calls) == 1
    assert repl.compact_pending is False


def test_maybe_auto_compact_failure_keeps_history(capsys):
    repl = _repl(model="gpt-5.1")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 330_000  # >= 0.8 * 400k
    repl.client.responses.compact_error = APIConnectionError(
        request=httpx2.Request("POST", "https://api.openai.com/v1/responses")
    )
    engine.maybe_auto_compact(repl)
    assert repl.state.history == [{"role": "user", "content": "old"}]
    assert "auto-compact failed" in capsys.readouterr().out


def test_run_turn_first_call_overflow_compacts_and_retries():
    repl = _repl(script=[_overflow_error(), _completed_stream()])
    repl.state.history = [{"role": "user", "content": "old"}]
    pending = [{"role": "user", "content": "hi"}]
    engine.run_turn(repl, pending)
    fake = repl.client.responses
    assert len(fake.compact_calls) == 1
    assert len(fake.calls) == 2
    # retry was built from the compacted history plus the original message
    assert fake.calls[1]["input"] == [
        {"role": "user", "content": "compacted summary"},
        {"role": "user", "content": "hi"},
    ]
    # the retried turn committed: compacted item + user message in history
    assert repl.state.history[0] == {"role": "user", "content": "compacted summary"}
    assert repl.state.history[1] == {"role": "user", "content": "hi"}


def test_run_turn_retry_happens_at_most_once(capsys):
    repl = _repl(script=[_overflow_error(), _overflow_error()])
    repl.state.history = [{"role": "user", "content": "old"}]
    engine.run_turn(repl, [{"role": "user", "content": "giant paste"}])
    fake = repl.client.responses
    assert len(fake.compact_calls) == 1  # no compact loop
    assert len(fake.calls) == 2
    out = capsys.readouterr().out
    assert "still over the context window after compaction, so this message is not kept" in out
    assert "kept in context" not in out
    # the compacted thread stays; the message that still overflowed it does not join
    assert repl.state.history == [{"role": "user", "content": "compacted summary"}]


def test_run_turn_overflow_without_autocompact_only_hints(capsys):
    repl = _repl(script=[_overflow_error()], auto_compact_threshold=0.0)
    repl.state.history = [{"role": "user", "content": "old"}]
    engine.run_turn(repl, [{"role": "user", "content": "hi"}])
    fake = repl.client.responses
    assert fake.compact_calls == []
    assert "/compact or /new" in capsys.readouterr().out
    # the failed turn's message is preserved, not erased
    assert repl.state.history == [
        {"role": "user", "content": "old"},
        {"role": "user", "content": "hi"},
    ]


def test_run_turn_midturn_overflow_preserves_turn_and_flags():
    call = _Item({
        "type": "function_call", "id": "fc1", "call_id": "c1",
        "name": "get_local_time", "arguments": '{"timezone": null}',
    })
    repl = _repl(script=[_completed_stream(output=[call]), _overflow_error()])
    repl.state.history = [{"role": "user", "content": "old"}]
    engine.run_turn(repl, [{"role": "user", "content": "hi"}])
    fake = repl.client.responses
    # no inline compact mid-turn: pairing with the held tool outputs would break
    assert fake.compact_calls == []
    assert repl.compact_pending is True
    kinds = [i.get("type") or i.get("role") for i in repl.state.history]
    assert kinds == ["user", "user", "function_call", "function_call_output"]  # preserved
    # the between-turns hook then performs the forced compaction
    engine.maybe_auto_compact(repl)
    assert len(fake.compact_calls) == 1
    assert repl.compact_pending is False
    assert repl.state.history == [{"role": "user", "content": "compacted summary"}]


def test_run_turn_records_last_context_tokens():
    repl = _repl(script=[_completed_stream(usage=_usage(100, 10))])
    engine.run_turn(repl, [{"role": "user", "content": "hi"}])
    assert repl.last_context_tokens == 110


def test_a_compaction_that_fails_during_the_retry_keeps_the_turn(capsys):
    repl = _repl(script=[_overflow_error()])
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.client.responses.compact_error = APIConnectionError(
        request=httpx2.Request("POST", "https://api.openai.com/v1/responses/compact")
    )
    assert engine.run_turn(repl, [{"role": "user", "content": "hi"}]) is False
    assert len(repl.client.responses.calls) == 1  # no retry without a compacted history
    assert repl.state.history == [{"role": "user", "content": "old"}, {"role": "user", "content": "hi"}]
    assert repl.compact_pending is False
    assert "compact failed" in capsys.readouterr().out


def _overflow_streams(*before):
    """The three ways a stream answered 200 reports the overflow: the SDK's exception, a bare error event, a failed response."""
    said = {"code": "context_length_exceeded", "param": "input",
            "message": "Your input exceeds the context window of this model."}

    def raised():
        yield from before
        raise APIError(said["message"], httpx2.Request("POST", "https://api.openai.com/v1/responses"), body=said)

    failed = SimpleNamespace(status="failed", output=[], usage=None, error=SimpleNamespace(**said))
    return (
        raised(),
        [*before, SimpleNamespace(type="error", **said)],
        [*before, SimpleNamespace(type="response.failed", response=failed)],
    )


def test_an_overflow_reported_inside_the_stream_compacts_and_retries():
    for stream in _overflow_streams():
        repl = _repl(script=[stream, _completed_stream()])
        repl.state.history = [{"role": "user", "content": "old"}]
        assert engine.run_turn(repl, [{"role": "user", "content": "hi"}]) is True
        fake = repl.client.responses
        assert len(fake.compact_calls) == 1
        assert fake.calls[1]["input"] == [{"role": "user", "content": "compacted summary"}, {"role": "user", "content": "hi"}]


def test_an_overflow_once_the_response_began_compacts_between_turns_instead():
    # a retry would run the response's hosted calls a second time
    began = SimpleNamespace(type="response.output_item.added", item=SimpleNamespace(type="mcp_call", name="send"))
    for stream in _overflow_streams(began):
        repl = _repl(script=[stream])
        assert engine.run_turn(repl, [{"role": "user", "content": "hi"}]) is False
        fake = repl.client.responses
        assert (len(fake.calls), fake.compact_calls, repl.compact_pending) == (1, [], True)
        assert repl.state.history == [{"role": "user", "content": "hi"}]  # not blamed for what a hosted tool returned


def test_a_turn_that_drops_an_ephemeral_output_still_arms_compaction(monkeypatch):
    # the response before the output counted all an eviction leaves; at 0 a client that looks every turn would never compact
    look = {"type": "function", "name": "look", "description": "d", "strict": True, "ephemeral": True,
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}
    monkeypatch.setattr(clienttools, "ask", lambda name, args: "a frame")
    calls = [_Item({"type": "function_call", "id": f"fc{n}", "call_id": f"l{n}", "name": "look", "arguments": "{}"}) for n in (1, 2)]
    repl = _repl(script=[
        _completed_stream([calls[0]], _usage(1_900, 100)),
        _completed_stream([calls[1]], _usage(8_000, 100)),
        _completed_stream(usage=_usage(15_000, 100)),
    ], client_tools=[look], auto_compact_tokens=2_000)
    assert engine.run_turn(repl, [{"role": "user", "content": "hi"}]) is True
    assert repl.last_context_tokens == 2_000
    engine.maybe_auto_compact(repl)
    assert len(repl.client.responses.compact_calls) == 1


class _Bounded(_FakeResponses):
    """Compacts only what fits: a history still holding the huge output is refused as a request would be."""

    def compact(self, **kwargs):
        result = super().compact(**kwargs)
        if "huge" in json.dumps(kwargs["input"]):
            raise _overflow_error()
        return result


def test_a_history_too_large_to_compact_is_compacted_without_its_last_outputs(capsys):
    # what overflowed the request overflows its compaction too, and the thread could never leave that state
    def call(n):
        return {"type": "function_call", "call_id": f"c{n}", "name": "read_file", "arguments": "{}"}

    def output(n, text):
        return {"type": "function_call_output", "call_id": f"c{n}", "output": text}

    history = [call(1), output(1, "kept"), call(2), call(3), output(2, "small"), output(3, "huge"), {"role": "user", "content": "hi"}]
    repl = _repl()
    repl.client.responses = _Bounded()
    repl.state.history = list(history)
    assert engine.compact_history(repl) == (7, 1, 777)
    assert repl.client.responses.compact_calls[1]["input"] == [
        *history[:4], output(2, executors.WITHHELD), output(3, executors.WITHHELD), history[6],
    ]
    assert repl.state.history == [{"role": "user", "content": "compacted summary"}]
    assert "without the last tool outputs" in capsys.readouterr().out


def test_a_compaction_with_no_output_to_leave_out_fails_once():
    repl = _repl()
    repl.client.responses = _Bounded()
    repl.state.history = [{"role": "user", "content": "huge"}]
    with pytest.raises(APIStatusError):
        engine.compact_history(repl)
    assert len(repl.client.responses.compact_calls) == 1
    assert repl.state.history == [{"role": "user", "content": "huge"}]


def test_ctrl_c_during_auto_compaction_leaves_the_history(capsys):
    repl = _repl(model="gpt-5.1")
    repl.state.history = [{"role": "user", "content": "old"}]
    repl.last_context_tokens = 330_000  # >= 0.8 * 400k
    repl.client.responses.compact_error = KeyboardInterrupt()
    try:
        engine.maybe_auto_compact(repl)
    except KeyboardInterrupt:
        pytest.fail("a Ctrl+C during compaction left maybe_auto_compact")
    assert repl.state.history == [{"role": "user", "content": "old"}]
    assert "auto-compact interrupted; history unchanged" in capsys.readouterr().out


def test_a_forced_compaction_of_an_empty_history_asks_nothing():
    repl = _repl()
    repl.compact_pending = True
    engine.maybe_auto_compact(repl)
    assert repl.client.responses.compact_calls == []
    assert repl.compact_pending is False
