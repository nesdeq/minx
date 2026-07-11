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


def test_empty_save_refused_not_silently_lost(tmp_path):
    m = FileMemory(tmp_path)
    assert "nothing to save" in m.save("", core=True)
    assert "nothing to save" in m.save("   ", core=True)
    assert m.digest() is None and m.entries() == []


def test_forget_matches_content_not_timestamp(tmp_path):
    m = FileMemory(tmp_path)
    m.save("prefers fish shell", core=False)
    m.save("likes helix editor", core=False)
    # The current year appears in every log timestamp but is not content.
    year = m.entries()[0].split("-")[0].split()[-1]
    assert "removed 0" in m.forget(year)
    assert len(m.entries()) == 2
    assert "removed 1" in m.forget("fish")  # content still matches
    assert len(m.entries()) == 1


def test_forget_empty_needle_refused(tmp_path):
    m = FileMemory(tmp_path)
    m.save("keep me", core=False)
    assert "refusing" in m.forget("")
    assert "refusing" in m.forget("   ")
    assert len(m.entries()) == 1


def test_search_nonpositive_cap_returns_all(tmp_path):
    m = FileMemory(tmp_path)
    for i in range(3):
        m.save(f"note {i} about tea", core=False)
    assert len(m.search("tea", 0)) == 3   # 0 must not hide real matches
    assert len(m.search("tea", -1)) == 3  # negative must not drop the last


def test_writes_take_the_cross_process_lock(tmp_path):
    # Two sessions share memory.md; every read-modify-write flocks a sidecar
    # so the loser's entry cannot be silently dropped.
    m = FileMemory(tmp_path)
    m.save("first", core=False)
    assert (tmp_path / ".memory.md.lock").exists()
    other = FileMemory(tmp_path)  # a second instance interleaves cleanly
    other.save("second", core=False)
    assert len(m.entries()) == 2
