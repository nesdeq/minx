"""Mem0Memory against a faked mem0 client: tiers, the digest, replaces, listing, id: forget, the purge, construction; mem0 itself is live-tested."""

import os
import sqlite3
import sys
import threading
import time
from types import ModuleType, SimpleNamespace

import pytest

from minx.memory import backends
from minx.memory.backends import Mem0Memory, MemoryBackendError


@pytest.fixture(autouse=True)
def _utc():
    """Stamps render in local time, so the expectations pin the zone; the process's own comes back after."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


def test_the_extraction_call_carries_the_effort_and_no_sampling(monkeypatch):
    # mem0 forwards reasoning_effort on the is_reasoning_model branch alone; its name heuristic knows only o1/o3/gpt-5
    from mem0.llms.openai import OpenAILLM

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    params = OpenAILLM(dict(backends.LLM_CONFIG))._get_supported_params(messages=[{"role": "user", "content": "x"}])
    assert params["reasoning_effort"] == "high"
    assert not {"temperature", "top_p", "max_tokens", "max_completion_tokens"} & set(params)


class _FakeDb:
    """mem0's SQLiteManager as far as the purge touches it: a lock and a connection holding the history table."""

    def __init__(self):
        self._lock = threading.Lock()
        self.connection = sqlite3.connect(":memory:", check_same_thread=False)
        self.connection.execute("CREATE TABLE history (id TEXT, memory_id TEXT, old_memory TEXT, is_deleted INTEGER)")

    def rows(self):
        return self.connection.execute("SELECT memory_id, old_memory FROM history ORDER BY id").fetchall()


class _FakeStore:
    """Stands in for mem0's vector store: _all() sizes its page from the count, and the purge asks which ids are gone."""

    def __init__(self, mem):
        self._mem = mem

    def col_info(self):
        return SimpleNamespace(points_count=len(self._mem.results))

    def get(self, vector_id):
        return next((m for m in self._mem.get_all()["results"] if m["id"] == vector_id), None)


class _FakeMem:
    def __init__(self, results=()):
        self.vector_store = _FakeStore(self)
        self.db = _FakeDb()
        self.results = list(results)
        self.deleted = []
        self.added = []
        self.get_all_kwargs = None
        self.search_kwargs = None

    def get_all(self, **kwargs):
        self.get_all_kwargs = kwargs
        live = [m for m in self.results if m["id"] not in self.deleted]
        return {"results": live[: kwargs.get("top_k", len(live))]}

    def search(self, query, **kwargs):
        self.search_kwargs = kwargs
        return {"results": list(self.results)}

    def add(self, payload, **kwargs):
        self.added.append((payload, kwargs))
        # as mem0 does, the new entry is listed from then on, under an id of its own
        self.results.append({"id": f"new{len(self.added)}", "memory": payload, "metadata": kwargs.get("metadata")})

    def delete(self, memory_id):
        self.deleted.append(memory_id)


def _backend(results=()):
    backend = object.__new__(Mem0Memory)  # skip __init__: no network, no qdrant
    backend.mem = _FakeMem(results)
    backend.user_id = "u1"
    backend.searches = backend.saves = backend.extractions = 0
    return backend


def _memory(mid, text, tier=None, created="2026-07-10T10:00:00Z"):
    item = {"id": mid, "memory": text, "created_at": created}
    if tier:
        item["metadata"] = {"tier": tier}
    return item


def test_entries_page_is_sized_from_the_collection_and_prefixes_ids():
    # get_all pages at top_k with no offset, so the page is the collection's own count: complete, never capped
    backend = _backend([_memory("abcd1234efgh", "likes tea")])
    lines = backend.entries()
    assert backend.mem.get_all_kwargs["top_k"] == 1
    assert backend.mem.get_all_kwargs["filters"] == {"user_id": "u1"}
    assert lines[0].startswith("id:abcd1234efgh  ")  # copy-paste ready for forget


def test_listing_is_complete_at_any_size():
    # no cap means nothing left out, however many entries the store holds
    many = [_memory(f"id{i}", f"note {i}") for i in range(2500)]
    lines = _backend(many).entries()
    assert len(lines) == 2500


