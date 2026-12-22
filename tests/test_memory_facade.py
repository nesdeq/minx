"""The memory facade: error wrapping, guards, stringified errors, the digest listener, and flush draining or abandoning retention."""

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
        self.caps = []
        self.order = []  # every write, in the order it reached the store

    def _maybe_fail(self, op):
        if self.fail == op:
            raise RuntimeError(f"{op} exploded")

    def digest(self):
        self._maybe_fail("digest")
        return "- fake"

    def search(self, query, max_results):
        self.search_calls += 1
        self.caps.append(("search", max_results))
        self._maybe_fail("search")
        return [f"hit for {query}"]

    def recent(self, max_results):
        self.caps.append(("recent", max_results))
        self._maybe_fail("recent")
        return ["newest entry"]

    def save(self, text, core, replaces=None):
        if self.slow:
            time.sleep(self.slow)
        self._maybe_fail("save")
        self.saved.append((text, core, replaces))
        self.order.append(text)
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
        self.order.append(user_text)

    def close(self):
        self._maybe_fail("close")
        self.closed = True


def _settings(tmp_path):
    s = Settings()
    s.memory_dir = tmp_path
    return s


def test_configure_wraps_constructor_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(memory, "_backend", None)

    class _Boom:
        def __init__(self, directory, user_id):
            raise RuntimeError("qdrant locked")

    monkeypatch.setattr(memory, "Mem0Memory", _Boom)
    with pytest.raises(MemoryBackendError) as exc:
        memory.configure(_settings(tmp_path))
    assert "qdrant locked" in str(exc.value)


def test_configure_builds_the_backend_and_reads_its_digest_once(monkeypatch, tmp_path):
    built = {"reads": 0}

    class _Fake:
        def __init__(self, directory, user_id):
            built["args"] = (directory, user_id)

        def digest(self):
            built["reads"] += 1
            return "- core fact"

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    settings = _settings(tmp_path)
    settings.memory_user = "u9"
    memory.configure(settings)
    assert built["args"] == (tmp_path, "u9")
    assert isinstance(memory.get(), _Fake)
    assert memory.digest() == "- core fact"
    assert built["reads"] == 1  # startup scans the collection once, not again for the prompt


def test_a_first_digest_that_fails_stops_startup(monkeypatch, tmp_path):
    # with no earlier digest to keep, going on would start the session as if memory were empty
    class _Fake:
        def __init__(self, directory, user_id):
            pass

        def digest(self):
            raise RuntimeError("store unreadable")

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    with pytest.raises(MemoryBackendError, match="digest failed to load: RuntimeError: store unreadable"):
        memory.configure(_settings(tmp_path))


def test_a_first_digest_that_fails_closes_the_store_it_opened(monkeypatch, tmp_path):
    # cli exits without a flush, so a store left in _backend would stay open to the end of the process
    closed = []

    class _Fake:
        def __init__(self, directory, user_id):
            pass

        def digest(self):
            raise RuntimeError("store unreadable")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    with pytest.raises(MemoryBackendError, match="digest failed to load"):
        memory.configure(_settings(tmp_path))
    assert closed == [True]
    assert memory.get() is None


def test_ctrl_c_during_the_first_digest_closes_the_store_and_stays_an_interrupt(monkeypatch, tmp_path):
    # the read scans the whole collection, so the interrupt can land in it; cli exits 130 without a flush
    closed = []

    class _Fake:
        def __init__(self, directory, user_id):
            pass

        def digest(self):
            raise KeyboardInterrupt

        def close(self):
            closed.append(True)

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    with pytest.raises(KeyboardInterrupt):
        memory.configure(_settings(tmp_path))
    assert closed == [True]
    assert memory.get() is None


def test_a_close_that_fails_does_not_mask_the_digest_failure(monkeypatch, tmp_path):
    class _Fake:
        def __init__(self, directory, user_id):
            pass

        def digest(self):
            raise RuntimeError("store unreadable")

        def close(self):
            raise OSError("close exploded")

    monkeypatch.setattr(memory, "Mem0Memory", _Fake)
    with pytest.raises(MemoryBackendError, match="digest failed to load: RuntimeError: store unreadable"):
        memory.configure(_settings(tmp_path))
    assert memory.get() is None


