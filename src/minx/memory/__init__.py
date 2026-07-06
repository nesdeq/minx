"""Two-tier persistent memory: package facade.

Tier 1, digest: the "## Core" bullets of memory.md, composed into the
instructions at session start (byte-stable, cache-safe). Tier 2, archive:
searchable storage behind the search_memory / save_memory tools. Backends
live in minx.memory.backends; this module owns the process-wide singleton,
the tool entry points, and background auto-retention.

A module lock serializes backend access: auto-retention runs on a background
thread and embedded Qdrant is not safe for concurrent use.
"""

from __future__ import annotations

import threading

from minx import ui
from minx.memory.backends import FileMemory, Mem0Memory, MemoryBackendError

__all__ = [
    "FileMemory",
    "forget",
    "list_entries",
    "Mem0Memory",
    "MemoryBackendError",
    "auto_add",
    "configure",
    "flush",
    "get",
    "tool_save",
    "tool_search",
]

_lock = threading.Lock()
_backend: FileMemory | Mem0Memory | None = None
_auto_threads: list[threading.Thread] = []


def configure(settings) -> None:
    """Builds the backend chosen by settings; raises MemoryBackendError."""
    global _backend
    try:
        if settings.memory == "off":
            _backend = None
        elif settings.memory == "file":
            _backend = FileMemory(settings.memory_dir)
        elif settings.memory == "mem0":
            _backend = Mem0Memory(settings.memory_dir, settings.memory_user)
        else:
            raise MemoryBackendError(f"unknown memory mode {settings.memory!r}")
    except MemoryBackendError:
        raise
    except Exception as exc:
        # Any init failure (e.g. the embedded Qdrant store locked by another
        # minx session) must be catchable as a backend error so the caller
        # can fall back instead of crashing.
        raise MemoryBackendError(
            f"memory backend failed to initialize: {type(exc).__name__}: {exc}"
        ) from exc


def get() -> FileMemory | Mem0Memory | None:
    return _backend


def tool_search(query: str, max_results: int | None) -> str:
    if _backend is None:
        return "error: memory is disabled"
    try:
        with _lock:
            results = _backend.search(query, max_results)
    except Exception as exc:
        return f"error: memory search failed: {type(exc).__name__}: {exc}"
    if not results:
        return "no matching memories"
    return "\n".join(results)


def tool_save(content: str, core: bool) -> str:
    if _backend is None:
        return "error: memory is disabled"
    try:
        with _lock:
            return _backend.save(content, core)
    except Exception as exc:
        return f"error: memory save failed: {type(exc).__name__}: {exc}"


def list_entries() -> list[str]:
    if _backend is None:
        return []
    try:
        with _lock:
            return _backend.entries()
    except Exception as exc:
        return [f"error: memory list failed: {type(exc).__name__}: {exc}"]


def forget(target: str) -> str:
    if _backend is None:
        return "error: memory is disabled"
    try:
        with _lock:
            return _backend.forget(target)
    except Exception as exc:
        return f"error: memory forget failed: {type(exc).__name__}: {exc}"


def auto_add(user_text: str, assistant_text: str) -> None:
    """Fire-and-forget retention; never blocks the REPL."""
    if _backend is None:
        return
    _auto_threads[:] = [t for t in _auto_threads if t.is_alive()]
    thread = threading.Thread(
        target=_auto_worker, args=(user_text, assistant_text), daemon=True
    )
    _auto_threads.append(thread)
    thread.start()


def _auto_worker(user_text: str, assistant_text: str) -> None:
    try:
        with _lock:
            _backend.auto_add(user_text, assistant_text)
    except Exception as exc:
        ui.warn(f"auto-memory failed: {type(exc).__name__}: {exc}")


def flush() -> None:
    """Waits for outstanding auto-retention writes, then closes the backend."""
    pending = [t for t in _auto_threads if t.is_alive()]
    if pending:
        ui.status(f"flushing {len(pending)} memory write(s)...")
        for thread in pending:
            thread.join()
    if _backend is not None:
        try:
            _backend.close()
        except Exception as exc:
            ui.warn(f"memory close failed: {type(exc).__name__}: {exc}")
