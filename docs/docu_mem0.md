# mem0, the library

What `mem0ai` is and how much to trust it. The mechanics below were verified
2026-09-30 against the installed 2.1.0 source (and `qdrant-client` 1.19.1
under it); the market, funding and benchmark claims date from 2026-08-31
(PyPI, docs.mem0.ai, the arXiv paper, the press). How minx wires it:
[docu_codebase.md](docu_codebase.md) section 5.

## 1. What it is

`mem0ai` 2.1.0, Apache-2.0, Python >=3.10. As of 2026-08-31: ~4.1M monthly
PyPI downloads, $24M raised (YC S24, Series A led by Basis Set,
TechCrunch-confirmed), a weekly release cadence through the 2.0.x line that
carried fixes rather than engine changes. Extraction is **single-pass and
ADD-only**, with hybrid retrieval (semantic + BM25 + spaCy entity boost); the
engine decides nothing about ADD/UPDATE/DELETE against similar memories, which
is why supersession is the caller's job. "Graph memory" is a built-in
entity-linking collection inside the same vector store, not an external graph
database. The hosted platform ($0 free tier to $249/month) exposes an MCP
server at `mcp.mem0.ai/mcp`; OpenMemory, the local MCP stack, is sunset.

Anything written about mem0 before the 2.0 line describes a different engine
and does not apply.

Mechanics that matter:

- `add()` with `infer=True` costs **exactly one LLM call** (default model
  `gpt-5-mini`, asked for a JSON object) plus embeddings: one for the
  exchange, one batch for the extracted facts, one batch for their entities.
  `infer=False` stores each non-system message verbatim as its own memory,
  with **no LLM at all**. `search()` costs **zero LLM calls** unless a
  reranker is configured and asked for. Custom `metadata` passed to `add()`
  is deep-copied onto every stored fact in both infer modes, minus any
  `user_id`, `agent_id`, `run_id` or `actor_id` in it: the first three come
  from `add()`'s entity arguments alone, and `actor_id` from a message's
  `name` under `infer=False`.
- What extraction sees: the new messages, the ten stored memories most
  similar to them in the same scope, the last ten raw messages of that scope,
  and the custom instructions (`add(prompt=...)`, else the config's). A fact
  is skipped when its text's MD5 matches one of those ten memories or an
  earlier fact of the same batch; there is no dedup against the rest of the
  store.
- The history database (SQLite) holds two tables. `history` gets a row for
  every ADD, UPDATE and DELETE, and a DELETE's row keeps the deleted text;
  mem0 has no call that removes one memory's history rows (`reset()` wipes
  the whole store). `messages` gets the raw
  messages of every `infer=True` add whose extraction call answered, trimmed
  to the latest ten per scope (`user_id=...` and its siblings, joined).
- Default storage is embedded Qdrant on a local path (no daemon) with that
  SQLite history; scoping via `user_id`/`agent_id`/`run_id`; expiration dates
  supported. The embedded store is **single-writer**: a second client on the
  same folder fails on its `.lock` ("already accessed by another instance of
  Qdrant client"). It searches by brute force, builds no payload indexes, and
  warns past 20,000 points in a collection.
- Search defaults: `threshold` 0.1, `top_k` 20, `rerank` False. The threshold
  gates the semantic score before anything is added to it, and takes 0 to 1.
  Semantic candidates are over-fetched at `max(4 * top_k, 60)`; each scores
  `(semantic + BM25 + entity boost) / max_possible`, where BM25 is squashed
  to 0..1 and the entity boost is at most 0.5. **BM25 is a boost signal, not a
  recall expander: only semantic hits are candidates.** Entity ids must sit
  inside the `filters` dict (top-level kwargs raise ValueError); metadata
  key-value and operator filters (`eq/ne/gt/gte/lt/lte/in/nin/contains/
  icontains`, `AND/OR/NOT`) all translate to Qdrant conditions, with two
  catches: range operators cannot mix with the rest on one field, and
  `contains` and `icontains` both become Qdrant's `MatchText`, which embedded
  Qdrant evaluates as whole lowercased words, every query word present in any
  order, so neither is a substring match and both ignore case. Empty or
  whitespace-only queries raise ValueError.
- Missing optional pieces degrade with a log line, not an error: without
  fastembed's `Qdrant/bm25` model, or on a collection created before hybrid
  search, BM25 is skipped; without spaCy's `en_core_web_sm`, mem0 tries to
  download it at runtime, and a model that still will not load leaves memory
  without lemmas and entity links. Semantic search always works. (minx refuses
  to start in any of those states.)
- `close()` releases the SQLite connection alone; the Qdrant client stays
  open, and the entity store shares it in embedded mode.
- Import has side effects: `MEM0_DIR` (default `~/.mem0`) is read and created
  at import, and a `config.json` holding an anonymous `user_id` is written
  there; its PostHog telemetry is on unless `MEM0_TELEMETRY` is false.
- The OpenAI LLM goes to OpenRouter whenever `OPENROUTER_API_KEY` is set,
  whatever the config says. It sends `store` only when configured. Its
  reasoning-model branch, which drops `temperature` and `max_tokens` and is
  the only one to forward `reasoning_effort`, is chosen by
  `is_reasoning_model` when set, else by name: exactly `o1`, `o1-preview`,
  `o3`, `o3-mini`, `gpt-5`, `gpt-5o`, `gpt-5o-mini`, `gpt-5o-micro`, or an
  `o1`/`o3` prefix, so every `gpt-5.x` and `gpt-6` name misses it. Both
  OpenAI clients (LLM and embedder) keep the SDK's default two retries.
- The ADD-only model means **memories accumulate; nothing consolidates
  contradictions**. Ranking plus timestamps are the library's only answer;
  anything stronger is the caller's job.

## 2. The evidence on whether it's good

As of 2026-08-31. The paper ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413), ECAI 2025)
is honest about one thing its marketing isn't: **full-context beats every
memory system on accuracy**. Its own numbers: full history in the prompt
scores 72.90 on LOCOMO vs mem0's 66.88; mem0's sell is doing nearly as well
with 93% fewer tokens and 91% lower p95 latency. Independent replication
makes the gap larger, not smaller (MIRIX, [arXiv
2507.07957](https://arxiv.org/html/2507.07957v1): full-context 87.5, Zep
79.1, mem0 62.5).

The competitive claims are contested on every row: [Zep's
rebuttal](https://blog.getzep.com/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/)
alleges misconfiguration (mem0 counter-alleges back, nobody neutral has
settled it), [Letta showed](https://www.letta.com/blog/benchmarking-ai-agent-memory/)
the MemGPT row was likely unrunnable as described and a plain filesystem
agent scores 74.0, and a 2026 audit found LOCOMO's answer key is 6.4% wrong
with a judge that accepts 63% of intentionally wrong answers. Treat every
LOCOMO number, including mem0's new "92.5", as marketing. What survives
scrutiny: the cost/latency trade is real, the library is production-grade
and actively maintained, and the AWS Strands partnership is verified (the
"exclusive" wording is not).
