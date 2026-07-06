# Memory integration design for minx

The answer in one line: **don't bolt RAG onto the loop; make memory a two-tier citizen of the architecture minx already has**, a byte-stable digest riding the instructions, plus a searchable archive behind the tool mechanism, with mem0 as a pluggable archive backend. Reasoning below.

## Why not the obvious pattern (per-turn injection)

mem0's canonical wiring (search before every turn, inject top-k as a system item) is wrong for minx on all three criteria:

- **Consistency**: it adds a second, parallel mechanism for getting context to the model, bypassing the tool architecture that everything else uses.
- **Intelligence**: the search query is the raw user message. "and in Paris?" retrieves garbage; the model, mid-conversation, formulates far better queries than the harness can.
- **Efficiency**: it taxes every turn (embed + search + injected tokens), and in chain mode every injected item becomes a **permanent part of the server-replayed thread**. Fifty turns at top-5 leaves 250 memory snippets fossilized in history, duplicates included. They can never be removed.

## The design: two tiers, mapped onto existing minx mechanisms

**Tier 1, the digest (recall for known-important facts).** A small curated block (core facts, preferences, standing context) appended to `instructions` at session start. This is the full-context baseline that beats mem0 in every independent eval, applied to the hot set that actually fits. It is byte-stable within a session, so the cached prefix survives untouched; the model always knows who the user is without ever searching. The digest lives in a plain file (`~/.minx/memory.md`), readable and editable by the user.

**Tier 2, the archive (recall for the long tail).** Two strict function tools, `search_memory(query)` and `save_memory(content, core)`, flowing through the exact machinery every other local tool uses: toolkit declares them, executors dispatch them, results return as `function_call_output` items. That placement is what makes it cache-correct for free: tool definitions are static prefix, results are append-only input. Recall costs one round-trip **only when the model decides it needs it** (~$0.001..0.002 on a warm cache), instead of a tax on every turn.

**Retention, two speeds.**
- Explicit: `save_memory` writes verbatim (`infer=False` on mem0; the model already distilled the fact, don't let extraction mangle it). `core=true` promotes into the digest; digest changes take effect next session or on `/memory reload`, so the prefix never churns mid-session.
- Automatic (default-on with mem0, `--no-auto-memory` disables): after each completed turn, a fire-and-forget background thread hands the turn to `mem0.add(infer=True)`. This is the one thing mem0 genuinely adds over a file: extraction you never think about, at one `gpt-5-mini` call per turn (roughly $0.0005). It never blocks the REPL and never touches the request path.

**Backend split, and the part that keeps it honest.** The digest is **always** the file, regardless of backend. Only the archive is pluggable behind a small `MemoryBackend` protocol:

| Backend | Search | Deps | When |
|---|---|---|---|
| `mem0` (default since 2026-07-06) | hybrid semantic + BM25 + entity | `mem0ai` (lazy import), embedded Qdrant under `~/.minx/` | the default; falls back to `file` when mem0ai is not installed |
| `file` (`--memory file`, fallback) | keyword scan over timestamped log entries | none | zero-dependency operation, small fact sets |

This handles mem0's ADD-only weakness structurally: the digest is the consolidated truth the user curates; the archive is append-only history where contradictions are tolerable because entries carry timestamps and the tool output includes them, so the model can prefer recent.

## Wiring (one new module, three touched)

- `memory/` (facade `__init__.py` + `backends.py`): the protocol, `FileMemory`, `Mem0Memory` (config: embedded Qdrant `~/.minx/qdrant`, `gpt-5-mini`, `text-embedding-3-small`, `user_id` from the OS user), module-level singleton set at startup.
- `tools/builtin_tools.py`: the two tool schemas + dispatch to the singleton, registered only when memory is on (tool array stays stable within a session).
- `engine.py`: one post-turn hook for auto-retention (daemon thread, warn on failure).
- `cli.py` / `commands.py`: `--memory {off,file,mem0}`, `--[no-]auto-memory`, `/memory list|search|add|core|forget|reload`, `/remember <text>` shorthand.

Adjacent but separate: thread persistence (`~/.minx/session.json` + `--resume`) belongs in conversation.py and is orthogonal; memory remembers facts, resume remembers the thread.

Rejected alternatives, for the record: OpenAI vector stores as the archive (the key lacks `vector_store.write`, and $2.50/1k searches buys nothing a local store doesn't), and mem0's hosted MCP (zero code, but SaaS, and the platform is ruled out).

That's the design: digest for what must always be known, tools for what must be findable, mem0 where automation earns its dependency.