def test_reload_digest_reads_fresh_under_the_lock_and_keeps_it(monkeypatch):
    held = []

    class _Watching(_FakeBackend):
        def digest(self):
            held.append(memory._lock.locked())
            return super().digest()

    monkeypatch.setattr(memory, "_backend", _Watching())
    monkeypatch.setattr(memory, "_last_digest", "- stale")
    assert memory.reload_digest() == "- fake"
    assert memory._last_digest == "- fake"
    assert held == [True]


def test_reload_digest_raises_when_the_read_fails_and_keeps_the_last_one(monkeypatch):
    monkeypatch.setattr(memory, "_backend", _FakeBackend(fail="digest"))
    monkeypatch.setattr(memory, "_last_digest", "- last")
    with pytest.raises(RuntimeError, match="digest exploded"):
        memory.reload_digest()
    assert memory._last_digest == "- last"
    assert memory._lock.acquire(blocking=False)  # released on the way out
    memory._lock.release()


def test_reload_digest_with_no_backend_is_none(monkeypatch):
    monkeypatch.setattr(memory, "_backend", None)
    assert memory.reload_digest() is None


def test_digest_hands_back_the_last_read_without_touching_the_store(monkeypatch, capsys):
    monkeypatch.setattr(memory, "_backend", _FakeBackend(fail="digest"))  # any read would raise
    monkeypatch.setattr(memory, "_last_digest", "- last")
    assert memory.digest() == "- last"
    assert capsys.readouterr().out == ""


def test_unconfigured_backend_guards(monkeypatch):
    monkeypatch.setattr(memory, "_backend", None)
    error = "error: the memory store is not open"
    assert memory.tool_search("q", None) == error
    assert memory.save("x", False, None) == error
    assert memory._writes == []  # nothing queued for a store that is not there
    assert memory.forget("x") == error
    assert memory.list_entries() == [error]  # an empty list would read as an empty archive
    assert memory.digest() is None
    memory.auto_add("u", "a")  # must be a silent no-op, not a crash


def test_tool_wrappers_route_and_stringify_errors(monkeypatch, capsys, drain):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    assert memory.tool_search("q", 3) == "hit for q"
    assert memory.save("fact", True, "old text") == "saving to the core digest, replacing entries that contain 'old text'"
    assert memory.save("note", False, None) == "saving to the archive"
    drain()
    assert fake.saved == [("fact", True, "old text"), ("note", False, None)]
    assert "memory: saved" in capsys.readouterr().out  # the result, once the write lands
    assert memory.list_entries() == ["one"]
    assert memory.forget("x") == "deleted 1 memory"

    failing = _FakeBackend(fail="search")
    monkeypatch.setattr(memory, "_backend", failing)
    assert memory.tool_search("q", None).startswith("error: memory search failed: RuntimeError")
    failing.fail = "save"
    memory.save("x", False, None)
    drain()
    assert "memory save failed: RuntimeError: save exploded" in capsys.readouterr().out
    failing.fail = "forget"
    assert memory.forget("x").startswith("error: memory forget failed")
    failing.fail = "entries"
    assert memory.list_entries()[0].startswith("error: memory list failed")


def test_the_result_cap_reaches_the_backend_from_both_entry_points(monkeypatch):
    # recent() returns every entry when the cap is lost, so a dropped cap would dump the archive into context
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    memory.tool_search("q", 3)
    memory.tool_search("", 3)
    memory.HANDLERS["search_memory"]({"query": "q", "max_results": 4})
    memory.HANDLERS["search_memory"]({"query": "", "max_results": 4})
    assert fake.caps == [("search", 3), ("recent", 3), ("search", 4), ("recent", 4)]


def test_a_failed_search_is_reported_once_without_a_retry_of_our_own(monkeypatch):
    # mem0's OpenAI client already retries a transient failure; any other would fail the same twice under the lock
    failing = _FakeBackend(fail="search")
    monkeypatch.setattr(memory, "_backend", failing)
    assert memory.tool_search("q", None).startswith("error: memory search failed")
    assert failing.search_calls == 1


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


