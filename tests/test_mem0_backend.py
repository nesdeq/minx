"""Mem0Memory logic against a faked mem0 client: tier tagging, the digest
view, replaces-deletion, recent listing, and id:-prefixed forget forms.
(The real mem0 pipeline needs network and stays live-tested.)"""

from types import SimpleNamespace

from minx.memory import backends
from minx.memory.backends import Mem0Memory


def test_an_extraction_effort_needs_the_reasoning_flag_to_reach_the_wire():
    # mem0 forwards reasoning_effort only on the is_reasoning_model branch, and
    # its name heuristic matches o1/o3/gpt-5 alone, so it misses this model.
    # Keeping an effort without the flag would drop it silently and send
    # temperature instead, which the model rejects.
    cfg = backends.LLM_CONFIG
    if cfg.get("reasoning_effort"):
        assert cfg.get("is_reasoning_model") is True


class _FakeStore:
    """Stands in for mem0's vector store; _all() sizes its page from the count."""

    def __init__(self, mem):
        self._mem = mem

    def col_info(self):
        return SimpleNamespace(points_count=len(self._mem.results))


class _FakeMem:
    def __init__(self, results=()):
        self.vector_store = _FakeStore(self)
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

    def delete(self, memory_id):
        self.deleted.append(memory_id)


def _backend(results=()):
    backend = object.__new__(Mem0Memory)  # skip __init__: no network, no qdrant
    backend.mem = _FakeMem(results)
    backend.user_id = "u1"
    return backend


def _memory(mid, text, tier=None, created="2026-07-10T10:00:00Z"):
    item = {"id": mid, "memory": text, "created_at": created}
    if tier:
        item["metadata"] = {"tier": tier}
    return item


def test_entries_page_is_sized_from_the_collection_and_prefixes_ids():
    # mem0's get_all pages at top_k with no offset, so the page size is the
    # collection's own point count: complete by construction, never a cap.
    backend = _backend([_memory("abcd1234efgh", "likes tea")])
    lines = backend.entries()
    assert backend.mem.get_all_kwargs["top_k"] == 1
    assert backend.mem.get_all_kwargs["filters"] == {"user_id": "u1"}
    assert lines[0].startswith("id:abcd1234efgh  ")  # copy-paste ready for forget


def test_listing_is_complete_at_any_size():
    # No cap means no truncation note and nothing silently left out, however
    # many entries the store holds.
    many = [_memory(f"id{i}", f"note {i}") for i in range(2500)]
    lines = _backend(many).entries()
    assert len(lines) == 2500
    assert not any("showing the first" in line for line in lines)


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


def test_save_replaces_deletes_matching_entries_first():
    backend = _backend([
        _memory("a1", "User lives in the United States", tier="core"),
        _memory("a2", "likes tea", tier="auto"),
    ])
    result = backend.save("User lives in Münster", core=True, replaces="United States")
    assert "replacing 1 outdated entry" in result
    assert backend.mem.deleted == ["a1"]
    assert backend.mem.added[0][1]["metadata"] == {"tier": "core"}


def test_save_adds_before_deleting_so_a_failed_add_keeps_the_old_fact():
    # mem0 has no transaction: deleting first and failing on the add would
    # destroy the user's fact and store nothing in its place.
    backend = _backend([_memory("a1", "favorite language is Python", tier="core")])

    def boom(payload, **kwargs):
        raise RuntimeError("embedding endpoint down")

    backend.mem.add = boom
    try:
        backend.save("favorite language is Rust", core=True, replaces="Python")
    except RuntimeError:
        pass
    assert backend.mem.deleted == []  # the old fact is still there to correct later


def test_save_replaces_cannot_delete_the_entry_it_just_wrote():
    # The new text contains the needle; supersession is scoped to ids that
    # predate the add, so it removes the old entry and not the new one.
    backend = _backend([_memory("a1", "lives in Berlin", tier="core")])
    result = backend.save("lives in Berlin-Mitte now", core=True, replaces="Berlin")
    assert "replacing 1 outdated entry" in result
    assert backend.mem.deleted == ["a1"]


def test_supersession_and_forget_fold_case_fully():
    # .lower() leaves ß alone; .casefold() expands it, which is why caseless
    # matching needs casefold.
    backend = _backend([_memory("a1", "surname is Straße", tier="saved")])
    assert "replacing 1 outdated entry" in backend.save("surname is Meyer", False, "strasse")
    assert backend.mem.deleted == ["a1"]


def test_forget_id_prefix_is_case_insensitive():
    # A copy-pasted "ID:" is the same request; falling through to text matching
    # made it a silent no-op.
    backend = _backend([_memory("abc111", "note about zebras")])
    assert "deleted 1" in backend.forget("ID:abc")
    assert backend.mem.deleted == ["abc111"]


def test_digest_survives_a_large_archive():
    # A core fact must reach the instructions no matter how much auto-tier
    # chatter accumulated around it.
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
