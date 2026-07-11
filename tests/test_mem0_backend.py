"""Mem0Memory archive logic against a faked mem0 client: explicit get_all
paging, id:-prefixed forget forms, and the digest tier riding FileMemory.
(The real mem0 pipeline needs network and stays live-tested.)"""

from minx.memory.backends import GET_ALL_TOP_K, FileMemory, Mem0Memory


class _FakeMem:
    def __init__(self, results=()):
        self.results = list(results)
        self.deleted = []
        self.added = []
        self.get_all_kwargs = None
        self.search_kwargs = None

    def get_all(self, **kwargs):
        self.get_all_kwargs = kwargs
        return {"results": list(self.results)}

    def search(self, query, **kwargs):
        self.search_kwargs = kwargs
        return {"results": list(self.results)}

    def add(self, payload, **kwargs):
        self.added.append((payload, kwargs))

    def delete(self, memory_id):
        self.deleted.append(memory_id)


def _backend(results=(), tmp_path=None):
    backend = object.__new__(Mem0Memory)  # skip __init__: no network, no qdrant
    backend.mem = _FakeMem(results)
    backend.user_id = "u1"
    if tmp_path is not None:
        backend.file = FileMemory(tmp_path)
    return backend


def _memory(mid, text):
    return {"id": mid, "memory": text, "created_at": "2026-07-10T10:00:00Z"}


def test_entries_pass_explicit_top_k_and_prefix_ids():
    backend = _backend([_memory("abcd1234efgh", "likes tea")])
    lines = backend.entries()
    assert backend.mem.get_all_kwargs["top_k"] == GET_ALL_TOP_K
    assert backend.mem.get_all_kwargs["filters"] == {"user_id": "u1"}
    assert lines[0].startswith("id:abcd1234  ")  # copy-paste ready for forget


def test_entries_hint_only_when_page_is_full():
    assert not any("first" in line for line in _backend([_memory("a", "x")]).entries())
    full = [_memory(f"id{i}", "x") for i in range(GET_ALL_TOP_K)]
    lines = _backend(full).entries()
    assert f"(showing the first {GET_ALL_TOP_K}" in lines[-1]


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


def test_forget_scope_note_when_listing_hit_the_cap():
    full = [_memory(f"id{i}", "unrelated") for i in range(GET_ALL_TOP_K)]
    note = _backend(full).forget("no such text")
    assert f"checked only the first {GET_ALL_TOP_K}" in note


def test_save_verbatim_and_core_writes_digest(tmp_path):
    backend = _backend(tmp_path=tmp_path)
    assert "archive" in backend.save("drinks mate", core=False)
    payload, kwargs = backend.mem.added[0]
    assert payload == "drinks mate" and kwargs["infer"] is False
    assert backend.file.digest() is None  # core=False stays out of the digest
    backend.save("name is Q", core=True)
    assert backend.file.digest() == "- name is Q"


def test_save_empty_refused():
    backend = _backend()
    assert "nothing to save" in backend.save("   ", core=True)
    assert backend.mem.added == []


def test_search_forwards_positive_caps_only():
    backend = _backend([_memory("a1", "hit")])
    backend.search("q", 5)
    assert backend.mem.search_kwargs["top_k"] == 5
    backend.search("q", 0)
    assert "top_k" not in backend.mem.search_kwargs
    backend.search("q", None)
    assert "top_k" not in backend.mem.search_kwargs


def test_search_formats_timestamps():
    backend = _backend([_memory("a1", "likes tea")])
    assert backend.search("tea", None) == ["[2026-07-10 10:00] likes tea"]


def test_digest_rides_the_file_tier(tmp_path):
    backend = _backend(tmp_path=tmp_path)
    backend.file.save("core fact", core=True)
    assert backend.digest() == "- core fact"