def test_save_and_forget_push_the_digest_to_the_listener(monkeypatch, drain):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    seen = []
    memory.set_digest_listener(seen.append)
    memory.save("fact", True, None)
    drain()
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


def test_digest_failure_after_save_keeps_the_save(monkeypatch, capsys, drain):
    fake = _FakeBackend(fail="digest")
    monkeypatch.setattr(memory, "_backend", fake)
    memory.save("fact", True, None)
    drain()
    out = capsys.readouterr().out
    assert "memory digest refresh failed" in out and "memory: saved" in out
    assert fake.saved == [("fact", True, None)]


def test_a_save_returns_before_the_store_is_written(monkeypatch, drain):
    # the model's turn and the user's prompt never wait on mem0's embedding call
    fake = _FakeBackend(slow=0.2)
    monkeypatch.setattr(memory, "_backend", fake)
    started = time.monotonic()
    assert memory.HANDLERS["save_memory"]({"content": "likes tea", "core": True, "replaces": None}) == "saving to the core digest"
    assert time.monotonic() - started < fake.slow and fake.saved == []
    drain()
    assert fake.saved == [("likes tea", True, None)]


def test_writes_land_in_the_order_they_were_asked_for(monkeypatch, drain):
    # a correction must never land before the fact it replaces, however long the first write takes
    fake = _FakeBackend(slow=0.05)
    monkeypatch.setattr(memory, "_backend", fake)
    memory.save("lives in Berlin", True, None)
    memory.auto_add("extracted", "reply")
    memory.save("lives in Hamburg", True, "Berlin")
    drain()
    assert fake.order == ["lives in Berlin", "extracted", "lives in Hamburg"]


def test_a_forget_waits_for_the_writes_asked_before_it(monkeypatch):
    # run at once, it would look before a save queued a moment ago had landed, delete nothing, and the fact would land after it
    class _Recording(_FakeBackend):
        def forget(self, target):
            self.order.append(f"forget {target}")
            return super().forget(target)

    fake = _Recording(slow=0.05)
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("extracted", "reply")
    memory.save("lives in Berlin", True, None)
    assert memory.forget("Berlin") == "deleted 1 memory"
    assert fake.order == ["extracted", "lives in Berlin", "forget Berlin"]


def test_auto_add_runs_in_background_and_flush_drains(monkeypatch):
    fake = _FakeBackend(slow=0.05)
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("user text", "assistant text")
    memory.save("fact", False, None)
    memory.flush()  # joins the writes, then closes the backend
    assert fake.auto == [("user text", "assistant text")] and fake.saved == [("fact", False, None)]
    assert fake.closed
    assert not any(t.is_alive() for t in memory._writes)


def test_write_threads_are_daemons_and_finished_ones_are_dropped(monkeypatch):
    # a daemon dies with the process, so a write Ctrl+C abandoned cannot hold up interpreter exit
    monkeypatch.setattr(memory, "_backend", _FakeBackend())
    memory.auto_add("u1", "a1")
    first = memory._writes[0]
    first.join()
    assert first.daemon
    memory.auto_add("u2", "a2")
    assert memory._writes[0] is not first and len(memory._writes) == 1
    memory._writes[0].join()


def test_auto_worker_failure_warns_not_raises(monkeypatch, capsys, drain):
    fake = _FakeBackend(fail="auto_add")
    monkeypatch.setattr(memory, "_backend", fake)
    memory.auto_add("u", "a")
    drain()
    assert "auto-memory failed" in capsys.readouterr().out


def test_flush_survives_close_failure(monkeypatch, capsys):
    fake = _FakeBackend(fail="close")
    monkeypatch.setattr(memory, "_backend", fake)
    memory.flush()
    assert "memory close failed" in capsys.readouterr().out


def test_a_flushed_backend_is_gone(monkeypatch):
    # closed, it would answer later calls with SQLite's errors instead of the plain guard
    monkeypatch.setattr(memory, "_backend", _FakeBackend())
    memory.flush()
    assert memory.get() is None
    assert memory.tool_search("q", None) == "error: the memory store is not open"


class _Stuck:
    """A retention thread still inside its write: alive, and Ctrl+C lands while it is joined."""

    def is_alive(self):
        return True

    def join(self):
        raise KeyboardInterrupt


