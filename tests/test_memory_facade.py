"""The memory facade: configure fallback wrapping, disabled-state guards,
error-to-string conversion, and the auto-retention thread lifecycle that
flush() must drain before the backend closes."""

import time

import pytest

from minx import memory
from minx.memory.backends import FileMemory, MemoryBackendError
from minx.settings import Settings


class _FakeBackend:
    kind = "fake"

    def __init__(self, fail=None, slow=0.0):
        self.fail = fail
        self.slow = slow
        self.saved = []
        self.auto = []
        self.closed = False

    def _maybe_fail(self, op):
        if self.fail == op:
            raise RuntimeError(f"{op} exploded")

    def digest(self):
        return "- fake"

    def search(self, query, max_results):
        self._maybe_fail("search")
        return [f"hit for {query}"]

    def save(self, text, core):
        self._maybe_fail("save")
        self.saved.append((text, core))
        return "saved"

    def entries(self):
        self._maybe_fail("entries")
        return ["one"]

    def forget(self, target):
        self._maybe_fail("forget")
        return "removed 1"

    def auto_add(self, user_text, assistant_text):
        if self.slow:
            time.sleep(self.slow)
        self._maybe_fail("auto_add")
        self.auto.append((user_text, assistant_text))

    def close(self):
        self._maybe_fail("close")
        self.closed = True


def _settings(mode, tmp_path):
    s = Settings()
    s.memory = mode
    s.memory_dir = tmp_path
    return s


def test_configure_off_and_file(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_backend", None)
    memory.configure(_settings("off", tmp_path))
    assert memory.get() is None
    memory.configure(_settings("file", tmp_path))
    assert isinstance(memory.get(), FileMemory)


def test_configure_unknown_mode_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_backend", None)
    with pytest.raises(MemoryBackendError):
        memory.configure(_settings("cloud", tmp_path))


def test_configure_wraps_constructor_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_backend", None)

    class _Boom:
        def __init__(self, directory):
            raise RuntimeError("qdrant locked")

    monkeypatch.setattr(memory, "FileMemory", _Boom)
    with pytest.raises(MemoryBackendError) as exc:
        memory.configure(_settings("file", tmp_path))
    assert "qdrant locked" in str(exc.value)


def test_disabled_backend_guards(monkeypatch):
    monkeypatch.setattr(memory, "_backend", None)
    assert memory.tool_search("q", None) == "error: memory is disabled"
    assert memory.tool_save("x", False) == "error: memory is disabled"
    assert memory.forget("x") == "error: memory is disabled"
    assert memory.list_entries() == []
    memory.auto_add("u", "a")  # must be a silent no-op, not a crash


def test_tool_wrappers_route_and_stringify_errors(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("q", 3) == "hit for q"
    assert memory.tool_save("fact", True) == "saved"
    assert fake.saved == [("fact", True)]
    assert memory.list_entries() == ["one"]
    assert memory.forget("x") == "removed 1"

    failing = _FakeBackend(fail="search")
    monkeypatch.setattr(memory, "_backend", failing)
    assert memory.tool_search("q", None).startswith("error: memory search failed: RuntimeError")
    failing.fail = "save"
    assert memory.tool_save("x", False).startswith("error: memory save failed")
    failing.fail = "forget"
    assert memory.forget("x").startswith("error: memory forget failed")
    failing.fail = "entries"
    assert memory.list_entries()[0].startswith("error: memory list failed")


def test_empty_search_reports_no_matches(monkeypatch):
    fake = _FakeBackend()
    fake.search = lambda q, m: []
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("q", None) == "no matching memories"


def test_auto_add_runs_in_background_and_flush_drains(monkeypatch):
    fake = _FakeBackend(slow=0.05)
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("user text", "assistant text")
    memory.flush()  # joins the worker, then closes the backend
    assert fake.auto == [("user text", "assistant text")]
    assert fake.closed
    assert not any(t.is_alive() for t in memory._auto_threads)


def test_auto_worker_failure_warns_not_raises(monkeypatch, capsys):
    fake = _FakeBackend(fail="auto_add")
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("u", "a")
    for thread in list(memory._auto_threads):
        thread.join()
    assert "auto-memory failed" in capsys.readouterr().out


def test_flush_survives_close_failure(monkeypatch, capsys):
    fake = _FakeBackend(fail="close")
    monkeypatch.setattr(memory, "_backend", fake)
    memory.flush()
    assert "memory close failed" in capsys.readouterr().out


def test_flush_abandons_hung_writes_after_deadline(monkeypatch, capsys):
    fake = _FakeBackend(slow=0.5)
    monkeypatch.setattr(memory, "_backend", fake)
    monkeypatch.setattr(memory, "FLUSH_JOIN_SECONDS", 0.05)
    memory.auto_add("u", "a")
    memory.flush()  # must return promptly, not wait the full 0.5s write
    assert "abandoned" in capsys.readouterr().out
    for thread in list(memory._auto_threads):  # drain so no test bleeds over
        thread.join(2)


def test_interactive_ops_report_busy_instead_of_freezing(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    monkeypatch.setattr(memory, "LOCK_WAIT_SECONDS", 0.05)
    assert memory._lock.acquire()  # simulate a write in flight
    try:
        assert "memory is busy" in memory.tool_search("q", None)
        assert "memory is busy" in memory.tool_save("x", False)
        assert "memory is busy" in memory.forget("x")
        assert "memory is busy" in memory.list_entries()[0]
    finally:
        memory._lock.release()
    assert memory.tool_search("q", None) == "hit for q"  # lock released: works
