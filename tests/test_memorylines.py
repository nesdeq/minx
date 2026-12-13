"""The memory dialog's line parser against the lines the backend itself writes, listing and search alike."""

from types import SimpleNamespace

from minx.gtk.memorylines import parse_entry, split_meta
from minx.memory.backends import Mem0Memory

ITEMS = [
    {"id": "abc-1", "memory": "likes tea", "created_at": "2026-09-16T10:00:00+00:00", "metadata": {"tier": "core"}},
    {"id": "def-2", "memory": "a ] b", "created_at": "2026-09-16T11:00:00+00:00", "metadata": {"tier": "auto"}},
    {"id": "ghi-3", "memory": "no tier, no date"},
]


class _Mem:
    """mem0 as far as listing and search reach it."""

    def __init__(self, items):
        self.vector_store = SimpleNamespace(col_info=lambda: SimpleNamespace(points_count=len(items)))
        self._items = items

    def get_all(self, **_kwargs):
        return {"results": list(self._items)}

    def search(self, _query, **_kwargs):
        return {"results": list(self._items)}


def _backend() -> Mem0Memory:
    backend = object.__new__(Mem0Memory)  # skip __init__: no network, no qdrant
    backend.mem = _Mem(ITEMS)
    backend.user_id = "u1"
    backend.searches = backend.saves = backend.extractions = 0
    return backend


def _meta(item: dict) -> str:
    tier = (item.get("metadata") or {}).get("tier")
    stamp = Mem0Memory._stamp(item.get("created_at"))
    return f"{stamp} · {tier}" if tier else stamp


def test_listing_lines_parse():
    assert parse_entry("id:abc-1  [2026-09-16 10:00 · core] likes tea") == ("abc-1", "2026-09-16 10:00 · core", "likes tea")
    assert parse_entry("id:x  [undated] plain") == ("x", "undated", "plain")
    assert parse_entry("id:x  no brackets") == ("x", "", "no brackets")
    assert parse_entry("error: memory list failed: boom") is None
    assert split_meta("[2026-09-16 10:00 · auto] a ] b") == ("2026-09-16 10:00 · auto", "a ] b")
    assert split_meta("no matching memories") == ("", "no matching memories")


def test_what_the_backend_lists_parses_back_into_its_parts():
    # the Forget button's id and the meta line both come from this split, so a change to the backend's format must fail here
    newest_first = [ITEMS[1], ITEMS[0], ITEMS[2]]
    assert [parse_entry(line) for line in _backend().entries()] == [
        (item["id"], _meta(item), item["memory"]) for item in newest_first
    ]


def test_what_the_backend_finds_splits_into_meta_and_text():
    assert [split_meta(line) for line in _backend().search("q", None)] == [
        (_meta(item), item["memory"]) for item in ITEMS
    ]
