"""The mem0 memory backend: one embedded-Qdrant store, three entry tiers.

Every entry carries a "tier" in its metadata: "core" (explicit save, always
loaded into the instructions as the digest), "saved" (explicit save, archive
only), or "auto" (post-turn extraction; machine-inferred and unverified).
mem0 2.0 is ADD-only, so supersession is minx's job: save() takes a replaces
needle that deletes the outdated entries in the same call.
"""

from __future__ import annotations

import datetime as dt
import getpass
import os
import warnings
from pathlib import Path

EMBEDDING_MODEL = "text-embedding-3-small"

# the vector width text-embedding-3-small emits; the collection must match it
EMBEDDING_MODEL_DIMS = 1536

# is_reasoning_model is load-bearing twice over: mem0's name heuristic matches
# only o1/o3/gpt-5 and misses this model, and it forwards reasoning_effort on
# that branch alone, so dropping the flag would send temperature and silently
# lose the effort.
LLM_CONFIG: dict = {
    "model": "gpt-5.6-luna",
    "is_reasoning_model": True,
    "reasoning_effort": "high",
}

# steers mem0's extraction LLM; unsteered, it records assistant chatter and invents
_EXTRACTION_RULES = (
    "Extract only durable facts the user stated about themselves or their "
    "world: preferences, possessions, plans, people, constraints, decisions. "
    "Ignore everything the assistant said, meta-conversation about the "
    "assistant or this exchange, transient task chatter, and anything merely "
    "implied; never infer moods, locations, or events that were not stated "
    "outright. When nothing qualifies, extract nothing."
)


class MemoryBackendError(Exception):
    """Raised when the memory backend cannot be constructed or used."""


class Mem0Memory:
    """mem0 archive (embedded Qdrant, hybrid retrieval) with tiered entries."""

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
                        # the embedder's own output width, not a tunable
                        "embedding_model_dims": EMBEDDING_MODEL_DIMS,
                        "on_disk": True,
                    },
                },
                "llm": {"provider": "openai", "config": dict(LLM_CONFIG)},
                "embedder": {"provider": "openai", "config": {"model": EMBEDDING_MODEL}},
                "history_db_path": str(directory / "mem0-history.db"),
            }
        )
        # Eager warmup: loads spaCy, fastembed, and the Qdrant collection now
        # rather than lazily inside the first turn (no-lazy-loading policy).
        self.mem.search("warmup", filters={"user_id": self.user_id}, top_k=1)

    def _stored_count(self) -> int:
        """Points the collection actually holds."""
        info = self.mem.vector_store.col_info()
        return int(getattr(info, "points_count", 0) or 0)

    def _all(self) -> list[dict]:
        """Every entry, complete. mem0's get_all pages at top_k with no offset,
        so the page size is the collection's own point count: an exact upper
        bound on what a single call can return, rather than a cap that silently
        hides whatever sits past it."""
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
        """ISO timestamp to minute precision, parsed rather than sliced."""
        try:
            moment = dt.datetime.fromisoformat((created_at or "").replace("Z", "+00:00"))
        except ValueError:
            return "undated"
        return moment.strftime("%Y-%m-%d %H:%M")

    @classmethod
    def _format(cls, item: dict) -> str:
        stamp = cls._stamp(item.get("created_at"))
        tier = cls._tier(item)
        marker = f" · {tier}" if tier else ""
        return f"[{stamp}{marker}] {item.get('memory', '')}"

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
        """Adds first, then deletes what it supersedes.

        The order is the atomicity guarantee: mem0 has no transaction, so a
        failure between the two steps must leave the old fact standing rather
        than a hole. Deleting first and failing on the add would destroy the
        user's fact and store nothing in its place.
        """
        text = " ".join(text.split())
        if not text:  # an empty entry would be undeletable noise; refuse it
            return "nothing to save (content was empty)"
        needle = (replaces or "").strip()
        superseded = {m["id"] for m in self._all()} if needle else set()
        # infer=False: the fact is already distilled; store it verbatim.
        self.mem.add(
            text,
            user_id=self.user_id,
            infer=False,
            metadata={"tier": "core" if core else "saved"},
        )
        replaced = 0
        if superseded:
            # scoped to ids that predate the add, so the new entry cannot delete itself
            replaced = self._delete_text_matches(needle, superseded)
        where = "core digest" if core else "archive"
        if replaces is None:
            return f"saved to {where}"
        return f"saved to {where}, replacing {replaced} outdated entr{'y' if replaced == 1 else 'ies'}"

    def _delete_text_matches(self, needle: str, only: set[str]) -> int:
        folded = needle.casefold()  # casefold, not lower: "Straße" must match "strasse"
        victims = [
            m
            for m in self._all()
            if m.get("id") in only and folded in (m.get("memory") or "").casefold()
        ]
        for m in victims:
            self.mem.delete(m["id"])
        return len(victims)

    def search(self, query: str, max_results: int | None) -> list[str]:
        kwargs: dict = {"filters": {"user_id": self.user_id}}
        if max_results is not None and max_results > 0:
            kwargs["top_k"] = max_results
        found = self.mem.search(query, **kwargs)
        return [self._format(m) for m in found.get("results", [])]

    def recent(self, max_results: int | None) -> list[str]:
        """Newest entries first; what an empty search query returns. Only the
        caller's own cap bounds it, so nothing is hidden by a default."""
        items = sorted(self._all(), key=self._order_key, reverse=True)
        if max_results is not None and max_results > 0:
            items = items[:max_results]
        return [self._format(m) for m in items]

    def entries(self) -> list[str]:
        # the "id:" prefix makes each line's id copy-paste ready for forget
        return [f"id:{m.get('id') or ''}  {self._format(m)}" for m in self._all()]

    def forget(self, target: str) -> str:
        """Deletes by explicit form: "id:<prefix>" matches ids, anything else
        matches memory text; a short text needle can never act as an id."""
        target = target.strip()
        if not target:  # an empty needle is a substring of everything
            return "refusing to forget on an empty query (it would match every memory)"
        results = self._all()
        marker = "id:"
        if target[: len(marker)].casefold() == marker:  # a pasted "ID:" is the same request
            prefix = target[len(marker):]
            victims = [m for m in results if prefix and (m.get("id") or "").startswith(prefix)]
        else:
            folded = target.casefold()
            victims = [m for m in results if folded in (m.get("memory") or "").casefold()]
        for m in victims:
            self.mem.delete(m["id"])
        return f"deleted {len(victims)} memor{'y' if len(victims) == 1 else 'ies'}"

    def auto_add(self, user_text: str, assistant_text: str) -> None:
        # infer=True: mem0's extraction pipeline decides what is worth keeping,
        # bounded by _EXTRACTION_RULES; the auto tier brands the result unverified.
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
