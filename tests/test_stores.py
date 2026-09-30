"""Vector-store uploads and container-file downloads (hostile filenames, partial failures) against a faked client."""

from types import SimpleNamespace

from minx.core import stores
from minx.settings import Settings


class _FakeVSFiles:
    def __init__(self):
        self.uploads = []
        self.error = None

    def upload_and_poll(self, vector_store_id, file):
        if self.error is not None:
            raise self.error
        self.uploads.append(vector_store_id)
        return SimpleNamespace(status="completed")


class _FakeVectorStores:
    def __init__(self):
        self.files = _FakeVSFiles()
        self.created = 0
        self.deleted = []

    def create(self, name):
        self.created += 1
        return SimpleNamespace(id="vs_new")

    def delete(self, vector_store_id):
        self.deleted.append(vector_store_id)


class _Streamed:
    """with_streaming_response's context manager: the body arrives in chunks, and a broken one dies midway."""

    def __init__(self, broken):
        self.broken = broken

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self):
        yield b"artifact-"
        if self.broken:
            raise RuntimeError("connection reset")
        yield b"bytes"


class _FakeContainerContent:
    def __init__(self, bad_file_ids=(), broken_file_ids=()):
        self.bad = set(bad_file_ids)
        self.broken = set(broken_file_ids)
        self.fetched: list[str] = []
        self.with_streaming_response = SimpleNamespace(retrieve=self._retrieve)

    def _retrieve(self, file_id, container_id):
        if file_id in self.bad:
            raise RuntimeError("expired container")
        self.fetched.append(file_id)
        return _Streamed(file_id in self.broken)


def _client(bad_file_ids=(), broken_file_ids=()):
    return SimpleNamespace(
        vector_stores=_FakeVectorStores(),
        containers=SimpleNamespace(
            files=SimpleNamespace(content=_FakeContainerContent(bad_file_ids, broken_file_ids))
        ),
    )


def test_add_file_rejects_non_files(tmp_path, capsys):
    client, settings = _client(), Settings()
    stores.add_file(client, settings, str(tmp_path / "missing.txt"))
    assert client.vector_stores.created == 0
    assert "not a file" in capsys.readouterr().out


def test_add_file_creates_store_once_and_enables_tool(tmp_path):
    client, settings = _client(), Settings()
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    assert client.vector_stores.created == 1
    assert settings.vector_store_ids == ["vs_new"]
    assert "file_search" in settings.enabled_tools
    stores.add_file(client, settings, str(doc))  # second upload reuses the store
    assert client.vector_stores.created == 1
    assert client.vector_stores.files.uploads == ["vs_new", "vs_new"]


def test_a_failed_upload_records_nothing_and_drops_the_store_it_made(tmp_path):
    # recorded before the upload, a store id outlived a failure with file_search still off, and was saved so
    import pytest

    client, settings = _client(), Settings()
    client.vector_stores.files.error = RuntimeError("upload refused")
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    with pytest.raises(RuntimeError):
        stores.add_file(client, settings, str(doc))
    assert settings.vector_store_ids == [] and "file_search" not in settings.enabled_tools
    assert client.vector_stores.deleted == ["vs_new"]


def test_a_failed_upload_keeps_a_store_it_did_not_make(tmp_path):
    import pytest

    client, settings = _client(), Settings()
    settings.vector_store_ids.append("vs_mine")
    client.vector_stores.files.error = RuntimeError("upload refused")
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    with pytest.raises(RuntimeError):
        stores.add_file(client, settings, str(doc))
    assert settings.vector_store_ids == ["vs_mine"] and client.vector_stores.deleted == []


def test_download_sanitizes_hostile_filenames(tmp_path):
    client = _client()
    stores.download_container_files(
        client, tmp_path, [("cntr_1", "file_1", "../../evil.txt")]
    )
    target = tmp_path / "evil.txt"
    assert target.read_bytes() == b"artifact-bytes"
    assert list(tmp_path.iterdir()) == [target]  # nothing escaped out_dir


def test_download_falls_back_to_file_id_name(tmp_path):
    stores.download_container_files(_client(), tmp_path, [("cntr_1", "file_9", "")])
    assert (tmp_path / "file_9").read_bytes() == b"artifact-bytes"


def test_download_dotdot_filename_falls_back(tmp_path):
    # a bare ".." filename must not resolve to the parent directory
    stores.download_container_files(_client(), tmp_path, [("cntr_1", "file_7", "..")])
    assert (tmp_path / "file_7").read_bytes() == b"artifact-bytes"
    assert list(tmp_path.iterdir()) == [tmp_path / "file_7"]


def test_download_skips_empty_ids_and_survives_failures(tmp_path, capsys):
    client = _client(bad_file_ids={"file_bad"})
    stores.download_container_files(
        client,
        tmp_path,
        [
            ("", "file_1", "skipped.txt"),          # no container id: skipped
            ("cntr_1", "file_bad", "broken.txt"),   # retrieve raises: warned
            ("cntr_1", "file_ok", "kept.txt"),      # still downloaded
        ],
    )
    assert not (tmp_path / "skipped.txt").exists()
    assert not (tmp_path / "broken.txt").exists()
    assert (tmp_path / "kept.txt").read_bytes() == b"artifact-bytes"
    assert "could not download broken.txt" in capsys.readouterr().out


def test_download_never_overwrites_a_file_already_there(tmp_path):
    # the output folder holds the wire log, transcripts and earlier artifacts; a cited name must not replace one
    (tmp_path / "report.csv").write_bytes(b"the user's own")
    stores.download_container_files(_client(), tmp_path, [("cntr_1", "file_1", "report.csv")])
    assert (tmp_path / "report.csv").read_bytes() == b"the user's own"
    assert (tmp_path / "report-2.csv").read_bytes() == b"artifact-bytes"


def test_a_download_that_dies_midway_leaves_no_partial_file(tmp_path, capsys):
    stores.download_container_files(
        _client(broken_file_ids={"file_1"}), tmp_path, [("cntr_1", "file_1", "half.bin")]
    )
    assert list(tmp_path.iterdir()) == []  # a truncated artifact would pass for the whole one
    assert "could not download half.bin" in capsys.readouterr().out
