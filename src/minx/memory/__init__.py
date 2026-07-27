"""Persistent memory on a single mem0 store: package facade.

One store, two views. The digest view is every core-tier entry, composed into
the instructions at session start and pushed through the digest listener the
moment a core fact changes, so the model never runs a session on stale core
facts. The archive view is every entry, reachable through the search_memory /
save_memory tools; save supersedes outdated entries via its replaces needle
(mem0 2.0 is ADD-only and consolidates nothing itself).

Retention is dual: explicit save_memory calls store verbatim (tier core or
saved), and a background thread extracts facts from every completed turn
(tier auto, branded unverified in search results).

A module lock serializes backend access: auto-retention runs on a background
thread and embedded Qdrant is not safe for concurrent use.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from minx import ui
from minx.memory.backends import Mem0Memory, MemoryBackendError

# bounds exit against a wedged write; unfinished daemon threads die with the process
FLUSH_JOIN_SECONDS = 90.0

# bounded lock wait; interactive callers get a busy error instead of a frozen REPL
LOCK_WAIT_SECONDS = 45.0

_BUSY = "error: memory is busy (a background write is in flight); try again shortly"

__all__ = [
    "forget",
    "list_entries",
    "Mem0Memory",
    "MemoryBackendError",
    "auto_add",
    "configure",
    "digest",
    "flush",
    "get",
    "set_digest_listener",
    "tool_save",
    "tool_search",
    "TOOL_DEFINITIONS",
    "HANDLERS",
]

_lock = threading.Lock()
_backend: Mem0Memory | None = None
_auto_threads: list[threading.Thread] = []
_digest_listener: Callable[[str | None], None] | None = None
_last_digest: str | None = None


def configure(settings) -> None:
    """Builds the mem0 backend; raises MemoryBackendError on any failure.
    Memory is not optional: the caller treats a raise as fatal to startup."""
    global _backend, _last_digest
    _last_digest = None
    try:
        _backend = Mem0Memory(settings.memory_dir, settings.memory_user)
    except MemoryBackendError:
        raise
    except Exception as exc:
        # Any init failure (e.g. the embedded Qdrant store locked by another
        # minx session) must surface as one typed, catchable error.
        raise MemoryBackendError(
            f"memory backend failed to initialize: {type(exc).__name__}: {exc}"
        ) from exc


def get() -> Mem0Memory | None:
    return _backend


def set_digest_listener(listener: Callable[[str | None], None] | None) -> None:
    """Registers the callback that receives the digest after every change to
    the store (main thread only; auto-retention never fires it)."""
    global _digest_listener
    _digest_listener = listener


def digest() -> str | None:
    """Current core digest, refreshing the module cache; on a busy lock the
    last known digest stands rather than silently blanking the instructions."""
    global _last_digest
    if _backend is None:
        return None
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        ui.warn("memory is busy; digest unchanged")
        return _last_digest
    try:
        _last_digest = _backend.digest()
    except Exception as exc:
        ui.warn(f"memory digest failed: {type(exc).__name__}: {exc}")
    finally:
        _lock.release()
    return _last_digest


def _refresh_digest_locked() -> None:
    """Recomputes the digest under the already-held lock; an identical result
    leaves the instruction bytes (and the prompt cache) untouched."""
    global _last_digest
    if _backend is None:
        return
    try:
        _last_digest = _backend.digest()
    except Exception as exc:
        ui.warn(f"memory digest refresh failed: {type(exc).__name__}: {exc}")


def _notify_digest() -> None:
    if _digest_listener is not None:
        _digest_listener(_last_digest)


def tool_search(query: str, max_results: int | None) -> str:
    if _backend is None:
        return "error: memory is disabled"
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return _BUSY
    try:
        if not query.strip():
            results = _backend.recent(max_results)
            if not results:
                return "no memories stored yet"
        else:
            try:
                results = _backend.search(query, max_results)
            except Exception:
                # one retry: query embedding rides a network call and a
                # transient failure must not read as an empty archive
                results = _backend.search(query, max_results)
    except Exception as exc:
        return f"error: memory search failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()
    if not results:
        return "no matching memories"
    return "\n".join(results)


def tool_save(content: str, core: bool, replaces: str | None) -> str:
    if _backend is None:
        return "error: memory is disabled"
    if not _lock.acquire(timeout=LOCK_WAIT_SECONDS):
        return _BUSY
    try:
        result = _backend.save(content, core, replaces)
        _refresh_digest_locked()
    except Exception as exc:
        return f"error: memory save failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()
    _notify_digest()
    return result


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
        result = _backend.forget(target)
        _refresh_digest_locked()
    except Exception as exc:
        return f"error: memory forget failed: {type(exc).__name__}: {exc}"
    finally:
        _lock.release()
    _notify_digest()
    return result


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
        # close under the lock: tearing the store down beneath an abandoned
        # write leaves that thread writing into a half-closed backend
        held = _lock.acquire(timeout=LOCK_WAIT_SECONDS)
        if not held:
            ui.warn("a memory write is still in flight; closing the store anyway")
        try:
            _backend.close()
        except Exception as exc:
            ui.warn(f"memory close failed: {type(exc).__name__}: {exc}")
        finally:
            if held:
                _lock.release()


TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "name": "search_memory",
        "description": (
            "Search the user's persistent memory archive for facts from past "
            "sessions. Every result is timestamped and tier-marked: core and "
            "saved entries were stated by the user; auto entries were "
            "machine-extracted from conversations and may be wrong, so never "
            "present one as confirmed fact. An empty query lists the newest "
            "entries. On conflicts prefer recent entries."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords to look for; an empty string lists the newest entries.",
                },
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
            "Persist a fact about the user to long-term memory. Call it the "
            "same turn the user shares durable information or asks you to "
            "remember something; do not wait for a later turn. Set core=true "
            "for facts about the user that stay true across sessions and hold "
            "whatever machine or context they run you from: name, age, "
            "pronouns, home location and timezone, languages they speak, "
            "profession, hard constraints (allergies, accessibility needs), "
            "and standing tastes they state about themselves (genres, "
            "subjects, people, tools, styles they love or hate). A plainly "
            "stated 'I love X' or 'I can't stand Y' is core, not chatter. "
            "Keep core=false for volatile, one-off, or host-specific facts. "
            "When a fact "
            "changes or corrects an earlier one, set replaces so the outdated "
            "entries are deleted instead of left to contradict the new fact."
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
                "replaces": {
                    "type": ["string", "null"],
                    "description": (
                        "Distinctive text from the outdated memory this fact "
                        "supersedes; every entry containing it is deleted "
                        "first, so choose text unique to the outdated fact. "
                        "Null when nothing is being corrected."
                    ),
                },
            },
            "required": ["content", "core", "replaces"],
            "additionalProperties": False,
        },
    },
]


def _run_search(args: dict) -> str:
    return tool_search(args["query"], args.get("max_results"))


def _run_save(args: dict) -> str:
    return tool_save(args["content"], bool(args.get("core")), args.get("replaces"))


HANDLERS = {
    "search_memory": _run_search,
    "save_memory": _run_save,
}
