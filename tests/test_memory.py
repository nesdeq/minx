"""FileMemory backend tests (Mem0Memory needs network and is exercised live)."""

from minx.memory.backends import FileMemory


def test_empty_store(tmp_path):
    m = FileMemory(tmp_path)
    assert m.digest() is None
    assert m.search("anything", None) == []
    assert m.entries() == []


def test_save_search_digest_forget(tmp_path):
    m = FileMemory(tmp_path)
    m.save("favorite editor is helix", core=False)
    m.save("name is Q", core=True)
    m.save("prefers fish shell", core=False)

    assert m.digest() == "- name is Q"

    hits = m.search("favorite editor", None)
    assert len(hits) == 1 and "helix" in hits[0]
    assert m.search("fish", 5) and "fish shell" in m.search("fish", 5)[0]
    assert m.search("q name", None)[0] == "[core] name is Q"
    assert len(m.entries()) == 4  # 1 core + 3 log

    assert "removed 1" in m.forget("helix")
    assert m.search("helix", None) == []


def test_max_results_cap(tmp_path):
    m = FileMemory(tmp_path)
    for i in range(5):
        m.save(f"note number {i} about tea", core=False)
    assert len(m.search("tea", 2)) == 2
    assert len(m.search("tea", None)) == 5


def test_hand_edited_bullets_survive(tmp_path):
    m = FileMemory(tmp_path)
    m.save("first", core=False)
    text = m.path.read_text()
    m.path.write_text(text.replace("## Log\n", "## Log\n\n- hand-written note about tea\n"))
    m.save("second", core=False)  # triggers a rewrite cycle
    assert any("tea" in e for e in m.search("tea", None))


def test_cross_instance_persistence(tmp_path):
    FileMemory(tmp_path).save("persistent fact", core=True)
    fresh = FileMemory(tmp_path)
    assert fresh.digest() == "- persistent fact"
