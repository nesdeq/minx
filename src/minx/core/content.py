"""What crosses the API boundary, text it can encode, attachments in and generated images out, and the safe-name and write primitives every module shares."""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import mimetypes
import os
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

# the image types the API takes, typed here since the platform's mimetypes table may lack one
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
IMAGE_SUFFIXES = tuple(IMAGE_TYPES)

# the API's raw-size bounds (it bills the file, not the base64): 50 MB a document; 512 MB of images is per request, so one image is checked here and the API judges the sum
ATTACHMENT_LIMIT_BYTES = 50_000_000
IMAGE_LIMIT_BYTES = 512_000_000

# what open() asks the kernel for when creating a file, before the umask applies
OPEN_CREATION_MODE = (
    stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH
)
# the modes of a file and a folder that hold what was said: the owner's alone
PRIVATE_FILE = stat.S_IRUSR | stat.S_IWUSR
PRIVATE_DIR = stat.S_IRWXU
# the characters tempfile.mkstemp puts after a prefix (CPython's _RandomNameSequence: eight, all ASCII)
_MKSTEMP_CHARACTERS = 8


def safe_name(name: str, fallback: str) -> str:
    """One safe path component from an API-supplied name, so it cannot escape; '', '.' and '..' take the fallback."""
    leaf = Path(name).name
    return fallback if leaf in ("", "..") else leaf


def stamp() -> str:
    """The local time a new file's name carries, by the clock the day folder is named by."""
    return dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")


def name_max(directory: Path) -> int | None:
    """The longest file name, in bytes, the filesystem under directory takes, asked of its nearest existing folder; None when it will not say."""
    probe = directory
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(os.pathconf(probe, "PC_NAME_MAX"))
    except OSError:
        return None


def claim(path: Path, mode: int = OPEN_CREATION_MODE) -> tuple[Path, int]:
    """Creates a new file at path, or at its first numbered sibling nothing holds, exclusively; returns where, and a descriptor open for writing."""
    candidate, n = path, 1
    while True:
        try:
            return candidate, os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        except FileExistsError:  # a file, a directory or a dangling link holds the name; it stays as it is
            n += 1
            candidate = _numbered(path, n)


def _cut(text: str, room: int) -> str:
    """The longest start of text that takes at most room bytes as UTF-8, never ending inside a character."""
    return text.encode("utf-8")[: max(room, 0)].decode("utf-8", "ignore")


def _numbered(path: Path, n: int) -> Path:
    """path's nth sibling, its stem cut where the number would push a name that fit past what the folder takes."""
    tail = f"-{n}{path.suffix}"
    stem = path.stem
    limit = name_max(path.parent)
    if limit is not None:
        stem = _cut(stem, limit - len(tail.encode("utf-8")))
    return path.with_name(stem + tail)


@contextlib.contextmanager
def created(path: Path, mode: int = OPEN_CREATION_MODE) -> Iterator[tuple[Path, BinaryIO]]:
    """claim as a binary handle; a block that fails, Ctrl+C included, removes the file, so a truncated one never passes for the whole."""
    path, fd = claim(path, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            yield path, fh
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def write_atomic(path: Path, text: str, mode: int | None = None) -> None:
    """Replaces path whole through a synced temp file beside it, given mode or mkstemp's owner-only one from the first byte; a failure leaves the old file and no temp."""
    name = path.name
    limit = name_max(path.parent)
    if limit is not None:
        # the temp file is .<name>.<mkstemp's characters>, which a name at the limit leaves no room for
        name = _cut(name, limit - len("..") - _MKSTEMP_CHARACTERS)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.")
    try:
        # newline="" writes the text's own line endings, so a CRLF file stays CRLF
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())  # a crash between write and rename must not leave an empty file in its place
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def encodable(value):
    """Text, or a JSON value holding some, with each lone surrogate as ?: UTF-8 has no form for one, and the SDK raises on a request that carries it."""
    if isinstance(value, str):
        return value if value.isascii() else value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [encodable(entry) for entry in value]
    if isinstance(value, dict):
        return {key: encodable(entry) for key, entry in value.items()}
    return value


def encode_attachment(path: str | Path) -> dict:
    """Builds an input_image or input_file content part with inline base64 data."""
    p = Path(path).expanduser()
    is_image = p.suffix.lower() in IMAGE_SUFFIXES
    limit = IMAGE_LIMIT_BYTES if is_image else ATTACHMENT_LIMIT_BYTES
    size = p.stat().st_size
    if size > limit:
        raise ValueError(
            f"attachment is {size:,} bytes; the API caps "
            f"{'image' if is_image else 'file'} inputs at {limit:,}"
        )
    mime = IMAGE_TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    data = base64.b64encode(p.read_bytes()).decode("ascii")
    if is_image:
        return {"type": "input_image", "image_url": f"data:{mime};base64,{data}"}
    return {
        "type": "input_file",
        "filename": encodable(p.name),
        "file_data": f"data:{mime};base64,{data}",
    }


def user_message(text: str, attachments: list[dict]) -> dict:
    """One user input item combining text and any queued attachments."""
    if not attachments:
        return {"role": "user", "content": text}
    content: list[dict] = [{"type": "input_text", "text": text}]
    content.extend(attachments)
    return {"role": "user", "content": content}


def save_image(b64: str, out_dir: Path, stem: str, output_format: str) -> Path:
    """Writes one base64 image under out_dir on a name nothing holds yet; the API-supplied stem reduces to a safe leaf, and bad base64 raises ValueError before a byte lands."""
    stem = safe_name(stem, "image")
    data = base64.b64decode(b64, validate=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    with created(out_dir / f"{stem}.{output_format}") as (path, fh):
        fh.write(data)
    return path
