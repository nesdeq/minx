"""Vector-store uploads and container-file downloads (hostile filenames, partial failures) against a faked client."""

from types import SimpleNamespace

from minx.core import stores
from minx.settings import Settings


class _FakeFiles:
    """The files API: each upload takes the next id, and each delete is kept."""

    def __init__(self):
        self.purposes = []
        self.deleted = []
        self.error = None
        self.delete_error = None

    def create(self, file, purpose):
        if self.error is not None:
            raise self.error
        self.purposes.append(purpose)
        return SimpleNamespace(id=f"file_{len(self.purposes)}")

    def delete(self, file_id):
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(file_id)


class _FakeVSFiles:
    def __init__(self):
        self.uploads = []
        self.error = None
        self.outcome = SimpleNamespace(status="completed", last_error=None)

    def create_and_poll(self, file_id, vector_store_id):
        if self.error is not None:
            raise self.error
        self.uploads.append(vector_store_id)
        return self.outcome


class _FakeVectorStores:
    def __init__(self):
        self.files = _FakeVSFiles()
        self.created = 0
        self.deleted = []
        self.delete_error = None

    def create(self, name):
        self.created += 1
        return SimpleNamespace(id="vs_new")

    def delete(self, vector_store_id):
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted.append(vector_store_id)


class _Streamed:
    """with_streaming_response's context manager: the body arrives in chunks, and a broken one dies midway with its failure."""

    def __init__(self, failure):
        self.failure = failure

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self):
        yield b"artifact-"
        if self.failure is not None:
            raise self.failure
        yield b"bytes"


class _FakeContainerContent:
    def __init__(self, bad_file_ids=(), broken_file_ids=(), failure=None):
        self.bad = set(bad_file_ids)
        self.broken = set(broken_file_ids)
        self.failure = failure or RuntimeError("connection reset")
        self.fetched: list[str] = []
        self.with_streaming_response = SimpleNamespace(retrieve=self._retrieve)

    def _retrieve(self, file_id, container_id):
        if file_id in self.bad:
            raise RuntimeError("expired container")
        self.fetched.append(file_id)
        return _Streamed(self.failure if file_id in self.broken else None)


