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


def test_stateless_trims_older_image_payloads():
    state = StatelessState()
    first = SimpleNamespace(id="r1", output=[_Item(
        {"type": "image_generation_call", "id": "ig1", "result": "AAA", "status": "completed"})])
    second = SimpleNamespace(id="r2", output=[_Item(
        {"type": "image_generation_call", "id": "ig2", "result": "BBB", "status": "completed"})])
    state.commit([{"role": "user", "content": "draw"}], first)
    state.commit([{"role": "user", "content": "again"}], second)
    images = [i for i in state.history if i.get("type") == "image_generation_call"]
    assert "result" not in images[0]
    assert images[1]["result"] == "BBB"
