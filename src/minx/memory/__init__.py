"""The memory facade over one mem0 store: the lock, the tool entry points, the digest listener, and retention."""

from __future__ import annotations

import threading
from collections.abc import Callable

from minx import ui
from minx.memory.backends import (
    EMBEDDING_MODEL,
    LLM_CONFIG,
    Mem0Memory,
    MemoryBackendError,
)

__all__ = [
    "DIGEST_CHANGED",
    "HANDLERS",
    "INSTRUCTIONS",
    "NO_MATCHES",
    "NO_MEMORIES",
    "TOOL_DEFINITIONS",
    "Mem0Memory",
    "MemoryBackendError",
    "activity",
    "auto_add",
    "configure",
    "digest",
    "flush",
    "forget",
    "get",
    "list_entries",
    "reload_digest",
    "save",
    "set_digest_listener",
    "tool_search",
]

# embedded Qdrant is not safe against the background writes; waits have no deadline, the HTTP call bounds them and Ctrl+C breaks them
_lock = threading.Lock()
_backend: Mem0Memory | None = None
# the background writes, saves and extractions alike, each waiting for the one before
_writes: list[threading.Thread] = []
_digest_listener: Callable[[str | None], None] | None = None
_last_digest: str | None = None

# tool_search's two empty answers, which executors shows as zero hits
NO_MEMORIES = "no memories stored yet"
NO_MATCHES = "no matching memories"
DIGEST_CHANGED = " (digest changed; the next request carries it)"
# what every entry point answers before configure opens the store and after flush closes it
_NOT_OPEN = "error: the memory store is not open"


def configure(settings) -> None:
    """Builds the mem0 backend and reads its first digest; any failure raises MemoryBackendError, fatal to startup."""
    global _backend, _last_digest
    _last_digest = None
    try:
        _backend = Mem0Memory(settings.memory_dir, settings.memory_user)
    except MemoryBackendError:
        raise
    except Exception as exc:
        # every init failure surfaces typed
        raise MemoryBackendError(
            f"memory backend failed to initialize: {type(exc).__name__}: {exc}"
        ) from exc
    try:
        _last_digest = _backend.digest()
    except BaseException as exc:
        # the store opened for a start that fails or is interrupted is closed, and a close error must not mask why
        backend, _backend = _backend, None
        try:
            backend.close()
        except Exception:
            pass
        if not isinstance(exc, Exception):
            raise  # Ctrl+C stays an interrupt
        # with no digest to fall back on, starting would read as an empty memory
        raise MemoryBackendError(f"memory digest failed to load: {type(exc).__name__}: {exc}") from exc


def get() -> Mem0Memory | None:
    return _backend


def activity() -> dict:
    """mem0's calls at OpenAI since start, by operation, and the models it makes them with; zeros with no store open."""
    backend = _backend
    if backend is None:
        searches = saves = extractions = 0
    else:
        searches, saves, extractions = backend.searches, backend.saves, backend.extractions
    return {
        "searches": searches,
        "saves": saves,
        "extractions": extractions,
        "llm_model": LLM_CONFIG["model"],
        "embedding_model": EMBEDDING_MODEL,
    }


def set_digest_listener(listener: Callable[[str | None], None] | None) -> None:
    """Registers the callback that receives the digest after every save and forget; auto-retention never fires it."""
    global _digest_listener
    _digest_listener = listener


def reload_digest() -> str | None:
    """The core digest read fresh from the store and kept as the last one; raises when the read fails."""
    global _last_digest
    if _backend is None:
        return None
    with _lock:
        _last_digest = _backend.digest()
    return _last_digest


def digest() -> str | None:
    """The core digest as configure, a save, a forget or reload_digest last read it; the store is not read again here."""
    if _backend is None:
        return None
    return _last_digest


def _refresh_digest_locked() -> None:
    """Recomputes the digest under the held lock; an identical result keeps the instruction bytes and the prompt cache."""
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
        return _NOT_OPEN
    try:
        with _lock:
            if not query.strip():
                results = _backend.recent(max_results)
                if not results:
                    return NO_MEMORIES
            else:
                # no retry of our own: mem0's OpenAI client already retries a transient failure, and any other fails the same again
                results = _backend.search(query, max_results)
    except Exception as exc:
        return f"error: memory search failed: {type(exc).__name__}: {exc}"
    if not results:
        return NO_MATCHES
    return "\n".join(results)


def _mutate(verb: str, change: Callable[[Mem0Memory], str]) -> str:
    """Runs one store change under the lock, then refreshes the digest and hands it to the listener, even when the change fails."""
    backend = _backend
    if backend is None:
        return _NOT_OPEN
    try:
        with _lock:
            try:
                result = change(backend)
            finally:
                _refresh_digest_locked()  # a failure midway may still have changed the store
    except Exception as exc:
        result = f"error: memory {verb} failed: {type(exc).__name__}: {exc}"
    finally:
        _notify_digest()  # after a Ctrl+C too, which the except lets through
    return result


def save(content: str, core: bool, replaces: str | None) -> str:
    """Queues a save behind every write before it and returns at once, so no turn or prompt waits on mem0; its result is reported when it lands."""
    if _backend is None:
        return _NOT_OPEN
    _write_later(lambda: _save_now(content, core, replaces))
    where = "the core digest" if core else "the archive"
    return f"saving to {where}" + (f", replacing entries that contain {replaces!r}" if replaces else "")


