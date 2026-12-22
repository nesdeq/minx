"""The mem0 backend: one embedded-Qdrant store whose entries carry a core, saved, or auto tier in their metadata."""

from __future__ import annotations

import datetime as dt
import getpass
import importlib.util
import os
import stat
import warnings
from pathlib import Path

EMBEDDING_MODEL = "text-embedding-3-small"

# the vector width text-embedding-3-small emits; the collection must match it
EMBEDDING_MODEL_DIMS = 1536

# is_reasoning_model carries the effort: mem0's name heuristic matches only o1/o3/gpt-5 and forwards reasoning_effort there alone
LLM_CONFIG: dict = {
    "model": "gpt-6-luna",
    "is_reasoning_model": True,
    "reasoning_effort": "high",
}

# the spaCy pipeline mem0 lemmatizes and links entities with; mem0 downloads it mid-session when it is missing
SPACY_MODEL = "en_core_web_sm"

# steers mem0's extraction LLM; unsteered, it records assistant chatter and invents
_EXTRACTION_RULES = (
    "Extract only durable facts the user stated about themselves or their "
    "world: preferences, possessions, plans, people, constraints, decisions. "
    "Ignore everything the assistant said, meta-conversation about the "
    "assistant or this exchange, transient task chatter, and anything merely "
    "implied; never infer moods, locations, or events that were not stated "
    "outright. When nothing qualifies, extract nothing."
)

_PRIVATE_DIR = stat.S_IRWXU
_PRIVATE_FILE = stat.S_IRUSR | stat.S_IWUSR


class MemoryBackendError(Exception):
    """Raised when the memory backend cannot be constructed or used."""


