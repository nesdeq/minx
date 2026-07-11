"""Vector-store upload wiring and container-file downloads (hostile
filenames, partial failures) against a faked client."""

from types import SimpleNamespace

from minx.core import stores
from minx.settings import Settings


class _FakeVSFiles:
    def __init__(self):
        self.uploads = []

    def upload_and_poll(self, vector_store_id, file):
        self.uploads.append(vector_store_id)
        return SimpleNamespace(status="completed")


class _FakeVectorStores:
    def __init__(self):
        self.files = _FakeVSFiles()
        self.created = 0

    def create(self, name):
        self.created += 1
        return SimpleNamespace(id="vs_new")


class _FakeContainerContent:
    def __init__(self, bad_file_ids=()):
        self.bad = set(bad_file_ids)

    def retrieve(self, file_id, container_id):
        if file_id in self.bad:
            raise RuntimeError("expired container")
        return SimpleNamespace(read=lambda: b"artifact-bytes")


def _client(bad_file_ids=()):
    return SimpleNamespace(
        vector_stores=_FakeVectorStores(),
        containers=SimpleNamespace(
            files=SimpleNamespace(content=_FakeContainerContent(bad_file_ids))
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
