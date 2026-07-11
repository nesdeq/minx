"""Hosted storage helpers: vector stores for file_search, container file
downloads for code_interpreter artifacts."""

from __future__ import annotations

from pathlib import Path

from minx import ui
from minx.core.content import safe_name
from minx.settings import Settings


def add_file(client, settings: Settings, path: str) -> None:
    """Uploads a file into the session vector store, creating the store first
    if needed, and enables the file_search tool."""
    p = Path(path).expanduser()
    if not p.is_file():
        ui.warn(f"not a file: {p}")
        return
    if not settings.vector_store_ids:
        store = client.vector_stores.create(name="minx")
        settings.vector_store_ids.append(store.id)
        ui.status(f"vector store created: {store.id}")
    with p.open("rb") as fh:
        vs_file = client.vector_stores.files.upload_and_poll(
            vector_store_id=settings.vector_store_ids[0], file=fh
        )
    settings.enable_tool("file_search")
    ui.status(f"uploaded {p.name}: {vs_file.status}")


def download_container_files(
    client, out_dir: Path, refs: list[tuple[str, str, str]]
) -> None:
    """Fetches cited code_interpreter artifacts before their container expires."""
    for container_id, file_id, filename in refs:
        if not (container_id and file_id):
            continue
        try:
            content = client.containers.files.content.retrieve(
                file_id, container_id=container_id
            )
            out_dir.mkdir(parents=True, exist_ok=True)
            # both names are API-controlled; neither may escape out_dir
            target = out_dir / safe_name(filename, safe_name(file_id, "artifact"))
            target.write_bytes(content.read())
            ui.status(f"container file saved: {target}")
        except Exception as exc:
            ui.warn(f"could not download {filename or file_id}: {exc}")
