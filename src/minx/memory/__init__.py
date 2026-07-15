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
import time

from minx import ui
from minx.memory.backends import FileMemory, Mem0Memory, MemoryBackendError

# bounds exit against a wedged write; unfinished daemon threads die with the process
FLUSH_JOIN_SECONDS = 90.0

# bounded lock wait; interactive callers get a busy error instead of a frozen REPL
LOCK_WAIT_SECONDS = 45.0

_BUSY = "error: memory is busy (a background write is in flight); try again shortly"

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
    "TOOL_DEFINITIONS",
    "HANDLERS",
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
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return _BUSY
    try:
        results = _backend.search(query, max_results)
    except Exception as exc:
        return f"error: memory search failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()
    if not results:
        return "no matching memories"
    return "\n".join(results)


def tool_save(content: str, core: bool) -> str:
    if _backend is None:
        return "error: memory is disabled"
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return _BUSY
    try:
        return _backend.save(content, core)
    except Exception as exc:
        return f"error: memory save failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()


def list_entries() -> list[str]:
    if _backend is None:
        return []
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return [_BUSY]
    try:
        return _backend.entries()
    except Exception as exc:
        return [f"error: memory list failed: {type(exc).__name__}: {exc}"]
    finally:
        _lock.release()


def forget(target: str) -> str:
    if _backend is None:
        return "error: memory is disabled"
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return _BUSY
    try:
        return _backend.forget(target)
    except Exception as exc:
        return f"error: memory forget failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()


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
    backend = _backend
    if backend is None:  # disabled between scheduling and running
        return
    try:
        with _lock:
            backend.auto_add(user_text, assistant_text)
    except Exception as exc:
        ui.warn(f"auto-memory failed: {type(exc).__name__}: {exc}")


def flush() -> None:
    """Bounded wait for outstanding auto-retention writes, then backend close;
    a write hung past the deadline is abandoned (daemon thread)."""
    pending = [t for t in _auto_threads if t.is_alive()]
    if pending:
        ui.status(f"flushing {len(pending)} memory write(s)...")
        deadline = time.monotonic() + FLUSH_JOIN_SECONDS
        for thread in pending:
            thread.join(max(0.0, deadline - time.monotonic()))
        hung = sum(1 for t in pending if t.is_alive())
        if hung:
            ui.warn(
                f"{hung} memory write(s) still hung after {FLUSH_JOIN_SECONDS:g}s; abandoned"
            )
    if _backend is not None:
        try:
            _backend.close()
        except Exception as exc:
            ui.warn(f"memory close failed: {type(exc).__name__}: {exc}")


TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "name": "search_memory",
        "description": (
            "Search the user's persistent memory archive for facts from past "
            "sessions. Results are timestamped where recorded; on conflicts "
            "prefer recent entries."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for."},
                "max_results": {
                    "type": ["integer", "null"],
                    "description": "Cap on results; null uses the backend default.",
                },
            },
            "required": ["query", "max_results"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "save_memory",
        "description": (
            "Persist a fact about the user to long-term memory. Call it the same "
            "turn the user shares durable information or asks you to remember "
            "something; do not wait for a later turn. Set core=true for facts "
            "about the user that stay true across sessions and hold whatever "
            "machine or context they run you from: name, age, pronouns, home "
            "location and timezone, languages they speak, profession, hard "
            "constraints (allergies, accessibility needs), and standing "
            "preferences (units, tone, format). Keep core=false for volatile, "
            "one-off, or host-specific facts."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "The fact, stated plainly and self-contained.",
                },
                "core": {
                    "type": "boolean",
                    "description": (
                        "True promotes the fact into the always-loaded digest; "
                        "reserve it for durable personal facts that stay true "
                        "across sessions and change your defaults."
                    ),
                },
            },
            "required": ["content", "core"],
            "additionalProperties": False,
        },
    },
]


def _run_search(args: dict) -> str:
    return tool_search(args["query"], args.get("max_results"))


def _run_save(args: dict) -> str:
    return tool_save(args["content"], bool(args.get("core")))


HANDLERS = {
    "search_memory": _run_search,
    "save_memory": _run_save,
}