def test_empty_collection_needs_no_page_at_all():
    backend = _backend()
    assert backend.entries() == []
    assert backend.mem.get_all_kwargs is None  # nothing stored, nothing to ask for


def test_forget_id_prefix_matches_ids_only():
    backend = _backend([
        _memory("abc111", "note about zebras"),
        _memory("def222", "the text abc111 inside content"),
    ])
    assert "deleted 1" in backend.forget("id:abc")
    assert backend.mem.deleted == ["abc111"]


def test_forget_plain_text_never_matches_ids():
    backend = _backend([
        _memory("abc111", "note about zebras"),   # id starts with the needle
        _memory("def222", "mentions abc111 too"), # content contains it
    ])
    assert "deleted 1" in backend.forget("abc111")
    assert backend.mem.deleted == ["def222"]  # content match only, not the id


def test_forget_empty_and_bare_id_prefix_refused():
    backend = _backend([_memory("abc111", "anything")])
    assert "refusing" in backend.forget("   ")
    assert "deleted 0" in backend.forget("id:")  # empty prefix matches nothing
    assert backend.mem.deleted == []


def test_forget_searches_every_entry_with_no_scope_caveat():
    many = [_memory(f"id{i}", "unrelated") for i in range(2500)]
    many.append(_memory("target", "the needle lives here"))
    backend = _backend(many)
    assert backend.forget("needle lives") == "deleted 1 memory"
    assert backend.mem.deleted == ["target"]


def test_save_tags_tier_and_stores_verbatim():
    backend = _backend()
    assert "archive" in backend.save("drinks mate", core=False)
    payload, kwargs = backend.mem.added[0]
    assert payload == "drinks mate" and kwargs["infer"] is False
    assert kwargs["metadata"] == {"tier": "saved"}
    assert "core digest" in backend.save("name is Q", core=True)
    assert backend.mem.added[1][1]["metadata"] == {"tier": "core"}


def test_save_replaces_deletes_the_matching_entries():
    backend = _backend([
        _memory("a1", "User lives in the United States", tier="core"),
        _memory("a2", "likes tea", tier="auto"),
    ])
    result = backend.save("User lives in Münster", core=True, replaces="United States")
    assert "replacing 1 outdated entry" in result
    assert backend.mem.deleted == ["a1"]
    assert backend.mem.added[0][1]["metadata"] == {"tier": "core"}


def test_save_adds_before_deleting_so_a_failed_add_keeps_the_old_fact():
    # mem0 has no transaction: deleting first and failing on the add would destroy the fact and store nothing
    backend = _backend([_memory("a1", "favorite language is Python", tier="core")])

    def boom(payload, **kwargs):
        raise RuntimeError("embedding endpoint down")

    backend.mem.add = boom
    with pytest.raises(RuntimeError, match="embedding endpoint down"):  # the facade reports it as a failed save
        backend.save("favorite language is Rust", core=True, replaces="Python")
    assert backend.mem.deleted == []  # the old fact is still there to correct later


def test_save_replaces_cannot_delete_the_entry_it_just_wrote():
    # the new text contains the needle; supersession scoped to ids predating the add removes only the old entry
    backend = _backend([_memory("a1", "lives in Berlin", tier="core")])
    result = backend.save("lives in Berlin-Mitte now", core=True, replaces="Berlin")
    assert "replacing 1 outdated entry" in result
    assert backend.mem.deleted == ["a1"]
    assert [m["memory"] for m in backend.mem.get_all()["results"]] == ["lives in Berlin-Mitte now"]


def test_supersession_and_forget_fold_case_fully():
    # .lower() leaves ß alone and .casefold() expands it, so caseless matching needs casefold
    backend = _backend([_memory("a1", "surname is Straße", tier="saved")])
    assert "replacing 1 outdated entry" in backend.save("surname is Meyer", False, "strasse")
    assert backend.mem.deleted == ["a1"]


def test_forget_matches_text_as_the_listing_shows_it():
    # a listing collapses whitespace, so text copied from it must find an entry that stores a newline
    backend = _backend([_memory("a1", "Likes tea.\nPrefers it hot.", tier="saved")])
    assert backend.forget("likes tea. prefers it hot") == "deleted 1 memory"
    assert backend.mem.deleted == ["a1"]


