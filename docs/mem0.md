# mem0, analyzed (as of 2026-07-06)

## What it actually is now

The mem0 everyone knows from 2025 no longer exists. **v2.0.0 (2026-04-16) replaced the entire engine**: the celebrated two-phase pipeline (extract facts, then LLM decides ADD/UPDATE/DELETE against similar memories) is gone, replaced by a single-pass, **ADD-only** extraction with hybrid retrieval (semantic + BM25 + spaCy entity boost). External graph stores (Neo4j and friends, ~4,000 lines) were deleted; "graph memory" now means a built-in entity-linking collection inside the same vector store. Current: `mem0ai` 2.0.11 (2026-07-01), Apache-2.0, 60.2k stars, 2.94M monthly PyPI downloads, $24M raised (YC S24, Series A led by Basis Set, TechCrunch-confirmed), weekly releases.

Mechanics that matter: `add()` costs **exactly one LLM call** (default `gpt-5-mini`) plus embeddings; `search()` costs **zero LLM calls**; `infer=False` stores verbatim with no LLM at all; default storage is embedded Qdrant on a local path (no daemon) with SQLite history; scoping via `user_id`/`agent_id`/`run_id`; expiration dates supported. OpenMemory (the local MCP stack) is officially sunset; the hosted platform ($0 free tier to $249/month) now also exposes an MCP server at `mcp.mem0.ai/mcp`.

## The evidence on whether it's good

The paper ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413), ECAI 2025) is honest about one thing its marketing isn't: **full-context beats every memory system on accuracy**. Its own numbers: full history in the prompt scores 72.90 on LOCOMO vs mem0's 66.88; mem0's sell is doing nearly as well with 93% fewer tokens and 91% lower p95 latency. Independent replication makes the gap larger, not smaller (MIRIX, [arXiv 2507.07957](https://arxiv.org/html/2507.07957v1): full-context 87.5, Zep 79.1, mem0 62.5).

The competitive claims are contested on every row: [Zep's rebuttal](https://blog.getzep.com/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/) alleges misconfiguration (mem0 counter-alleges back, nobody neutral has settled it), [Letta showed](https://www.letta.com/blog/benchmarking-ai-agent-memory/) the MemGPT row was likely unrunnable as described and a plain filesystem agent scores 74.0, and a 2026 audit found LOCOMO's answer key is 6.4% wrong with a judge that accepts 63% of intentionally wrong answers. Treat every LOCOMO number, including mem0's new "92.5", as marketing. What survives scrutiny: the cost/latency trade is real, the library is production-grade and actively maintained, and the AWS Strands partnership is verified (the "exclusive" wording is not).

## Fit for minx: the library hypothesis, validated with one caveat

**The library is the correct mem0 form factor** for minx: in-process, local embedded Qdrant, no server, no SaaS, OpenAI-native defaults, Apache-2.0. The platform's exclusives (temporal reasoning, decay, criteria retrieval, webhooks) don't matter for a single-user CLI, and its `add` is queue-async anyway.

The caveat the evidence forces: for **one user on one machine**, the strong baseline is the one that beats mem0 in every independent eval, full context. The entire fact-set for months is a few kilobytes of markdown. A memory file injected wholesale (Claude-Code-style) is more accurate, zero-dependency, transparent (readable and editable), and perfectly cache-stable. mem0 earns its keep when memories outgrow what you'd willingly resend every turn, when extraction should be automatic rather than "remember this", or when facts need scoping across many users/agents. Also note the 2.0 rewrite's ADD-only design: contradictory facts accumulate and retrieval ranking has to sort them out; nothing consolidates "moved to Berlin" against "lives in Munich" anymore.

Integration design, if wired: a small `MemoryBackend` interface in minx with search-before-turn and add-after-turn hooks. Retrieved memories go **into the `input` array as a system-role item, never into `instructions`**, which is both mem0's canonical pattern and the only cache-safe placement (chain mode: rides at the end of new input; stateless: append-only history; the byte-stable prefix survives). Config: embedded Qdrant under `~/.minx/`, `gpt-5-mini` extraction, `text-embedding-3-small`, optional `[nlp]` extra for entity boosts. One warning for implementation: mem0's own blogs still show pre-2.0 signatures (`search(user_id=...)`, `add(data=...)`) that the current SDK rejects; only the docs pages are reliable.

**Recommendation:** pluggable memory in minx, file-backend default (accuracy, zero deps), `mem0ai` as the opt-in backend (`--memory mem0`) for automatic extraction and scale.

**Status:** superseded on 2026-07-06; mem0 is the shipped default with file fallback and default-on auto-extraction. Design: [mem0plan.md](mem0plan.md).