def _client(bad_file_ids=(), broken_file_ids=(), failure=None):
    return SimpleNamespace(
        files=_FakeFiles(),
        vector_stores=_FakeVectorStores(),
        containers=SimpleNamespace(
            files=SimpleNamespace(content=_FakeContainerContent(bad_file_ids, broken_file_ids, failure))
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
    assert client.files.purposes == ["assistants", "assistants"] and client.files.deleted == []


def test_a_failed_upload_records_nothing_and_drops_the_file_and_the_store_it_made(tmp_path):
    # recorded before the upload, a store id outlived a failure with file_search still off, and was saved so
    import pytest

    client, settings = _client(), Settings()
    client.vector_stores.files.error = RuntimeError("upload refused")
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    with pytest.raises(RuntimeError):
        stores.add_file(client, settings, str(doc))
    assert settings.vector_store_ids == [] and "file_search" not in settings.enabled_tools
    assert client.files.deleted == ["file_1"] and client.vector_stores.deleted == ["vs_new"]


def test_an_upload_that_never_landed_leaves_no_file_to_drop(tmp_path):
    import pytest

    client, settings = _client(), Settings()
    client.files.error = RuntimeError("upload refused")
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    with pytest.raises(RuntimeError):
        stores.add_file(client, settings, str(doc))
    assert client.files.deleted == [] and client.vector_stores.deleted == ["vs_new"]


def test_ctrl_c_during_an_upload_drops_the_file_and_the_store_it_made(tmp_path):
    # commands.handle catches the interrupt, so nothing after this would delete what nothing records
    import pytest

    client, settings = _client(), Settings()
    client.vector_stores.files.error = KeyboardInterrupt()
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    with pytest.raises(KeyboardInterrupt):
        stores.add_file(client, settings, str(doc))
    assert client.files.deleted == ["file_1"] and client.vector_stores.deleted == ["vs_new"]
    assert settings.vector_store_ids == []


def test_an_upload_to_an_attached_store_turns_file_search_on(tmp_path):
    client, settings = _client(), Settings()
    settings.vector_store_ids.append("vs_mine")  # attached earlier, its group turned off since
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    assert client.vector_stores.files.uploads == ["vs_mine"] and client.vector_stores.created == 0
    assert "file_search" in settings.enabled_tools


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
    assert client.files.deleted == ["file_1"]  # the file goes, and with it its entry in the user's store


def _ingest_failed(message="unsupported file type"):
    """What create_and_poll returns when the upload landed but indexing did not."""
    return SimpleNamespace(status="failed", last_error=SimpleNamespace(code="unsupported_file", message=message))


def test_a_file_that_fails_to_index_records_nothing_and_drops_the_file_and_the_store_it_made(tmp_path, capsys):
    # the poll returns normally on a failed ingest, so neither the file nor an empty billed store may stay
    client, settings = _client(), Settings()
    client.vector_stores.files.outcome = _ingest_failed()
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    assert settings.vector_store_ids == [] and "file_search" not in settings.enabled_tools
    assert client.files.deleted == ["file_1"] and client.vector_stores.deleted == ["vs_new"]
    out = capsys.readouterr().out
    assert "! doc.txt was not indexed (unsupported file type); nothing was recorded" in out
    assert "uploaded" not in out


def test_a_file_that_fails_to_index_leaves_a_store_the_user_already_had(tmp_path, capsys):
    client, settings = _client(), Settings()
    settings.vector_store_ids.append("vs_mine")
    client.vector_stores.files.outcome = _ingest_failed()
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    assert settings.vector_store_ids == ["vs_mine"] and "file_search" not in settings.enabled_tools
    assert client.vector_stores.deleted == [] and client.files.deleted == ["file_1"]
    assert "doc.txt was not indexed (unsupported file type)" in capsys.readouterr().out


def test_an_unindexed_file_without_an_error_message_names_its_status(tmp_path, capsys):
    client, settings = _client(), Settings()
    client.vector_stores.files.outcome = SimpleNamespace(status="cancelled", last_error=None)
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    assert "doc.txt was not indexed (cancelled); nothing was recorded" in capsys.readouterr().out
    assert settings.vector_store_ids == [] and client.vector_stores.deleted == ["vs_new"]


def test_what_cannot_be_dropped_after_a_failed_index_is_named_in_a_warning(tmp_path, capsys):
    client, settings = _client(), Settings()
    client.vector_stores.files.outcome = _ingest_failed()
    client.files.delete_error = RuntimeError("file busy")
    client.vector_stores.delete_error = RuntimeError("store busy")
    doc = tmp_path / "doc.txt"
    doc.write_text("body")
    stores.add_file(client, settings, str(doc))
    out = capsys.readouterr().out
    assert "uploaded file file_1 not deleted: file busy" in out  # and the store is still tried
    assert "vector store vs_new not deleted: store busy" in out and "doc.txt was not indexed" in out
    assert settings.vector_store_ids == []


def test_download_sanitizes_hostile_filenames(tmp_path):
    client = _client()
    stores.download_container_files(
        client, tmp_path, [("cntr_1", "file_1", "../../evil.txt")]
    )
    target = tmp_path / "evil.txt"
    assert target.read_bytes() == b"artifact-bytes"
    assert list(tmp_path.iterdir()) == [target]  # nothing escaped out_dir


def test_a_download_makes_the_days_folder_it_lands_in(tmp_path):
    # nothing earlier in a turn need have created it
    stores.download_container_files(_client(), tmp_path / "day", [("cntr_1", "file_1", "a.csv")])
    assert (tmp_path / "day" / "a.csv").read_bytes() == b"artifact-bytes"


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


def test_ctrl_c_during_a_download_leaves_no_partial_file_and_ends_the_turn(tmp_path):
    import pytest

    client = _client(broken_file_ids={"file_1"}, failure=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        stores.download_container_files(
            client, tmp_path, [("cntr_1", "file_1", "half.bin"), ("cntr_1", "file_2", "later.bin")]
        )
    assert list(tmp_path.iterdir()) == []
    assert client.containers.files.content.fetched == ["file_1"]  # nothing after the interrupt is fetched
