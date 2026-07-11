"""Memory archive backends.

FileMemory: zero-dependency markdown file, keyword search, and the owner of
the digest ("## Core") in every mode. Mem0Memory: mem0 library archive
(embedded Qdrant, hybrid retrieval, one gpt-5-mini call per inferred add)
composed with FileMemory for the digest tier.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import getpass
import os
import re
import warnings
from contextlib import contextmanager
from pathlib import Path

CORE_HEADER = "## Core"
LOG_HEADER = "## Log"

# mem0's get_all pages at top_k (library default 20) with no offset to page
# further, so listing "everything" means one explicitly-bounded call. The
# bound is reported to the user whenever it is actually hit.
GET_ALL_TOP_K = 1000
_PREAMBLE = "Managed by minx. Keep entries as single-line bullets under the two headers."
_SKELETON = f"# minx memory\n\n{_PREAMBLE}\n\n{CORE_HEADER}\n\n{LOG_HEADER}\n"
_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}: ")


def _log_text(entry: str) -> str:
    """A log bullet's content, without its leading 'YYYY-MM-DD HH:MM: ' stamp."""
    return _STAMP_RE.sub("", entry)


class MemoryBackendError(Exception):
    """Raised when a memory backend cannot be constructed or used."""


class FileMemory:
    """Zero-dependency archive: markdown bullets, keyword search."""

    kind = "file"

    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "memory.md"
        self._lock_path = directory / ".memory.md.lock"
        if not self.path.exists():
            self.path.write_text(_SKELETON, encoding="utf-8")

    @contextmanager
    def _locked(self):
        """Cross-process exclusion: two minx sessions share this file, and an
        unguarded read-modify-write would silently drop the loser's entry.
        The flock rides a sidecar because memory.md itself is truncated in
        place on rewrite, which a lock on the file would not survive."""
        with self._lock_path.open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _sections(self) -> tuple[list[str], list[str]]:
        core: list[str] = []
        log: list[str] = []
        bucket: list[str] | None = None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped == CORE_HEADER:
                bucket = core
            elif stripped == LOG_HEADER:
                bucket = log
            elif bucket is not None and stripped.startswith("- "):
                bucket.append(stripped[2:].strip())
        return core, log

    def _write(self, core: list[str], log: list[str]) -> None:
        parts = ["# minx memory", "", _PREAMBLE, "", CORE_HEADER, ""]
        parts.extend(f"- {entry}" for entry in core)
        parts.extend(["", LOG_HEADER, ""])
        parts.extend(f"- {entry}" for entry in log)
        self.path.write_text("\n".join(parts) + "\n", encoding="utf-8")

    def digest(self) -> str | None:
        with self._locked():
            core, _ = self._sections()
        return "\n".join(f"- {entry}" for entry in core) or None

    def save(self, text: str, core: bool) -> str:
        text = " ".join(text.split())  # single-line bullets only
        if not text:  # an empty bullet cannot survive the round-trip; refuse it
            return "nothing to save (content was empty)"
        with self._locked():
            core_entries, log = self._sections()
            stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            log.append(f"{stamp}: {text}")
            if core:
                core_entries.append(text)
            self._write(core_entries, log)
        where = "core digest and log" if core else "log"
        return f"saved to memory ({where})"

    def search(self, query: str, max_results: int | None) -> list[str]:
        with self._locked():
            core, log = self._sections()
        candidates = [f"[core] {e}" for e in core]
        for e in reversed(log):
            stamp, sep, rest = e.partition(": ")
            candidates.append(f"[{stamp}] {rest}" if sep else f"[log] {e}")
        tokens = [t for t in query.lower().split() if t]
        scored = []
        for position, entry in enumerate(candidates):
            score = sum(1 for t in tokens if t in entry.lower())
            if score:
                scored.append((-score, position, entry))
        scored.sort()
        results = [entry for _, _, entry in scored]
        return results[:max_results] if max_results and max_results > 0 else results

    def entries(self) -> list[str]:
        with self._locked():
            core, log = self._sections()
        return [f"[core] {e}" for e in core] + [f"[log]  {e}" for e in log]

    def forget(self, needle: str) -> str:
        needle = needle.strip()
        if not needle:  # an empty needle is a substring of everything
            return "refusing to forget on an empty query (it would match every memory)"
        lowered = needle.lower()
        with self._locked():
            core, log = self._sections()
            kept_core = [e for e in core if lowered not in e.lower()]
            # Match only the log entry's content, never its timestamp, so a date
            # fragment like "2026" cannot sweep every dated entry.
            kept_log = [e for e in log if lowered not in _log_text(e).lower()]
            removed = (len(core) - len(kept_core)) + (len(log) - len(kept_log))
            if removed:
                self._write(kept_core, kept_log)
        return f"removed {removed} entr{'y' if removed == 1 else 'ies'} matching {needle!r}"

    def auto_add(self, user_text: str, assistant_text: str) -> None:
        raise MemoryBackendError("auto memory requires the mem0 backend")

    def close(self) -> None:
        pass


