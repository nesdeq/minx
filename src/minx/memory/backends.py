"""The mem0 memory backend: one embedded-Qdrant store, three entry tiers.

Every entry carries a "tier" in its metadata: "core" (explicit save, always
loaded into the instructions as the digest), "saved" (explicit save, archive
only), or "auto" (post-turn extraction; machine-inferred and unverified).
mem0 2.0 is ADD-only, so supersession is minx's job: save() takes a replaces
needle that deletes the outdated entries in the same call.
"""

from __future__ import annotations

import getpass
import os
import warnings
from pathlib import Path

from minx import ui

# one explicitly-bounded get_all call (mem0 pages at top_k, no offset); hitting it is reported
GET_ALL_TOP_K = 1000

# empty-query listing cap when the model passes no max_results; mirrors mem0's search top_k default
RECENT_DEFAULT = 20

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

    def _all(self) -> list[dict]:
        found = self.mem.get_all(filters={"user_id": self.user_id}, top_k=GET_ALL_TOP_K)
        return found.get("results", [])

    @staticmethod
    def _tier(item: dict) -> str | None:
        return (item.get("metadata") or {}).get("tier")

    @classmethod
    def _format(cls, item: dict) -> str:
        stamp = (item.get("created_at") or "")[:16].replace("T", " ") or "undated"
        tier = cls._tier(item)
        marker = f" · {tier}" if tier else ""
        return f"[{stamp}{marker}] {item.get('memory', '')}"

    @staticmethod
    def _order_key(item: dict) -> tuple[str, str]:
        return (item.get("created_at") or "", item.get("id") or "")

    def digest(self) -> str | None:
        """Core-tier entries as digest bullets, oldest first (stable bytes)."""
        found = self._all()
        if len(found) >= GET_ALL_TOP_K:
            # the page is capped and unordered, so core entries can fall outside
            # it; sibling views disclose the same truncation, this one must too
            ui.warn(
                f"memory holds at least {GET_ALL_TOP_K} entries; the core digest is "
                "built from a capped page and may be missing facts (/memory forget "
                "to prune)"
            )
        core = sorted((m for m in found if self._tier(m) == "core"), key=self._order_key)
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
        """Newest entries first; what an empty search query returns."""
        items = sorted(self._all(), key=self._order_key, reverse=True)
        cap = max_results if max_results is not None and max_results > 0 else RECENT_DEFAULT
        return [self._format(m) for m in items[:cap]]

    def entries(self) -> list[str]:
        results = self._all()
        # the "id:" prefix makes each line's id copy-paste ready for forget
        lines = [f"id:{(m.get('id') or '')[:8]}  {self._format(m)}" for m in results]
        if len(results) >= GET_ALL_TOP_K:
            lines.append(f"(showing the first {GET_ALL_TOP_K}; use /memory search to narrow)")
        return lines

    def forget(self, target: str) -> str:
        """Deletes by explicit form: "id:<prefix>" matches ids, anything else
        matches memory text; a short text needle can never act as an id."""
        target = target.strip()
        if not target:  # an empty needle is a substring of everything
            return "refusing to forget on an empty query (it would match every memory)"
        results = self._all()
        if target[:3].casefold() == "id:":  # a copy-pasted "ID:" is the same request
            prefix = target[3:]
            victims = [m for m in results if prefix and (m.get("id") or "").startswith(prefix)]
        else:
            folded = target.casefold()
            victims = [m for m in results if folded in (m.get("memory") or "").casefold()]
        for m in victims:
            self.mem.delete(m["id"])
        scope = (
            f" (checked only the first {GET_ALL_TOP_K} entries)"
            if len(results) >= GET_ALL_TOP_K
            else ""
        )
        return f"deleted {len(victims)} memor{'y' if len(victims) == 1 else 'ies'}{scope}"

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