def test_forget_collapses_the_needles_whitespace_too():
    backend = _backend([_memory("a1", "Likes tea. Prefers it hot.", tier="saved")])
    assert backend.forget("likes tea.\n  prefers") == "deleted 1 memory"
    assert backend.mem.deleted == ["a1"]


def test_replaces_matches_text_as_the_listing_shows_it():
    # the contradicted fact must not survive for want of a newline the listing never showed
    backend = _backend([_memory("a1", "Likes tea.\nPrefers it hot.", tier="saved")])
    result = backend.save("Prefers coffee", core=False, replaces="Likes tea. Prefers")
    assert "replacing 1 outdated entry" in result
    assert backend.mem.deleted == ["a1"]


def test_forget_id_prefix_is_case_insensitive():
    # A copy-pasted "ID:" is the same request, not a text match that finds nothing.
    backend = _backend([_memory("abc111", "note about zebras")])
    assert "deleted 1" in backend.forget("ID:abc")
    assert backend.mem.deleted == ["abc111"]


def test_digest_survives_a_large_archive():
    # a core fact reaches the instructions however much auto-tier chatter surrounds it
    entries = [_memory(f"id{i}", "filler", tier="auto") for i in range(2500)]
    entries.append(_memory("core1", "name is Alex", tier="core"))
    assert _backend(entries).digest() == "- name is Alex"


def test_save_replaces_reports_a_missed_needle():
    backend = _backend([_memory("a1", "likes tea", tier="auto")])
    assert "replacing 0 outdated entries" in backend.save("x", core=False, replaces="zebra")
    assert backend.mem.deleted == []


def test_save_blank_replaces_deletes_nothing():
    backend = _backend([_memory("a1", "anything")])
    backend.save("x", core=False, replaces="   ")
    assert backend.mem.deleted == []  # a blank needle must not match every entry


def test_save_empty_refused():
    backend = _backend()
    assert "nothing to save" in backend.save("   ", core=True)
    assert backend.mem.added == []


def test_digest_is_core_tier_only_oldest_first():
    backend = _backend([
        _memory("a1", "newer core fact", tier="core", created="2026-07-12T09:00:00Z"),
        _memory("a2", "archive note", tier="saved"),
        _memory("a3", "extracted trivia", tier="auto"),
        _memory("a4", "older core fact", tier="core", created="2026-07-01T09:00:00Z"),
        _memory("a5", "untagged legacy entry"),
    ])
    assert backend.digest() == "- older core fact\n- newer core fact"


def test_digest_empty_store_is_none():
    assert _backend().digest() is None


def test_search_forwards_positive_caps_only():
    backend = _backend([_memory("a1", "hit")])
    backend.search("q", 5)
    assert backend.mem.search_kwargs["top_k"] == 5
    backend.search("q", 0)
    assert "top_k" not in backend.mem.search_kwargs
    backend.search("q", None)
    assert "top_k" not in backend.mem.search_kwargs


def test_format_carries_timestamp_and_tier_marker():
    backend = _backend([
        _memory("a1", "likes tea", tier="auto"),
        _memory("a2", "name is Q", tier="core"),
        _memory("a3", "untagged legacy"),
    ])
    hits = backend.search("q", None)
    assert hits[0] == "[2026-07-10 10:00 · auto] likes tea"
    assert hits[1] == "[2026-07-10 10:00 · core] name is Q"
    assert hits[2] == "[2026-07-10 10:00] untagged legacy"


def test_an_entry_without_a_readable_date_says_undated():
    hits = _backend([{"id": "a1", "memory": "no stamp"}, _memory("a2", "bad stamp", created="last tuesday")]).search("q", None)
    assert hits == ["[undated] no stamp", "[undated] bad stamp"]


def test_recent_sorts_newest_first_and_caps():
    entries = [
        _memory(f"a{i}", f"note {i}", created=f"2026-07-{i + 1:02d}T10:00:00Z")
        for i in range(30)
    ]
    backend = _backend(entries)
    listed = backend.recent(None)
    assert len(listed) == 30  # no cap of our own: only the caller's bounds it
    assert "note 29" in listed[0]  # newest first
    assert len(backend.recent(3)) == 3
    assert len(backend.recent(0)) == 30  # nonpositive means unbounded, not a default


