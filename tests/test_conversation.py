"""State strategy tests: commit ordering and interrupt rollback."""

from types import SimpleNamespace

from minx.core.conversation import ChainState, StatelessState


def _response(response_id: str):
    return SimpleNamespace(id=response_id, output=[])


def test_chain_commit_and_rollback():
    state = ChainState()
    state.commit([], _response("resp_1"))
    snap = state.snapshot()
    state.commit([], _response("resp_2"))
    assert state.last_id == "resp_2"
    state.restore(snap)
    assert state.last_id == "resp_1"


def test_chain_first_request_has_no_previous_id():
    state = ChainState()
    assert "previous_response_id" not in state.request_extras()
    state.commit([], _response("resp_1"))
    assert state.request_extras()["previous_response_id"] == "resp_1"


def test_stateless_commit_and_rollback():
    state = StatelessState()
    user = {"role": "user", "content": "hi"}
    state.commit([user], _response("resp_1"))
    snap = state.snapshot()
    state.commit([{"type": "function_call_output", "call_id": "c1", "output": "x"}],
                 _response("resp_2"))
    assert len(state.history) == 2
    state.restore(snap)
    assert state.history == [user]


def test_stateless_input_is_history_plus_pending():
    state = StatelessState()
    user = {"role": "user", "content": "hi"}
    state.commit([user], _response("resp_1"))
    pending = [{"role": "user", "content": "again"}]
    assert state.build_input(pending) == [user] + pending
    assert state.request_extras() == {"store": False}


class _Item:
    def __init__(self, payload):
        self._payload = payload

    def model_dump(self, **kwargs):
        return dict(self._payload)


def _img(item_id, result):
    return _Item({"type": "image_generation_call", "id": item_id,
                  "result": result, "status": "completed"})


def test_stateless_trims_older_image_on_resend_not_in_history():
    state = StatelessState()
    state.commit([{"role": "user", "content": "draw"}],
                 SimpleNamespace(id="r1", output=[_img("ig1", "AAA")]))
    state.commit([{"role": "user", "content": "again"}],
                 SimpleNamespace(id="r2", output=[_img("ig2", "BBB")]))
    sent = state.build_input([])
    images = [i for i in sent if i.get("type") == "image_generation_call"]
    assert "result" not in images[0]      # older image trimmed on the resend copy
    assert images[1]["result"] == "BBB"   # newest keeps its payload
    # Stored history is never mutated, so both payloads survive for rollback.
    stored = [i for i in state.history if i.get("type") == "image_generation_call"]
    assert stored[0]["result"] == "AAA" and stored[1]["result"] == "BBB"


def test_usage_counts_round_trips_without_usage_blocks():
    from minx.core.conversation import SessionUsage

    tally = SessionUsage()
    tally.add(None, "gpt-5.1", web_calls=1, images=2)  # failed/incomplete response
    assert tally.calls == 1  # the round trip happened and is counted
    assert tally.web_calls == 1 and tally.images == 2
    assert tally.cost_complete is False  # its tokens are unknown: estimate partial


def test_stateless_rollback_preserves_older_image_payload():
    # Regression: a mid-turn abort after a round that emits a new image plus a
    # local tool call must not lose a previously retained image's base64.
    state = StatelessState()
    state.commit([{"role": "user", "content": "draw A"}],
                 SimpleNamespace(id="r1", output=[_img("igA", "BASE64_A")]))
    snap = state.snapshot()
    state.commit(
        [{"role": "user", "content": "draw B and call a tool"}],
        SimpleNamespace(id="r2", output=[
            _img("igB", "BASE64_B"),
            _Item({"type": "function_call", "id": "fc", "call_id": "c1",
                   "name": "x", "arguments": "{}"}),
        ]),
    )
    state.restore(snap)  # round 2's create raised; engine rolls back
    igA = next(i for i in state.history if i.get("id") == "igA")
    assert igA["result"] == "BASE64_A"           # payload intact after rollback
    assert igA["result"] == state.build_input([])[-1]["result"]  # resent, not absent


def test_stateless_evicts_ephemeral_output():
    state = StatelessState()
    state.commit([{"role": "user", "content": "!news"}], _response("r1"))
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


def test_stateless_evict_ignores_unlisted_and_empty():
    state = StatelessState()
    state.history.append({"type": "function_call_output", "call_id": "keep", "output": "raw"})
    state.evict_ephemeral(set())      # no ids: nothing touched
    state.evict_ephemeral({"other"})  # id not present: nothing touched
    assert state.history[0]["output"] == "raw"