class Mem0Memory:
    """mem0 archive (embedded Qdrant, hybrid retrieval) with tiered entries."""

    def __init__(self, directory: Path, user_id: str | None) -> None:
        os.environ.setdefault("MEM0_TELEMETRY", "False")  # before the import; read at module load
        # read at import: mem0 keeps its own config there, which belongs with the rest of the memory
        os.environ.setdefault("MEM0_DIR", str(directory / "mem0"))
        # fastembed defaults its model cache to /tmp, which tmpfs wipes each boot
        xdg_cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        os.environ.setdefault("FASTEMBED_CACHE_PATH", str(Path(xdg_cache) / "fastembed"))
        # read at import: no tqdm bars over the TUI, no relayed Hub notices
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        os.environ.setdefault("HF_HUB_VERBOSITY", "error")
        if importlib.util.find_spec(SPACY_MODEL) is None:
            raise MemoryBackendError(
                f"spaCy's {SPACY_MODEL} model is not installed, so memory would lose "
                "entity linking and lemmas; ./install.sh installs it"
            )
        try:
            from mem0 import Memory as Mem0
        except ImportError as exc:
            raise MemoryBackendError(
                f"mem0 could not be imported ({type(exc).__name__}: {exc}); ./install.sh rebuilds the venv"
            ) from exc
        self.user_id = user_id or getpass.getuser()
        # mem0's operations that call OpenAI, each counted as it is handed over, the warmup search below among them
        self.searches = self.saves = self.extractions = 0
        # embedded Qdrant has no payload indexes; mem0 says so on every open
        warnings.filterwarnings(
            "ignore", message="Payload indexes have no effect in the local Qdrant"
        )
        # fastembed re-enables progress bars per fetch; pinned off, the Hub warns
        warnings.filterwarnings("ignore", message="Cannot enable progress bars")
        history_db = directory / "mem0-history.db"
        own_mem0_dir = Path(os.environ["MEM0_DIR"]) == directory / "mem0"  # one the user pointed elsewhere is theirs to keep
        _private([directory / "qdrant", *([directory / "mem0"] if own_mem0_dir else [])], history_db)
        # mem0 routes its LLM to OpenRouter whenever this is set, whatever the config says; extraction is OpenAI's
        rerouting = os.environ.pop("OPENROUTER_API_KEY", None)
        try:
            self.mem = Mem0.from_config(
                {
                    "vector_store": {
                        "provider": "qdrant",
                        "config": {
                            "path": str(directory / "qdrant"),
                            "collection_name": "minx",
                            # the embedder's own output width, not a tunable
                            "embedding_model_dims": EMBEDDING_MODEL_DIMS,
                            "on_disk": True,
                        },
                    },
                    "llm": {"provider": "openai", "config": dict(LLM_CONFIG)},
                    "embedder": {"provider": "openai", "config": {"model": EMBEDDING_MODEL}},
                    "history_db_path": str(history_db),
                }
            )
        finally:
            if rerouting is not None:
                os.environ["OPENROUTER_API_KEY"] = rerouting
        try:
            # eager: spaCy, fastembed and the collection load here, not mid-turn
            self.searches += 1
            self.mem.search("warmup", filters={"user_id": self.user_id}, top_k=1)
            self._check_capabilities()
            self._zero_deleted_text()
        except BaseException:
            # the store opened for a start that fails is closed, and a close error must not mask the failure
            try:
                self.close()
            except Exception:
                pass
            raise

    def _check_capabilities(self) -> None:
        """Raises unless the warmup left lemmas, entity linking and BM25 live, which mem0 would otherwise drop with a log line."""
        from mem0.utils import spacy_models

        if spacy_models.get_nlp_full() is None or spacy_models.get_nlp_lemma() is None:
            raise MemoryBackendError(f"spaCy could not load {SPACY_MODEL}; memory would lose entity linking and lemmas")
        if self.mem.vector_store.keyword_search("warmup", top_k=1, filters={"user_id": self.user_id}) is None:
            raise MemoryBackendError(
                "BM25 keyword search is unavailable: fastembed's Qdrant/bm25 model did not load, "
                "or the collection predates mem0's hybrid search"
            )

    def _zero_deleted_text(self) -> None:
        """Has SQLite overwrite what a delete frees, in mem0's history and in both Qdrant collections, instead of leaving the text in the file."""
        # reading entity_store opens it, and mem0 clears a deleted memory's entities only once it is open
        stores = (self.mem.vector_store, self.mem.entity_store)
        connections = [store.client._client.collections[store.collection_name].storage.storage for store in stores]
        for connection in (self.mem.db.connection, *connections):
            connection.execute("PRAGMA secure_delete = ON")

    def _stored_count(self) -> int:
        """Points the collection actually holds."""
        info = self.mem.vector_store.col_info()
        return int(getattr(info, "points_count", 0) or 0)

    def _all(self) -> list[dict]:
        """Every entry: mem0 pages at top_k with no offset, so the page is the collection's own point count, never a cap."""
        total = self._stored_count()
        if not total:
            return []
        found = self.mem.get_all(filters={"user_id": self.user_id}, top_k=total)
        return found.get("results", [])

    @staticmethod
    def _tier(item: dict) -> str | None:
        return (item.get("metadata") or {}).get("tier")

    @staticmethod
    def _stamp(created_at: str | None) -> str:
        """ISO timestamp in local time to minute precision, parsed rather than sliced; mem0 stores UTC."""
        try:
            moment = dt.datetime.fromisoformat(created_at or "")
        except ValueError:
            return "undated"
        return moment.astimezone().strftime("%Y-%m-%d %H:%M")

    @classmethod
    def _format(cls, item: dict) -> str:
        stamp = cls._stamp(item.get("created_at"))
        tier = cls._tier(item)
        marker = f" · {tier}" if tier else ""
        # one line per entry: an extracted fact can carry newlines, which would split it and inflate a hit count
        text = " ".join(str(item.get("memory") or "").split())
        return f"[{stamp}{marker}] {text}"

    @staticmethod
    def _order_key(item: dict) -> tuple[str, str]:
        return (item.get("created_at") or "", item.get("id") or "")

    def digest(self) -> str | None:
        """Core-tier entries as digest bullets, oldest first (stable bytes)."""
        core = sorted(
            (m for m in self._all() if self._tier(m) == "core"), key=self._order_key
        )
        return "\n".join(f"- {m.get('memory', '')}" for m in core) or None

    def save(self, text: str, core: bool, replaces: str | None = None) -> str:
        """Adds first, then deletes what it supersedes, so with no transaction a failure between leaves the old fact, not a hole."""
        text = " ".join(text.split())
        if not text:  # an empty entry would be undeletable noise; refuse it
            return "nothing to save (content was empty)"
        needle = _fold(replaces or "")
        # read before the add, so the new entry cannot be among what it replaces
        outdated = [m["id"] for m in self._all() if needle in _fold(m.get("memory") or "")] if needle else []
        # infer=False: the fact is already distilled; store it verbatim.
        self.saves += 1
        self.mem.add(
            text,
            user_id=self.user_id,
            infer=False,
            metadata={"tier": "core" if core else "saved"},
        )
        replaced, problems = self._delete(outdated)
        where = "core digest" if core else "archive"
        if replaces is None:
            return f"saved to {where}"
        return (
            f"saved to {where}, replacing {replaced} outdated entr{'y' if replaced == 1 else 'ies'}"
            + _failure_note(problems)
        )

    def _delete(self, ids: list[str]) -> tuple[int, list[str]]:
        """Deletes each id on its own, then purges their history, after a Ctrl+C too; returns how many went and what went wrong."""
        deleted = 0
        problems: list[str] = []
        try:
            for memory_id in ids:
                try:
                    self.mem.delete(memory_id)
                except Exception as exc:
                    problems.append(f"could not delete {memory_id}: {type(exc).__name__}: {exc}")
                else:
                    deleted += 1
        finally:
            if ids:
                try:
                    self._purge_history(ids)
                except Exception as exc:
                    problems.append(f"their history was not purged: {type(exc).__name__}: {exc}")
        return deleted, problems

    def _purge_history(self, ids: list[str]) -> None:
        """Erases mem0's history of the ids the store no longer holds and of every memory it marks deleted, whose DELETE row keeps the text."""
        # the store is asked, since Ctrl+C can land after mem0 took a memory out and before it marked the history
        gone = [(memory_id,) for memory_id in ids if self.mem.vector_store.get(vector_id=memory_id) is None]
        db = self.mem.db
        with db._lock, db.connection:
            db.connection.executemany("DELETE FROM history WHERE memory_id = ?", gone)
            # the mark leads to what an earlier purge failed to erase
            db.connection.execute("DELETE FROM history WHERE memory_id IN (SELECT memory_id FROM history WHERE is_deleted = 1)")

    def search(self, query: str, max_results: int | None) -> list[str]:
        kwargs: dict = {"filters": {"user_id": self.user_id}}
        if max_results is not None and max_results > 0:
            kwargs["top_k"] = max_results
        self.searches += 1
        found = self.mem.search(query, **kwargs)
        return [self._format(m) for m in found.get("results", [])]

    def recent(self, max_results: int | None) -> list[str]:
        """Newest entries first, what an empty search returns; only the caller's own cap bounds it."""
        items = sorted(self._all(), key=self._order_key, reverse=True)
        if max_results is not None and max_results > 0:
            items = items[:max_results]
        return [self._format(m) for m in items]

    def entries(self) -> list[str]:
        """Every entry, newest first; the "id:" prefix makes each line's id copy-paste ready for forget."""
        items = sorted(self._all(), key=self._order_key, reverse=True)
        return [f"id:{m.get('id') or ''}  {self._format(m)}" for m in items]

    def forget(self, target: str) -> str:
        """Deletes by explicit form: "id:<prefix>" matches ids, anything else matches text, so text never acts as an id."""
        target = target.strip()
        if not target:  # an empty needle is a substring of everything
            return "refusing to forget on an empty query (it would match every memory)"
        results = self._all()
        marker = "id:"
        if target[: len(marker)].casefold() == marker:  # a pasted "ID:" is the same request
            prefix = target[len(marker):]
            victims = [m for m in results if prefix and (m.get("id") or "").startswith(prefix)]
        else:
            folded = _fold(target)
            victims = [m for m in results if folded in _fold(m.get("memory") or "")]
        deleted, problems = self._delete([m["id"] for m in victims])
        return f"deleted {deleted} memor{'y' if deleted == 1 else 'ies'}" + _failure_note(problems)

    def auto_add(self, user_text: str, assistant_text: str) -> None:
        # infer=True: mem0 extracts under _EXTRACTION_RULES, auto brands it unverified
        self.extractions += 1
        self.mem.add(
            [
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": assistant_text},
            ],
            user_id=self.user_id,
            infer=True,
            metadata={"tier": "auto"},
            prompt=_EXTRACTION_RULES,
        )

    def close(self) -> None:
        # mem0's close() releases SQLite alone; the embedded Qdrant client, which the entity store shares, would otherwise die noisily in GC
        self.mem.close()
        client = getattr(getattr(self.mem, "vector_store", None), "client", None)
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass


def _private(folders: list[Path], history_db: Path) -> None:
    """Holds the store's folders and the history database to the owner alone, creating them so; they keep what was said."""
    for folder in folders:
        folder.mkdir(mode=_PRIVATE_DIR, parents=True, exist_ok=True)
        folder.chmod(_PRIVATE_DIR)
    history_db.touch(mode=_PRIVATE_FILE, exist_ok=True)  # SQLite opens an empty file as an empty database
    history_db.chmod(_PRIVATE_FILE)


def _fold(text: str) -> str:
    """Text as matching reads it: whitespace collapsed, as every listing shows it, and case folded."""
    return " ".join(text.split()).casefold()  # casefold, not lower: "Straße" must match "strasse"


def _failure_note(problems: list[str]) -> str:
    """The tail a result gets when part of a delete failed, so a partial change never reads as a whole one."""
    return "".join(f"; {problem}" for problem in problems)