def test_auto_add_tags_the_auto_tier_and_steers_extraction():
    backend = _backend()
    backend.auto_add("hello", "hi there")
    payload, kwargs = backend.mem.added[0]
    assert payload == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]
    assert kwargs["infer"] is True
    assert kwargs["metadata"] == {"tier": "auto"}
    assert "Ignore everything the assistant said" in kwargs["prompt"]


def test_stamps_read_in_local_time():
    # mem0 stores UTC; shown bare, a 19:00 CEST save read as 17:00 beside get_local_time's clock
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    hits = _backend([_memory("a1", "likes tea", tier="auto", created="2026-07-10T10:00:00+00:00")]).search("q", None)
    assert hits == ["[2026-07-10 12:00 · auto] likes tea"]


def test_the_listing_is_newest_first():
    backend = _backend([
        _memory("a1", "middle", created="2026-07-05T10:00:00Z"),
        _memory("a2", "oldest", created="2026-07-01T10:00:00Z"),
        _memory("a3", "newest", created="2026-07-09T10:00:00Z"),
    ])
    assert [line.rsplit("] ", 1)[1] for line in backend.entries()] == ["newest", "middle", "oldest"]


def test_an_entry_with_newlines_stays_one_line():
    # an extracted fact can carry newlines, which would split it and inflate the hit count the status line reports
    hits = _backend([_memory("a1", "line one\nline two\n\tthree", tier="auto")]).search("q", None)
    assert hits == ["[2026-07-10 10:00 · auto] line one line two three"]


def test_a_failing_delete_is_reported_and_the_rest_still_go():
    backend = _backend([
        _memory("a1", "tea is fine"),
        _memory("a2", "tea is great"),
        _memory("a3", "tea again"),
    ])

    def delete(memory_id):
        if memory_id == "a2":
            raise ValueError("Memory with id a2 not found")
        backend.mem.deleted.append(memory_id)

    backend.mem.delete = delete
    result = backend.forget("tea")
    assert result.startswith("deleted 2 memories; could not delete a2: ValueError")
    assert backend.mem.deleted == ["a1", "a3"]


def test_forgetting_purges_the_text_mem0_keeps_in_its_history():
    # mem0 writes a DELETE row holding the forgotten text; left there, "forget" would keep it on disk
    backend = _backend([_memory("a1", "lives in Berlin"), _memory("a2", "likes tea")])
    db = backend.mem.db
    db.connection.executemany(
        "INSERT INTO history VALUES (?, ?, ?, ?)",
        [("h1", "a1", None, 0), ("h2", "a1", "lives in Berlin", 1), ("h3", "a2", None, 0)],
    )
    assert backend.forget("Berlin") == "deleted 1 memory"
    assert db.rows() == [("a2", None)]


def test_replacing_purges_the_history_of_what_it_replaced():
    backend = _backend([_memory("a1", "lives in Berlin", tier="core")])
    backend.mem.db.connection.execute("INSERT INTO history VALUES ('h1', 'a1', 'lives in Berlin', 1)")
    backend.save("lives in Hamburg", core=True, replaces="Berlin")
    assert backend.mem.db.rows() == []


def test_an_interrupted_forget_purges_what_it_had_taken_out():
    # Ctrl+C can land after mem0 took a memory out and before it marked the history; no later forget would list that id again
    backend = _backend([_memory("a1", "tea one"), _memory("a2", "tea two"), _memory("a3", "tea three")])
    db = backend.mem.db
    db.connection.executemany(
        "INSERT INTO history VALUES (?, ?, ?, 0)", [("h1", "a1", "tea one"), ("h2", "a2", "tea two"), ("h3", "a3", "tea three")]
    )

    def delete(memory_id):
        backend.mem.deleted.append(memory_id)
        if memory_id == "a2":
            raise KeyboardInterrupt

    backend.mem.delete = delete
    with pytest.raises(KeyboardInterrupt):
        backend.forget("tea")
    assert db.rows() == [("a3", "tea three")]  # still stored, so its history stays with it


