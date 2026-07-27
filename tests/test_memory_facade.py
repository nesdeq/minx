"""The memory facade: configure error wrapping, guard rails, error-to-string
conversion, the search retry, the digest listener, and the auto-retention
thread lifecycle that flush() must drain before the backend closes."""

import time

import pytest

from minx import memory
from minx.memory.backends import MemoryBackendError
from minx.settings import Settings


class _FakeBackend:
    def __init__(self, fail=None, slow=0.0):
        self.fail = fail
        self.slow = slow
        self.saved = []
        self.auto = []
        self.forgotten = []
        self.closed = False
        self.search_calls = 0

    def _maybe_fail(self, op):
        if self.fail == op:
            raise RuntimeError(f"{op} exploded")

    def digest(self):
        self._maybe_fail("digest")
        return "- fake"

    def search(self, query, max_results):
        self.search_calls += 1
        self._maybe_fail("search")
        return [f"hit for {query}"]

    def recent(self, max_results):
        self._maybe_fail("recent")
        return ["newest entry"]

    def save(self, text, core, replaces=None):
        self._maybe_fail("save")
        self.saved.append((text, core, replaces))
        return "saved"

    def entries(self):
        self._maybe_fail("entries")
        return ["one"]

    def forget(self, target):
        self._maybe_fail("forget")
        self.forgotten.append(target)
        return "deleted 1 memory"

    def auto_add(self, user_text, assistant_text):
        if self.slow:
            time.sleep(self.slow)
        self._maybe_fail("auto_add")
        self.auto.append((user_text, assistant_text))

    def close(self):
        self._maybe_fail("close")
        self.closed = True


class _FlakySearchBackend(_FakeBackend):
    """First search raises, the second succeeds: the transient-failure shape."""

    def search(self, query, max_results):
        self.search_calls += 1
        if self.search_calls == 1:
            raise RuntimeError("embedding endpoint hiccup")
        return [f"hit for {query}"]


def _settings(tmp_path):
    s = Settings()
    s.memory_dir = tmp_path
    return s


@pytest.fixture(autouse=True)
def _reset_listener():
    yield
    memory.set_digest_listener(None)


def test_configure_wraps_constructor_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_backend", None)

    class _Boom:
        def __init__(self, directory, user_id):
            raise RuntimeError("qdrant locked")

    monkeypatch.setattr(memory, "Mem0Memory", _Boom)
    with pytest.raises(MemoryBackendError) as exc:
        memory.configure(_settings(tmp_path))
    assert "qdrant locked" in str(exc.value)


def test_configure_builds_the_backend(monkeypatch, tmp_path):
    built = {}

    class _Fake:
        def __init__(self, directory, user_id):
            built["args"] = (directory, user_id)

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    settings = _settings(tmp_path)
    settings.memory_user = "u9"
    memory.configure(settings)
    assert built["args"] == (tmp_path, "u9")
    assert isinstance(memory.get(), _Fake)


def test_unconfigured_backend_guards(monkeypatch):
    monkeypatch.setattr(memory, "_backend", None)
    assert memory.tool_search("q", None) == "error: memory is disabled"
    assert memory.tool_save("x", False, None) == "error: memory is disabled"
    assert memory.forget("x") == "error: memory is disabled"
    assert memory.list_entries() == []
    assert memory.digest() is None
    memory.auto_add("u", "a")  # must be a silent no-op, not a crash


def test_tool_wrappers_route_and_stringify_errors(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("q", 3) == "hit for q"
    assert memory.tool_save("fact", True, "old text") == "saved"
    assert fake.saved == [("fact", True, "old text")]
    assert memory.list_entries() == ["one"]
    assert memory.forget("x") == "deleted 1 memory"

    failing = _FakeBackend(fail="search")
    monkeypatch.setattr(memory, "_backend", failing)
    assert memory.tool_search("q", None).startswith("error: memory search failed: RuntimeError")
    failing.fail = "save"
    assert memory.tool_save("x", False, None).startswith("error: memory save failed")
    failing.fail = "forget"
    assert memory.forget("x").startswith("error: memory forget failed")
    failing.fail = "entries"
    assert memory.list_entries()[0].startswith("error: memory list failed")


def test_search_retries_once_on_transient_failure(monkeypatch):
    flaky = _FlakySearchBackend()
    monkeypatch.setattr(memory, "_backend", flaky)
    assert memory.tool_search("q", None) == "hit for q"
    assert flaky.search_calls == 2  # first raised, retry answered


def test_search_error_after_retry_is_reported(monkeypatch):
    failing = _FakeBackend(fail="search")
    monkeypatch.setattr(memory, "_backend", failing)
    assert memory.tool_search("q", None).startswith("error: memory search failed")
    assert failing.search_calls == 2  # both attempts made


def test_empty_query_lists_recent_entries(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("", None) == "newest entry"
    assert memory.tool_search("   ", None) == "newest entry"
    assert fake.search_calls == 0  # never embedded; recent() answered


def test_empty_query_on_empty_store_says_so(monkeypatch):
    fake = _FakeBackend()
    fake.recent = lambda m: []
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("", None) == "no memories stored yet"


def test_empty_search_reports_no_matches(monkeypatch):
    fake = _FakeBackend()
    fake.search = lambda q, m: []
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("q", None) == "no matching memories"


def test_save_and_forget_push_the_digest_to_the_listener(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    seen = []
    memory.set_digest_listener(seen.append)
    memory.tool_save("fact", True, None)
    assert seen == ["- fake"]
    memory.forget("fact")
    assert seen == ["- fake", "- fake"]


def test_search_never_fires_the_digest_listener(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    seen = []
    memory.set_digest_listener(seen.append)
    memory.tool_search("q", None)
    assert seen == []


def test_digest_failure_after_save_keeps_the_save(monkeypatch, capsys):
    fake = _FakeBackend(fail="digest")
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_save("fact", True, None) == "saved"
    assert "memory digest refresh failed" in capsys.readouterr().out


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
    # No deadline: the write finishes because the call under it does. Only a
    # Ctrl+C abandons it, which is the user's decision rather than a guess.
    fake = _FakeBackend(slow=0.05)
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("u", "a")
    memory.flush()
    assert fake.auto == [("u", "a")]  # nothing dropped
    assert not any(t.is_alive() for t in memory._auto_threads)


def test_backend_access_is_serialized(monkeypatch):
    # Embedded Qdrant is not concurrency-safe, so every backend call holds the
    # module lock. The wait is unbounded: a guessed deadline could not tell a
    # slow write from a wedged one, and Ctrl+C breaks a blocking acquire.
    import threading

    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    concurrent = []
    inside = threading.Semaphore()

    def watched(query, max_results):
        entered = inside.acquire(blocking=False)
        concurrent.append(entered)
        time.sleep(0.02)
        if entered:
            inside.release()
        return ["hit"]

    fake.search = watched
    threads = [
        threading.Thread(target=memory.tool_search, args=("q", None)) for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(concurrent)  # never two inside the backend at once


def test_save_schema_requires_replaces_and_handler_forwards_it(monkeypatch):
    save_def = next(t for t in memory.TOOL_DEFINITIONS if t["name"] == "save_memory")
    assert sorted(save_def["parameters"]["required"]) == ["content", "core", "replaces"]
    assert save_def["parameters"]["properties"]["replaces"]["type"] == ["string", "null"]
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    memory.HANDLERS["save_memory"](
        {"content": "lives in Münster", "core": True, "replaces": "United States"}
    )
    assert fake.saved == [("lives in Münster", True, "United States")]