def _save_now(content: str, core: bool, replaces: str | None) -> None:
    before = _last_digest
    result = _mutate("save", lambda backend: backend.save(content, core, replaces))
    if result.startswith("error:"):
        ui.warn(result.removeprefix("error: "))
    else:
        ui.status(f"memory: {result}" + (DIGEST_CHANGED if _last_digest != before else ""))


def list_entries() -> list[str]:
    if _backend is None:
        return [_NOT_OPEN]
    try:
        with _lock:
            return _backend.entries()
    except Exception as exc:
        return [f"error: memory list failed: {type(exc).__name__}: {exc}"]


def forget(target: str) -> str:
    """Deletes once every write queued before it has landed, so a fact saved a moment ago is in the store when the forget looks for it."""
    if _writes:
        _writes[-1].join()  # each write waits for the one before it, so the last one ending means all have
    return _mutate("forget", lambda backend: backend.forget(target))


def _write_later(job: Callable[[], None]) -> None:
    """Runs one write on a daemon thread once every write queued before it has run, so writes land in the order they were asked for."""
    _writes[:] = [t for t in _writes if t.is_alive()]
    before = _writes[-1] if _writes else None

    def run() -> None:
        if before is not None:
            before.join()  # a save that replaces an earlier fact must never land before it
        job()

    thread = threading.Thread(target=run, daemon=True)
    _writes.append(thread)
    thread.start()


def auto_add(user_text: str, assistant_text: str) -> None:
    """Fire-and-forget retention; never blocks the REPL."""
    if _backend is None:
        return
    _write_later(lambda: _auto_worker(user_text, assistant_text))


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
    """Waits out pending background writes without a deadline, then closes the backend; Ctrl+C abandons both to process exit."""
    global _backend
    pending = [t for t in _writes if t.is_alive()]
    abandoned = False
    if pending:
        ui.status(f"flushing {len(pending)} memory write(s), Ctrl+C to abandon...")
        try:
            for thread in pending:
                thread.join()
        except KeyboardInterrupt:
            ui.ensure_line_start()
            ui.warn(
                f"{sum(1 for t in pending if t.is_alive())} memory write(s) abandoned"
            )
            abandoned = True
    backend, _backend = _backend, None
    if backend is None:
        return
    try:
        # an abandoned write holds the lock until it ends, so it is not waited for; process exit closes the store
        if not _lock.acquire(blocking=not abandoned):
            return
        try:
            backend.close()  # under the lock: a write in flight must not meet a half-closed backend
        finally:
            _lock.release()
    except KeyboardInterrupt:
        ui.ensure_line_start()
        ui.warn("memory close abandoned")
    except Exception as exc:
        ui.warn(f"memory close failed: {type(exc).__name__}: {exc}")


# what the model does with memory, appended to every base instructions; the tool descriptions below repeat the core criterion
INSTRUCTIONS = (
    " You have persistent memory across sessions: a core digest of "
    "durable facts rides these instructions when present, and a "
    "searchable archive holds everything else. Search it to ground your "
    "reply, not just before asking: call search_memory before asking the "
    "user for a personal fact (location, name, preferences, setup), and "
    "whenever their message references a person, title, work, topic, or "
    "preference you might already have context on, before you answer; ask "
    "the user only when the archive comes up empty. Archive "
    "entries marked auto were machine-extracted and may be wrong; "
    "never present one as confirmed, and never promote one to core "
    "unless the user states it themselves. The turn the user shares a "
    "durable fact or a correction, call save_memory that same turn, "
    "before you finish replying; never defer it. Set core=true for "
    "facts that stay true across sessions and hold whatever machine "
    "or context they run you from: name, age, pronouns, home location "
    "and timezone, languages, profession, hard constraints, and standing "
    "tastes the user states about themselves (the genres, subjects, "
    "people, tools, and styles they love or hate). A plainly stated 'I "
    "love X' or 'I can't stand Y' is a core fact, not chatter. Keep "
    "core=false for volatile, one-off, or host-specific facts. When a "
    "fact changes, set replaces to distinctive text "
    "from the outdated memory so it is deleted, never left to "
    "contradict the new fact. A save runs in the background and a core "
    "one reaches the digest as soon as it is written."
)

TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "name": "search_memory",
        "description": (
            "Search the user's persistent memory archive for facts from past "
            "sessions. Every result is timestamped (local time) and tier-marked: "
            "core and saved entries were saved on purpose, by save_memory or the "
            "user's own /memory command; auto entries were machine-extracted from "
            "conversations and may be wrong, so never present one as confirmed "
            "fact. An empty query lists the newest entries. On conflicts prefer "
            "recent entries."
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
                    "description": "Cap on results; null leaves a search to mem0's default and an empty query uncapped.",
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
                        "supersedes; once the new fact is saved, every entry "
                        "of any tier containing it is deleted, so choose text "
                        "unique to the outdated fact. Null when nothing is "
                        "being corrected."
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
    return save(args["content"], bool(args.get("core")), args.get("replaces"))


HANDLERS = {
    "search_memory": _run_search,
    "save_memory": _run_save,
}
