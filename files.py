"""Files crossing the API boundary: attachments in, generated images out."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def encode_attachment(path: str | Path) -> dict:
    """Builds an input_image or input_file content part with inline base64 data."""
    p = Path(path).expanduser()
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    data = base64.b64encode(p.read_bytes()).decode("ascii")
    if p.suffix.lower() in IMAGE_SUFFIXES:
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
    """Writes one base64 payload (final image or partial frame) under out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{stem}.{output_format}"
    path.write_bytes(base64.b64decode(b64))
    return path
