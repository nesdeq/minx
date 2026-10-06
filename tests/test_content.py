"""Attachment encoding and image persistence, including hostile stems that must never escape out_dir."""

import base64

from minx.core import content


def test_encode_attachment_image_becomes_input_image(tmp_path):
    p = tmp_path / "pic.png"
    p.write_bytes(b"\x89PNG fake")
    part = content.encode_attachment(p)
    assert part["type"] == "input_image"
    assert part["image_url"].startswith("data:image/png;base64,")


def test_encode_attachment_document_becomes_input_file(tmp_path):
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"%PDF fake")
    part = content.encode_attachment(p)
    assert part["type"] == "input_file"
    assert part["filename"] == "doc.pdf"
    assert part["file_data"].startswith("data:application/pdf;base64,")


def test_encode_attachment_unknown_type_falls_back_to_octet_stream(tmp_path):
    p = tmp_path / "blob.weird"
    p.write_bytes(b"data")
    part = content.encode_attachment(p)
    assert part["file_data"].startswith("data:application/octet-stream;base64,")


def test_image_and_file_inputs_have_their_own_limits(tmp_path, monkeypatch):
    # the API caps documents at 50 MB and image payload at 512 MB; one blanket limit would refuse images it takes
    monkeypatch.setattr(content, "ATTACHMENT_LIMIT_BYTES", 4)
    monkeypatch.setattr(content, "IMAGE_LIMIT_BYTES", 64)
    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG" * 4)  # 16 bytes: over the file cap, under the image cap
    assert content.encode_attachment(img)["type"] == "input_image"
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF" * 4)
    import pytest

    with pytest.raises(ValueError, match="file inputs"):
        content.encode_attachment(doc)


def test_encode_attachment_refuses_oversized_files(tmp_path, monkeypatch):
    monkeypatch.setattr(content, "ATTACHMENT_LIMIT_BYTES", 4)
    p = tmp_path / "big.pdf"
    p.write_bytes(b"12345")
    import pytest

    with pytest.raises(ValueError, match="caps file inputs"):
        content.encode_attachment(p)


def test_user_message_plain_and_with_attachments():
    assert content.user_message("hi", []) == {"role": "user", "content": "hi"}
    msg = content.user_message("hi", [{"type": "input_image", "image_url": "d"}])
    assert msg["content"][0] == {"type": "input_text", "text": "hi"}
    assert msg["content"][1]["type"] == "input_image"


def test_save_image_writes_decoded_bytes(tmp_path):
    b64 = base64.b64encode(b"imagebytes").decode()
    path = content.save_image(b64, tmp_path, "img_1", "png")
    assert path == tmp_path / "img_1.png"
    assert path.read_bytes() == b"imagebytes"


def test_image_types_do_not_depend_on_the_mimetypes_table(tmp_path, monkeypatch):
    # Python 3.10's table has no webp, and an octet-stream image is one the API refuses
    monkeypatch.setattr(content.mimetypes, "guess_type", lambda name: (None, None))
    for suffix, mime in content.IMAGE_TYPES.items():
        p = tmp_path / f"pic{suffix}"
        p.write_bytes(b"x")
        assert content.encode_attachment(p)["image_url"].startswith(f"data:{mime};base64,"), suffix


def test_save_image_refuses_bad_base64_before_writing(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        content.save_image("not base64 at all!", tmp_path / "out", "img_2", "png")
    assert not (tmp_path / "out").exists()


def test_save_image_never_replaces_a_file_already_under_its_name(tmp_path):
    # the output folder holds earlier images and artifacts; a repeated id must not replace one
    (tmp_path / "img_1.png").write_bytes(b"the user's own")
    path = content.save_image(base64.b64encode(b"imagebytes").decode(), tmp_path, "img_1", "png")
    assert (tmp_path / "img_1.png").read_bytes() == b"the user's own"
    assert path == tmp_path / "img_1-2.png"
    assert path.read_bytes() == b"imagebytes"


class _DiesMidWrite:
    """A write handle that lands half the bytes and then fails, as a full disk does."""

    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False

    def write(self, data):
        self.handle.write(bytes(data)[: len(data) // 2])
        raise OSError("no space left on device")


def _full_disk(monkeypatch):
    """Every write handle Path.open gives out dies midway; reads are untouched."""
    real_open = content.Path.open

    def dying_open(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        return _DiesMidWrite(handle) if set(mode) & set("wx") else handle

    monkeypatch.setattr(content.Path, "open", dying_open)


def test_a_save_image_write_that_fails_midway_leaves_no_file(tmp_path, monkeypatch):
    import pytest

    _full_disk(monkeypatch)
    with pytest.raises(OSError, match="no space left"):
        content.save_image(base64.b64encode(b"imagebytes").decode(), tmp_path / "out", "img_1", "png")
    assert list((tmp_path / "out").iterdir()) == []  # a truncated image would pass for the whole one


def test_a_failed_save_image_write_leaves_the_file_already_there_alone(tmp_path, monkeypatch):
    import pytest

    (tmp_path / "img_1.png").write_bytes(b"the user's own")
    _full_disk(monkeypatch)
    with pytest.raises(OSError, match="no space left"):
        content.save_image(base64.b64encode(b"imagebytes").decode(), tmp_path, "img_1", "png")
    assert [p.name for p in tmp_path.iterdir()] == ["img_1.png"]
    assert (tmp_path / "img_1.png").read_bytes() == b"the user's own"


def test_a_name_taken_after_it_was_chosen_is_refused_not_replaced(tmp_path, monkeypatch):
    import pytest

    (tmp_path / "img_1.png").write_bytes(b"the user's own")
    monkeypatch.setattr(content, "unclaimed", lambda path: path)  # the file appeared after the name was picked
    with pytest.raises(FileExistsError):
        content.save_image(base64.b64encode(b"imagebytes").decode(), tmp_path, "img_1", "png")
    assert [p.name for p in tmp_path.iterdir()] == ["img_1.png"]
    assert (tmp_path / "img_1.png").read_bytes() == b"the user's own"  # and the refusal removes nothing


def test_unclaimed_numbers_a_taken_name(tmp_path):
    first = tmp_path / "notes.md"
    assert content.unclaimed(first) == first
    first.write_text("x")
    assert content.unclaimed(first) == tmp_path / "notes-2.md"
    (tmp_path / "notes-2.md").write_text("x")
    assert content.unclaimed(first) == tmp_path / "notes-3.md"


def test_save_image_hostile_stems_stay_inside_out_dir(tmp_path):
    b64 = base64.b64encode(b"x").decode()
    for stem, expected in (
        ("../../evil", "evil.png"),
        ("a/b/c", "c.png"),
        ("..", "image.png"),
        ("", "image.png"),
    ):
        out_dir = tmp_path / stem.replace("/", "_").replace(".", "_")
        path = content.save_image(b64, out_dir, stem, "png")
        assert path.parent == out_dir  # never escapes
        assert path.name == expected
        assert path.exists()
