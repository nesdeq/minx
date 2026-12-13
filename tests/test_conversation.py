"""Stateless state: commit ordering, image-call dropping, alias dumps, usage tallies, and ephemeral eviction."""

from types import SimpleNamespace

from openai.types.responses import ResponseFunctionToolCall

from minx.core.conversation import StatelessState, dump_item


def _response(*output):
    return SimpleNamespace(output=list(output))


def test_stateless_commit_appends_sent_then_output():
    state = StatelessState()
    user = {"role": "user", "content": "hi"}
    state.commit([user], _response(_Item({"type": "message", "id": "m1"})))
    assert state.history == [user, {"type": "message", "id": "m1"}]
    state.commit([{"type": "function_call_output", "call_id": "c1", "output": "x"}], _response())
    assert len(state.history) == 3


def test_stateless_input_is_history_plus_pending():
    state = StatelessState()
    user = {"role": "user", "content": "hi"}
    state.commit([user], _response())
    pending = [{"role": "user", "content": "again"}]
    assert state.build_input(pending) == [user, *pending]


class _Item:
    def __init__(self, payload):
        self._payload = payload

    def model_dump(self, **kwargs):
        return dict(self._payload)


def _img(item_id, result):
    return _Item({"type": "image_generation_call", "id": item_id, "result": result,
                  "status": "completed", "action": "generate", "size": "1024x1024"})


def test_stateless_drops_image_calls_from_history():
    # store=false cannot round-trip one: the server 404s it as a stale reference and 400s on its action field
    state = StatelessState()
    state.commit(
        [{"role": "user", "content": "draw"}],
        _response(_Item({"type": "message", "id": "m1"}), _img("ig1", "AAA")),
    )
    assert not any(i.get("type") == "image_generation_call" for i in state.history)
    assert any(i.get("type") == "message" for i in state.history)
    assert not any(i.get("type") == "image_generation_call"
                   for i in state.build_input([]))


def test_a_dumped_item_uses_the_wire_names():
    # the SDK holds async as async_; resent under that name the API answers 400 (verified live)
    call = ResponseFunctionToolCall.model_validate({
        "type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}", "async": False,
    })
    dumped = dump_item(call)
    assert dumped["async"] is False
    assert "async_" not in dumped


def test_usage_counts_round_trips_without_usage_blocks():
    from minx.core.conversation import SessionUsage

    tally = SessionUsage()
    tally.add(None, "gpt-5.1", web_calls=1, images=2)  # failed/incomplete response
    assert tally.calls == 1  # the round trip happened and is counted
    assert tally.web_calls == 1 and tally.images == 2
    assert tally.cost_complete is False  # its tokens are unknown: estimate partial
    assert tally.unpriced == 1


def test_unpriced_calls_are_counted_so_a_client_can_tell_a_turn_was_priced_whole():
    from minx.core.conversation import SessionUsage

    usage = SimpleNamespace(
        input_tokens=1_000, output_tokens=100,
        input_tokens_details=SimpleNamespace(cached_tokens=0),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )
    tally = SessionUsage()
    tally.add(usage, "gpt-5.1", 0, 0)
    assert (tally.unpriced, tally.cost_complete) == (0, True)
    tally.add(usage, "mystery-model", 0, 0)  # no price entry
    tally.add(usage, "gpt-5.1", 0, 0, "flex")  # a tier the tables do not hold
    tally.add(None, "gpt-5.1", 0, 0)
    assert (tally.calls, tally.unpriced, tally.cost_complete) == (4, 3, False)


def test_usage_from_another_service_tier_counts_tokens_but_not_cost():
    from minx.core.conversation import SessionUsage

    usage = SimpleNamespace(
        input_tokens=1_000,
        output_tokens=100,
        input_tokens_details=SimpleNamespace(cached_tokens=200),
        output_tokens_details=SimpleNamespace(reasoning_tokens=30),
    )
    tally = SessionUsage()
    tally.add(usage, "gpt-5.1", 0, 0, "flex")  # the price tables hold the standard tier's rates
    assert (tally.calls, tally.input_tokens, tally.cached_tokens) == (1, 1_000, 200)
    assert (tally.output_tokens, tally.reasoning_tokens) == (100, 30)
    assert tally.cost == 0.0 and tally.cost_complete is False
    assert tally.summary().endswith("(partial)")
    standard = SessionUsage()
    standard.add(usage, "gpt-5.1", 0, 0, "default")
    assert standard.cost > 0 and standard.cost_complete is True


def test_stateless_evicts_ephemeral_output():
    state = StatelessState()
    state.commit([{"role": "user", "content": "!news"}], _response())
    state.history.append({"type": "function_call", "call_id": "n1", "name": "fetch_news"})
    state.history.append({"type": "function_call_output", "call_id": "n1",
                          "output": "Title: A\nTitle: B\n" * 100})
    state.evict_ephemeral({"n1"})
    out = next(i for i in state.history if i.get("type") == "function_call_output")
    assert "Title:" not in out["output"]           # the raw firehose is gone
    assert "dropped from history" in out["output"]  # replaced by a stub
    assert out["call_id"] == "n1"                   # still pairs its function_call
    assert any(i.get("type") == "function_call" and i.get("call_id") == "n1"
               for i in state.history)


def test_the_eviction_stub_holds_whether_or_not_a_reply_read_the_output():
    from minx.core.conversation import _EVICTED_STUB

    # an interrupted turn's output is stubbed with no reply to have summarized it
    assert "summarized" not in _EVICTED_STUB and "reply" not in _EVICTED_STUB
    assert "call the tool again" in _EVICTED_STUB


def test_stateless_evict_ignores_unlisted_and_empty():
    state = StatelessState()
    state.history.append({"type": "function_call_output", "call_id": "keep", "output": "raw"})
    state.evict_ephemeral(set())      # no ids: nothing touched
    state.evict_ephemeral({"other"})  # id not present: nothing touched
    assert state.history[0]["output"] == "raw"
