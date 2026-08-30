# mem0, the library

What `mem0ai` is and how much to trust it. Version and release facts verified
2026-08-30 against PyPI and the 2.0.19 release notes; the analysis below dates
from a 2026-07-06 read of docs.mem0.ai, the arXiv paper, and the installed
source. How minx wires it: [docu_codebase.md](docu_codebase.md) section 5.

## 1. What it is

The mem0 everyone knows from 2025 no longer exists. **v2.0.0 (2026-04-16)
replaced the entire engine**: the celebrated two-phase pipeline (extract
facts, then LLM decides ADD/UPDATE/DELETE against similar memories) is gone,
replaced by a single-pass, **ADD-only** extraction with hybrid retrieval
(semantic + BM25 + spaCy entity boost). External graph stores (Neo4j and
friends, ~4,000 lines) were deleted; "graph memory" now means a built-in
entity-linking collection inside the same vector store. Current: `mem0ai`
2.0.19 (2026-08-24), Apache-2.0, Python >=3.10, ~4.1M monthly PyPI downloads,
$24M raised (YC S24, Series A led by Basis Set, TechCrunch-confirmed),
weekly releases through the 2.0.x line, all of them fixes rather than engine
changes. OpenMemory (the local MCP stack) is officially sunset; the
hosted platform ($0 free tier to $249/month) exposes an MCP server at
`mcp.mem0.ai/mcp`.

Mechanics that matter:

- `add()` costs **exactly one LLM call** (default `gpt-5-mini`) plus
  embeddings; `infer=False` stores verbatim with **no LLM at all**;
  `search()` costs **zero LLM calls**. Custom `metadata` passed to `add()`
  is deep-copied onto every stored fact in both infer modes (verified in
  source).
- Default storage is embedded Qdrant on a local path (no daemon) with SQLite
  history; scoping via `user_id`/`agent_id`/`run_id`; expiration dates
  supported. The embedded store is **single-writer**.
- Search defaults (per the official migration guide): score `threshold` 0.1
  (0.0 restores unfiltered), `top_k` 20, `rerank` False. Hybrid scoring runs
  semantic, BM25, and entity signals in parallel, but **BM25 is a boost
  signal, not a recall expander: only semantic hits are candidates**. Entity
  ids must sit inside the `filters` dict (top-level kwargs raise
  ValueError); metadata key-value and operator filters (`eq/ne/gt/gte/lt/
  lte/in/nin/contains/icontains`, `AND/OR/NOT`) have full Qdrant coverage.
  Empty or whitespace-only queries raise ValueError. Missing optional deps
  degrade gracefully: semantic search always works, hybrid layers on top.
- The ADD-only model means **memories accumulate; nothing consolidates
  contradictions**. Ranking plus timestamps are the library's only answer;
  anything stronger is the caller's job.

## 2. The evidence on whether it's good

The paper ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413), ECAI 2025)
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
