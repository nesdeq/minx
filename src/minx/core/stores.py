"""Hosted storage: vector-store uploads for file_search, container file downloads for code_interpreter."""

from __future__ import annotations

from pathlib import Path

from minx import ui
from minx.core.content import safe_name, unclaimed
from minx.settings import Settings


def _drop_created(client, created: str | None) -> None:
    """Deletes the vector store this call created, if any: kept, it would sit unrecorded and billed holding nothing."""
    if created is None:
        return
    try:
        client.vector_stores.delete(created)
    except Exception as exc:
        ui.warn(f"vector store {created} not deleted: {exc}")


def add_file(client, settings: Settings, path: str) -> None:
    """Uploads a file into the session vector store, creating the store if needed, and records both only once the file is indexed."""
    p = Path(path).expanduser()
    if not p.is_file():
        ui.warn(f"not a file: {p}")
        return
    created = None
    if settings.vector_store_ids:
        store_id = settings.vector_store_ids[0]
    else:
        store_id = created = client.vector_stores.create(name="minx").id
        ui.status(f"vector store created: {created}")
    try:
        with p.open("rb") as fh:
            vs_file = client.vector_stores.files.upload_and_poll(vector_store_id=store_id, file=fh)
    except BaseException:
        _drop_created(client, created)
        raise
    if vs_file.status != "completed":
        # the upload returns normally when ingestion failed or was cancelled
        _drop_created(client, created)
        reason = getattr(vs_file.last_error, "message", None) or vs_file.status
        ui.warn(f"{p.name} was not indexed ({reason}); nothing was recorded")
        return
    if created is not None:
        settings.vector_store_ids.append(created)
    settings.enable_tool("file_search")
    ui.status(f"uploaded {p.name}: {vs_file.status}")


def download_container_files(
    client, out_dir: Path, refs: list[tuple[str, str, str]]
) -> None:
    """Streams cited code_interpreter artifacts to disk before their container expires, each under a name nothing holds yet."""
    for container_id, file_id, filename in refs:
        if not (container_id and file_id):
            continue
        created: Path | None = None
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            # both names are API-controlled; neither may escape out_dir
            target = unclaimed(out_dir / safe_name(filename, safe_name(file_id, "artifact")))
            with client.containers.files.content.with_streaming_response.retrieve(
                file_id, container_id=container_id
            ) as response:
                with target.open("xb") as fh:  # exclusive: a file that appeared since the name was chosen stays untouched
                    created = target
                    for chunk in response.iter_bytes():
                        fh.write(chunk)
            ui.status(f"container file saved: {target}")
        except Exception as exc:
            if created is not None:
                created.unlink(missing_ok=True)  # a half-written artifact would pass for the whole one
            ui.warn(f"could not download {filename or file_id}: {exc}")
