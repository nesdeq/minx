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
