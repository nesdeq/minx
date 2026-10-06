"""Files crossing the API boundary: attachments in, generated images out."""

from __future__ import annotations

import base64
import mimetypes
import os
from pathlib import Path

# the image types the API takes, typed here since mimetypes knows no webp before Python 3.11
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


def safe_name(name: str, fallback: str) -> str:
    """One safe path component from an API-supplied name, so it cannot escape; '', '.' and '..' take the fallback."""
    leaf = Path(name).name
    return fallback if leaf in ("", "..") else leaf


def name_max(directory: Path) -> int | None:
    """The longest file name, in bytes, the filesystem under directory takes, asked of its nearest existing folder; None when it will not say."""
    probe = directory
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return int(os.pathconf(probe, "PC_NAME_MAX"))
    except (OSError, ValueError, AttributeError):
        return None


def unclaimed(path: Path) -> Path:
    """The path itself, or its first numbered sibling when it is already taken."""
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return candidate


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
        "filename": p.name,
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
    """Writes one base64 image under out_dir on a name nothing holds yet, removing it if the write fails; the API-supplied stem reduces to a safe leaf, and bad base64 raises ValueError before a byte lands."""
    stem = safe_name(stem, "image")
    data = base64.b64decode(b64, validate=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = unclaimed(out_dir / f"{stem}.{output_format}")
    created = False
    try:
        with path.open("xb") as fh:  # exclusive: a file that appeared since the name was chosen stays untouched
            created = True
            fh.write(data)
    except BaseException:
        if created:
            path.unlink(missing_ok=True)  # a truncated image would pass for the whole one
        raise
    return path