def test_a_forget_purges_what_an_earlier_purge_missed():
    # a purge that failed, or a process that died before it, leaves rows no listed id leads to
    backend = _backend([_memory("a1", "likes tea"), _memory("a2", "likes mate")])
    db = backend.mem.db
    db.connection.executemany(
        "INSERT INTO history VALUES (?, ?, ?, ?)", [("h1", "a0", "lives in Berlin", 1), ("h2", "a0", None, 0), ("h3", "a2", None, 0)]
    )
    assert backend.forget("tea") == "deleted 1 memory"
    assert db.rows() == [("a2", None)]


def test_a_purge_that_fails_is_said_not_swallowed():
    backend = _backend([_memory("a1", "likes tea")])
    backend.mem.db.connection.execute("DROP TABLE history")
    result = backend.forget("tea")
    assert result.startswith("deleted 1 memory; their history was not purged: OperationalError")


def test_the_purge_fits_mem0s_own_history_database():
    # the purge reaches mem0's private lock and connection, and the two columns it reads; the installed release must still have them
    from mem0.memory.storage import SQLiteManager

    backend = _backend([_memory("a2", "likes tea")])
    db = backend.mem.db = SQLiteManager(":memory:")
    db.add_history("a0", None, "lives in Berlin", "ADD")
    db.add_history("a0", "lives in Berlin", None, "DELETE", is_deleted=1)
    db.add_history("a1", None, "drinks mate", "ADD")
    db.add_history("a2", None, "likes tea", "ADD")
    backend._purge_history(["a1", "a2"])
    assert db.get_history("a0") == db.get_history("a1") == []
    assert [row["new_memory"] for row in db.get_history("a2")] == ["likes tea"]
    db.close()


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_a_deleted_text_is_zeroed_in_mem0s_own_databases(tmp_path):
    # SQLite frees a deleted row's page and leaves its bytes; the switch sits on qdrant-client's private connections, which the installed release must still have
    from mem0.memory.storage import SQLiteManager
    from mem0.vector_stores.qdrant import Qdrant
    from qdrant_client import QdrantClient, models

    client = QdrantClient(path=str(tmp_path / "qdrant"))
    stores = [Qdrant(collection_name=name, embedding_model_dims=2, client=client) for name in ("minx", "minx_entities")]
    backend = _backend()
    backend.mem.vector_store, backend.mem.entity_store = stores
    db = backend.mem.db = SQLiteManager(str(tmp_path / "history.db"))
    backend._zero_deleted_text()
    for store in stores:
        points = [models.PointStruct(id=n, vector=[1.0, 0.0], payload={"data": text}) for n, text in enumerate(("likes tea", "lives in Berlin"))]
        client.upsert(store.collection_name, points=points)
        store.delete(1)
    db.add_history("a1", None, "likes tea", "ADD")
    db.add_history("a2", "lives in Berlin", None, "DELETE", is_deleted=1)
    backend._purge_history([])
    client.close()
    db.close()
    files = [tmp_path / "history.db", *(tmp_path / "qdrant").rglob("*.sqlite")]
    assert len(files) == 3
    for path in files:
        raw = path.read_bytes()
        assert b"likes tea" in raw and b"lives in Berlin" not in raw, path.name


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect")
def test_the_count_and_the_capability_probes_fit_mem0s_own_classes():
    from mem0.utils import spacy_models
    from mem0.vector_stores.qdrant import Qdrant
    from qdrant_client import QdrantClient, models

    assert callable(spacy_models.get_nlp_full) and callable(spacy_models.get_nlp_lemma)
    client = QdrantClient(":memory:")
    # a collection with no bm25 slot, as one made before mem0's hybrid search, answers the probe before any model loads
    client.create_collection("minx", vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE))
    store = Qdrant(collection_name="minx", embedding_model_dims=2, client=client)
    backend = _backend()
    backend.mem.vector_store = store
    assert backend._stored_count() == 0
    client.upsert("minx", points=[models.PointStruct(id=1, vector=[1.0, 0.0], payload={})])
    assert backend._stored_count() == 1
    assert store.keyword_search("warmup", top_k=1, filters={"user_id": "u1"}) is None  # what the check reads as no BM25
    client.close()


_CONSTRUCTION_ENV = (
    "MEM0_DIR", "MEM0_TELEMETRY", "FASTEMBED_CACHE_PATH", "HF_HUB_DISABLE_PROGRESS_BARS", "HF_HUB_VERBOSITY",
)