class Mem0Memory:
    """mem0 archive (embedded Qdrant, hybrid retrieval); file-based digest."""

    kind = "mem0"

    def __init__(self, directory: Path, user_id: str | None) -> None:
        os.environ.setdefault("MEM0_TELEMETRY", "False")  # before the import; read at module load
        # fastembed (BM25 sparse encoder) caches its model under /tmp by
        # default, which tmpfs wipes every boot; point it somewhere durable.
        xdg_cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        os.environ.setdefault("FASTEMBED_CACHE_PATH", str(Path(xdg_cache) / "fastembed"))
        # huggingface_hub reads both at import: no tqdm bars over the TUI, and
        # no relayed Hub notices (the unauthenticated-requests warning).
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("HF_HUB_VERBOSITY", "error")
        try:
            from mem0 import Memory as Mem0
        except ImportError as exc:
            raise MemoryBackendError(
                "the mem0 backend needs the mem0ai package: pip install mem0ai"
            ) from exc
        self.file = FileMemory(directory)
        self.user_id = user_id or getpass.getuser()
        # Embedded Qdrant cannot use payload indexes; mem0 warns about that on
        # every collection open, which is noise for a deliberate local setup.
        warnings.filterwarnings(
            "ignore", message="Payload indexes have no effect in the local Qdrant"
        )
        # fastembed re-enables progress bars after every model fetch; with the
        # env var pinning them off, huggingface_hub warns each time it tries.
        warnings.filterwarnings("ignore", message="Cannot enable progress bars")
        self.mem = Mem0.from_config(
            {
                "vector_store": {
                    "provider": "qdrant",
                    "config": {
                        "path": str(directory / "qdrant"),
                        "collection_name": "minx",
                        "embedding_model_dims": 1536,
                        "on_disk": True,
                    },
                },
                # is_reasoning_model: gpt-5-mini rejects mem0's temperature=0.1
                # default and mem0's name heuristic misses it; this forces the
                # reasoning-model parameter set (no temperature, no max_tokens).
                "llm": {
                    "provider": "openai",
                    "config": {"model": "gpt-5-mini", "is_reasoning_model": True},
                },
                "embedder": {"provider": "openai", "config": {"model": "text-embedding-3-small"}},
                "history_db_path": str(directory / "mem0-history.db"),
            }
        )
        # Eager warmup: loads spaCy, fastembed, and the Qdrant collection now
        # rather than lazily inside the first turn (no-lazy-loading policy).
        self.mem.search("warmup", filters={"user_id": self.user_id}, top_k=1)

    def digest(self) -> str | None:
        return self.file.digest()

    def save(self, text: str, core: bool) -> str:
        if not text.strip():  # never store an empty archive entry
            return "nothing to save (content was empty)"
        # infer=False: the fact is already distilled; store it verbatim.
        self.mem.add(text, user_id=self.user_id, infer=False)
        if core:
            self.file.save(text, core=True)
            return "saved to mem0 archive and core digest"
        return "saved to mem0 archive"

    @staticmethod
    def _format(item: dict) -> str:
        stamp = (item.get("created_at") or "")[:16].replace("T", " ")
        return f"[{stamp or 'undated'}] {item.get('memory', '')}"

    def search(self, query: str, max_results: int | None) -> list[str]:
        kwargs: dict = {"filters": {"user_id": self.user_id}}
        if max_results is not None and max_results > 0:
            kwargs["top_k"] = max_results
        found = self.mem.search(query, **kwargs)
        return [self._format(m) for m in found.get("results", [])]

    def _all(self) -> list[dict]:
        found = self.mem.get_all(filters={"user_id": self.user_id}, top_k=GET_ALL_TOP_K)
        return found.get("results", [])

    def entries(self) -> list[str]:
        results = self._all()
        # the "id:" prefix makes each line's id copy-paste ready for forget
        lines = [f"id:{m.get('id', '')[:8]}  {self._format(m)}" for m in results]
        if len(results) >= GET_ALL_TOP_K:
            lines.append(
                f"(showing the first {GET_ALL_TOP_K}; use /memory search to narrow)"
            )
        return lines

    def forget(self, target: str) -> str:
        """Deletes by explicit form: "id:<prefix>" matches ids, anything else
        matches memory text; a short text needle can never act as an id."""
        target = target.strip()
        if not target:  # an empty needle is a substring of everything
            return "refusing to forget on an empty query (it would match every memory)"
        results = self._all()
        if target.startswith("id:"):
            prefix = target[3:]
            victims = [m for m in results if prefix and m.get("id", "").startswith(prefix)]
        else:
            lowered = target.lower()
            victims = [m for m in results if lowered in m.get("memory", "").lower()]
        for m in victims:
            self.mem.delete(m["id"])
        scope = (
            f" (checked only the first {GET_ALL_TOP_K} entries)"
            if len(results) >= GET_ALL_TOP_K
            else ""
        )
        return f"deleted {len(victims)} memor{'y' if len(victims) == 1 else 'ies'}{scope}"

    def auto_add(self, user_text: str, assistant_text: str) -> None:
        # infer=True: mem0's extraction pipeline decides what is worth keeping.
        self.mem.add(
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": assistant_text},
            ],
            user_id=self.user_id,
            infer=True,
        )

    def close(self) -> None:
        # mem0's close() only releases SQLite; the embedded Qdrant clients
        # (main store and entity store) otherwise die noisily in GC
        # destructors during interpreter shutdown, so close them here.
        self.mem.close()
        for attr in ("vector_store", "_entity_store"):
            client = getattr(getattr(self.mem, attr, None), "client", None)
            if client is not None and hasattr(client, "close"):
                try:
                    client.close()
                except Exception:
                    pass
