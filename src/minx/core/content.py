"""Files crossing the API boundary: attachments in, generated images out."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# the API's per-input bounds, checked against raw size (it bills the file, not
# the base64 string): 50 MB for documents, 512 MB of image payload per request
ATTACHMENT_LIMIT_BYTES = 50_000_000
IMAGE_LIMIT_BYTES = 512_000_000


def safe_name(name: str, fallback: str) -> str:
    """Reduces an API-supplied name to one safe path component so it can never
    escape its target directory; '', '.' and '..' take the fallback."""
    leaf = Path(name).name
    return fallback if leaf in ("", "..") else leaf


def encode_attachment(path: str | Path) -> dict:
    """Builds an input_image or input_file content part with inline base64 data."""
    p = Path(path).expanduser()
    is_image = p.suffix.lower() in IMAGE_SUFFIXES
    limit = IMAGE_LIMIT_BYTES if is_image else ATTACHMENT_LIMIT_BYTES
    size = p.stat().st_size
    if size > limit:
        raise ValueError(
            f"attachment is {size / 1_000_000:.0f} MB; the API caps "
            f"{'image' if is_image else 'file'} inputs at {limit // 1_000_000} MB"
        )
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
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
    """Writes one base64 payload (final image or partial frame) under out_dir;
    the API-supplied stem reduces to a safe leaf so it cannot escape."""
    stem = safe_name(stem, "image")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{stem}.{output_format}"
    path.write_bytes(base64.b64decode(b64))
    return path