def _fake_mem0(monkeypatch, seen, nlp=True, bm25=True, errors=None):
    """A mem0 stand-in recording the environment at its import and its build and the closes it gets, answering the capability checks as told and raising errors["search"] or errors["close"] when given."""
    errors = errors or {}
    for key in _CONSTRUCTION_ENV:
        monkeypatch.setenv(key, "")  # recorded first, so teardown also removes what the constructor's setdefaults add
        monkeypatch.delenv(key)

    class _Store:
        def keyword_search(self, query, top_k, filters):
            return [] if bm25 else None

    class _Mem:
        vector_store = _Store()

        def search(self, query, **kwargs):
            if "search" in errors:
                raise errors["search"]
            return {"results": []}

        def close(self):
            seen["closed"] = seen.get("closed", 0) + 1
            if "close" in errors:
                raise errors["close"]

    class _Memory:
        @staticmethod
        def from_config(config):
            seen.update(config=config, openrouter=os.environ.get("OPENROUTER_API_KEY"))
            return _Mem()

    def imported(name):
        if name != "Memory":
            raise AttributeError(name)
        seen.setdefault("import_env", {key: os.environ.get(key) for key in _CONSTRUCTION_ENV})
        return _Memory

    real_find_spec = backends.importlib.util.find_spec
    # the installed spaCy model is the environment's, which these tests stand in for like mem0 itself
    monkeypatch.setattr(
        backends.importlib.util, "find_spec",
        lambda name, *a: object() if name == backends.SPACY_MODEL else real_find_spec(name, *a),
    )
    loaded = object() if nlp else None
    spacy_models = SimpleNamespace(get_nlp_full=lambda: loaded, get_nlp_lemma=lambda: loaded)
    mem0 = ModuleType("mem0")
    mem0.__getattr__ = imported  # PEP 562: `from mem0 import Memory` fetches it here, so the snapshot is the import's
    monkeypatch.setitem(sys.modules, "mem0", mem0)
    monkeypatch.setitem(sys.modules, "mem0.utils", SimpleNamespace(spacy_models=spacy_models))
    # it reaches into qdrant-client's own files, which test_a_deleted_text_is_zeroed_in_mem0s_own_databases opens for real
    monkeypatch.setattr(Mem0Memory, "_zero_deleted_text", lambda self: seen.update(zeroing=True))


def test_mem0s_own_folder_lives_in_the_memory_dir_and_the_store_is_private(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    Mem0Memory(tmp_path, "u1")
    assert seen["import_env"]["MEM0_DIR"] == str(tmp_path / "mem0")  # read at mem0's import: --memory-dir moves the lot
    for folder in ("mem0", "qdrant"):
        assert (tmp_path / folder).stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "mem0-history.db").stat().st_mode & 0o777 == 0o600
    assert seen["zeroing"]  # before anything can be deleted


@pytest.mark.parametrize("xdg_cache", [None, "", "xdg"])
def test_the_environment_mem0_reads_at_import_is_set_before_it(monkeypatch, tmp_path, xdg_cache):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if xdg_cache is None:
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / xdg_cache) if xdg_cache else "")
    Mem0Memory(tmp_path, "u1")
    cache = tmp_path / xdg_cache if xdg_cache else tmp_path / "home" / ".cache"  # an empty XDG_CACHE_HOME counts as unset
    assert seen["import_env"] == {
        "MEM0_DIR": str(tmp_path / "mem0"),
        "MEM0_TELEMETRY": "False",
        "FASTEMBED_CACHE_PATH": str(cache / "fastembed"),
        "HF_HUB_DISABLE_PROGRESS_BARS": "1",
        "HF_HUB_VERBOSITY": "error",
    }