def test_ctrl_c_during_the_flush_abandons_without_waiting_for_the_lock(monkeypatch, capsys):
    # the abandoned write holds the lock; closing under it would wait for that write after all
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    monkeypatch.setattr(memory, "_writes", [_Stuck()])
    assert memory._lock.acquire()
    try:
        memory.flush()  # returns at once: never blocks on the held lock
    finally:
        memory._lock.release()
    assert not fake.closed  # process exit closes the store instead
    assert memory.get() is None
    assert "1 memory write(s) abandoned" in capsys.readouterr().out


def test_ctrl_c_during_the_close_is_an_abandon_not_a_crash(monkeypatch, capsys):
    class _Hanging(_FakeBackend):
        def close(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(memory, "_backend", _Hanging())
    memory.flush()
    assert "memory close abandoned" in capsys.readouterr().out
    assert memory._lock.acquire(blocking=False)  # released on the way out
    memory._lock.release()


def test_a_save_that_fails_midway_still_refreshes_and_pushes_the_digest(monkeypatch, capsys, drain):
    # the add may have landed before the failure; a stale digest would keep the old fact in the instructions
    class _Midway(_FakeBackend):
        def save(self, text, core, replaces=None):
            self.saved.append((text, core, replaces))
            raise RuntimeError("delete failed after the add")

    fake = _Midway()
    monkeypatch.setattr(memory, "_backend", fake)
    seen = []
    memory.set_digest_listener(seen.append)
    memory.save("fact", True, "old")
    drain()
    assert "memory save failed: RuntimeError: delete failed after the add" in capsys.readouterr().out
    assert seen == ["- fake"]

    def forget_midway(target):
        raise RuntimeError("delete failed after the first victim")

    fake.forget = forget_midway
    assert memory.forget("x").startswith("error: memory forget failed")
    assert seen == ["- fake", "- fake"]


def test_ctrl_c_in_a_forget_still_pushes_the_digest(monkeypatch):
    # what it deleted before the interrupt would otherwise ride the instructions of every later request
    class _Interrupted(_FakeBackend):
        def forget(self, target):
            raise KeyboardInterrupt

    monkeypatch.setattr(memory, "_backend", _Interrupted())
    seen = []
    memory.set_digest_listener(seen.append)
    with pytest.raises(KeyboardInterrupt):
        memory.forget("x")
    assert seen == ["- fake"]


def test_backend_access_is_serialized(monkeypatch):
    # embedded Qdrant is not concurrency-safe, so every backend call holds the lock, which Ctrl+C can break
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


def test_activity_reads_the_stores_counts_and_the_models_it_is_configured_with(monkeypatch):
    from minx.memory.backends import EMBEDDING_MODEL, LLM_CONFIG

    fake = _FakeBackend()
    fake.searches, fake.saves, fake.extractions = 3, 2, 1
    monkeypatch.setattr(memory, "_backend", fake)
    models = {"llm_model": LLM_CONFIG["model"], "embedding_model": EMBEDDING_MODEL}
    assert memory.activity() == {"searches": 3, "saves": 2, "extractions": 1, **models}
    monkeypatch.setattr(memory, "_backend", None)
    assert memory.activity() == {"searches": 0, "saves": 0, "extractions": 0, **models}


def test_the_search_schema_says_an_empty_query_has_no_cap_by_default():
    # Mem0Memory.recent returns every entry when max_results is null, so the description must not promise a default
    search_def = next(t for t in memory.TOOL_DEFINITIONS if t["name"] == "search_memory")
    described = search_def["parameters"]["properties"]["max_results"]["description"]
    assert "empty query uncapped" in described and "backend default" not in described


def test_save_schema_requires_replaces_and_handler_forwards_it(monkeypatch, drain):
    save_def = next(t for t in memory.TOOL_DEFINITIONS if t["name"] == "save_memory")
    assert sorted(save_def["parameters"]["required"]) == ["content", "core", "replaces"]
    assert save_def["parameters"]["properties"]["replaces"]["type"] == ["string", "null"]
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    memory.HANDLERS["save_memory"](
        {"content": "lives in Münster", "core": True, "replaces": "United States"}
    )
    drain()
    assert fake.saved == [("lives in Münster", True, "United States")]