def test_values_the_user_set_stand_and_a_mem0_dir_elsewhere_is_left_alone(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    preset = {
        "MEM0_DIR": str(tmp_path / "elsewhere"),
        "MEM0_TELEMETRY": "True",
        "FASTEMBED_CACHE_PATH": str(tmp_path / "models"),
        "HF_HUB_DISABLE_PROGRESS_BARS": "0",
        "HF_HUB_VERBOSITY": "info",
    }
    for key, value in preset.items():
        monkeypatch.setenv(key, value)
    Mem0Memory(tmp_path, "u1")
    assert seen["import_env"] == preset
    assert not (tmp_path / "mem0").exists()  # minx makes and locks down only the folder it chose
    assert not (tmp_path / "elsewhere").exists()


def test_a_mem0_that_will_not_import_names_why_and_the_repair(monkeypatch, tmp_path):
    # mem0's own import pulls in posthog, qdrant_client and more, so the failing module is the useful part
    _fake_mem0(monkeypatch, {})
    monkeypatch.setitem(sys.modules, "mem0", None)
    with pytest.raises(
        MemoryBackendError,
        match=r"^mem0 could not be imported \(ModuleNotFoundError: import of mem0 halted; None in sys\.modules\); \./install\.sh",
    ):
        Mem0Memory(tmp_path, "u1")


def test_an_openrouter_key_never_reroutes_extraction(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    Mem0Memory(tmp_path, "u1")
    assert seen["openrouter"] is None  # hidden while mem0 builds its client
    assert os.environ["OPENROUTER_API_KEY"] == "or-key"  # and back for whatever else reads it


def test_a_missing_spacy_model_stops_startup_before_mem0_downloads_it(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    real = backends.importlib.util.find_spec
    monkeypatch.setattr(
        backends.importlib.util, "find_spec",
        lambda name, *a: None if name == backends.SPACY_MODEL else real(name, *a),
    )
    with pytest.raises(MemoryBackendError, match=r"install\.sh"):
        Mem0Memory(tmp_path, "u1")
    assert seen == {}  # refused before mem0 was touched


def test_spacy_or_bm25_that_failed_to_load_stops_startup(monkeypatch, tmp_path):
    # mem0 swallows both failures with a log line and runs on without lemmas, entities or keyword search
    no_spacy: dict = {}
    _fake_mem0(monkeypatch, no_spacy, nlp=False)
    with pytest.raises(MemoryBackendError, match="spaCy could not load"):
        Mem0Memory(tmp_path, "u1")
    assert no_spacy["closed"] == 1  # the store opened for the failed start is released
    no_bm25: dict = {}
    _fake_mem0(monkeypatch, no_bm25, bm25=False)
    with pytest.raises(MemoryBackendError, match="BM25 keyword search is unavailable"):
        Mem0Memory(tmp_path, "u1")
    assert no_bm25["closed"] == 1


def test_a_warmup_that_raises_closes_the_store_and_lets_the_failure_through(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen, errors={"search": RuntimeError("collection unreadable")})
    with pytest.raises(RuntimeError, match="collection unreadable"):
        Mem0Memory(tmp_path, "u1")
    assert seen["closed"] == 1


def test_a_close_that_fails_does_not_mask_why_startup_stopped(monkeypatch, tmp_path):
    _fake_mem0(monkeypatch, {}, nlp=False, errors={"close": OSError("close exploded")})
    with pytest.raises(MemoryBackendError, match="spaCy could not load"):
        Mem0Memory(tmp_path, "u1")


def test_a_store_that_started_clean_is_left_open(monkeypatch, tmp_path):
    seen: dict = {}
    _fake_mem0(monkeypatch, seen)
    Mem0Memory(tmp_path, "u1")
    assert "closed" not in seen


def test_the_warmup_search_is_counted(monkeypatch, tmp_path):
    _fake_mem0(monkeypatch, {})
    backend = Mem0Memory(tmp_path, "u1")
    assert (backend.searches, backend.saves, backend.extractions) == (1, 0, 0)


def test_each_operation_that_calls_openai_is_counted_and_nothing_else():
    # a bridge client books mem0's own calls from these, so a local read counts nothing and an empty save never reaches mem0
    backend = _backend([_memory("a1", "likes tea", tier="core")])
    backend.search("tea", None)
    backend.save("drinks mate", core=False)
    backend.save("   ", core=False)
    backend.recent(None)
    backend.entries()
    backend.digest()
    backend.forget("mate")
    backend.auto_add("hello", "hi there")  # last: this fake lists the exchange itself as an entry
    assert (backend.searches, backend.saves, backend.extractions) == (1, 1, 1)
