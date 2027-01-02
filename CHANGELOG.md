# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed (breaking)
- `X-User-Id` / `X-System-Role` headers no longer identify a caller. Every request needs a Bearer token or API key.
- Strict grounding releases only `supported` sentences.
- A failing local LLM provider no longer fails over to an external provider; the request returns a provider error.
- `AIR_GAPPED=true` also requires a provider's address to resolve to loopback or private addresses.
- A new contradiction model (~330 MB) is downloaded with the others. Air-gapped hosts need it copied into `data/models`.
- `chunker-v4`: existing documents are re-ingested once at startup, which removes PDF internals indexed from scanned files.

### Security
- `AIR_GAPPED=true` now stops chat and provider tests from calling external providers.
- Evidence, history and questions can no longer close the prompt's delimiter tags.
- The Gemini API key is sent in a header instead of the URL, and is redacted from provider test errors.
- Requests with an unexpected `Host` header are rejected (DNS rebinding). If you reach the service by another name or LAN address, set `PUBLIC_URL` or `ALLOWED_HOSTS`.
- Posting and promoting feedback now require login.
- Updated npm dependencies with published advisories, including `react-router-dom` 7.18.8.

### Added
- Stop and Regenerate buttons in chat.

### Fixed
- The Compose file starts one API worker by default. Conversations and stop requests are not shared between processes.
- An answer with no citation tags is no longer given an invented `[E1]`; its sentences are `no_citation`.
- Stop cancels an answer still being generated. Regenerate asks the latest question again (409 for an older answer).
- Saved history returns `trace` and `generation_record`.
- Copy with citations leaves out a missing page instead of writing `p.None`, and drops raw `[E#]` tags.
- Running database migrations no longer disables the process's existing loggers.
- The generation record holds the evidence actually sent to the model, never the question in its place.
- A refused, stopped or overtaken regenerate leaves the earlier answer in place. Answers saved without their settings cannot be regenerated.
- An empty collection selection searches nothing instead of every readable collection.
- Reconnecting after a stopped turn no longer returns the previous turn's answer.
- Later prompts skip stop markers and superseded answers.
- A citation tag written after the full stop stays with its sentence. Strict mode used to drop the claim and keep the bare tag.
- Signing in as a non-admin opens chat, not the admin-only onboarding page.
- The chat API applies `grounding_mode` and reports real `supported` / `removed` counts.
- Claims with wrong numbers or units, or that contradict their evidence, are no longer labelled supported.
- Removing evidence tags no longer leaves a space before punctuation, which made the contradiction model reject accurate sentences.
- The contradiction model scores only the passage and its closest sentence, which is much faster on CPU.
- Gemini receives the system prompt as `systemInstruction`.
- A local provider can be added without an API key.
- A PDF without a text layer fails ingestion with an OCR message instead of indexing its internal structure.
- The audit log, search, export, resource and traffic routes accept login tokens.

### Added
- Real embeddings and reranking on CPU via fastembed (ONNX Runtime, no PyTorch): `BAAI/bge-small-en-v1.5` and the `Xenova/ms-marco-MiniLM-L-6-v2` cross-encoder, ~150 MB of model files downloaded by `npm run setup` / `npm run models:download` into `data/models`.
- Hybrid Starter retrieval: BM25 and dense arms over the same ACL-scoped chunks, fused with weighted RRF. Chat reranks the top 50 fused candidates and sends the best 20 to the model.
- Vectors persist next to chunks in `search_index.db`, tagged with the embedding model. Chunks without a vector for the current model (older installs, a changed model, or ingest while models were unavailable) are embedded automatically once the models load.
- `npm run eval:retrieval` and `eval/datasets/starter-retrieval-v1`: compares keyword-only, hybrid and reranked retrieval (see `eval/results/starter-retrieval-v1.md`).
- `GET /ready` reports `retrieval: hybrid | keyword_only`; the admin effective-config shows model status.

### Changed
- Answerability gate: with the fastembed models serving, a question is refused before generation only when neither embedding similarity (>= 0.55) nor the reranker (score >= -5) connects it to an in-scope chunk. The previous word-overlap gate refused 21% of answerable questions on the hand-written set (mostly paraphrases) and let through 75% of off-topic requests on SQuAD; the new gate accepts every answerable question on both sets and rejects 92% / 67% of off-topic ones. Calibration: `eval/results/answerability-gate-v1.md`. Without calibrated models the word-overlap rule still applies.
- Child chunks are now up to 100 words (was 50), chosen from a chunk-size sweep on SQuAD (`eval/results/starter-retrieval-v1.md`): retrieval accuracy is unchanged, the 20 chunks sent to the model carry twice the context and still fit the 2,000-word budget, and there are 2.3x fewer chunks to embed. `chunker-v3`.
- Documents chunked by an older chunker version are re-ingested automatically at Starter startup from their stored files, keeping tags and corrected metadata (a plain re-ingest used to reset them).
- If the models cannot load (no network on first start, air-gapped without the files), ingestion and chat keep working with keyword-only retrieval and lexical rerank, and the load is retried in the background. `AIR_GAPPED=true` loads models from the local cache only.
- The Starter search index no longer re-reads the whole SQLite table on every query; it reloads only when another writer changed it, and caches BM25 token counts.
- DOCX, PPTX, XLSX and ODT are parsed with the standard library into headings, paragraphs, captions and tables instead of one flattened paragraph per file. DOCX headings are detected by style name (localised style ids work) and pages come from Word's rendered page breaks when present. PPTX follows presentation order and includes speaker notes. XLSX sheets become tables. Malformed XML falls back to flat text; DTDs and oversized parts are refused.
- HTML is parsed with `html.parser`: headings, paragraphs and tables, with scripts and styles skipped.
- Markdown table rows form one table (the `|---|` separator is no longer indexed as text).
- Starter ingest feeds tables to the table-aware chunker: row groups repeat the column header and carry the table caption in their contextual header; citations show the table reference.
- Chunks carry the page span reported by the parser; citations render `pp.N-M` for chunks that cross pages. Fuzzy page alignment is kept only as a fallback.
- Table row groups are also bounded by a token budget (whole rows only). The contextual header omits the revision when it is unknown (`chunker-v2`; reindex to apply).
- Chat generation retries rate-limited or transient provider errors once with backoff, and skips a provider whose circuit breaker is open.

### Documentation
- New `docs/architecture/retrieval-pipeline.md`: ingestion, hybrid retrieval, reranking, the answerability gate, models, how the numbers were chosen, and open work. README, sizing guide, upgrade runbook and air-gapped runbook updated to match; the earlier contextual-retrieval review is marked historical.

### Security
- Office parsing: cell references beyond Excel's last column are ignored and only populated columns are kept (a single `r="ZZZZZZZZZZ1"` cell could allocate billions of entries); ODT `text:s` space counts are clamped; each package has a total decompressed budget (256 MiB, actual bytes read) and a part-count limit on top of the per-part limit; DTD/entity declarations are refused by expat itself, so UTF-16 and other encodings no longer bypass the check.
- A queued re-chunk job publishes under the document's collection at the time it runs, re-checked after publishing, and skips documents deleted meanwhile; it could previously restore chunks to a collection the document had been moved out of.

### Fixed
- Search index writes read and bump the shared generation counter in one `BEGIN IMMEDIATE` transaction; a write racing another process no longer hides that process's chunks. Collection moves always update the table, including chunks not yet loaded in memory.
- Search and chat no longer hold the index lock while a model loads: during a first-run download they serve keyword-only results instead of stalling every request.
- The semantic answerability gate is skipped (word-overlap rule instead) while any in-scope chunk still lacks a vector, so a backfill or re-chunk in progress cannot cause wrong refusals.
- The standalone models service honours `AIR_GAPPED` and `SB_DATA_DIR` like the Starter app.
- Evidence snapshots store the text each citation actually referred to; every citation previously got the top search hit.

## [0.1.0] - 2026-09-19

Initial public release.

### Added
- Monorepo (npm workspaces + uv workspace) with a hexagonal layout: `packages/core`, `packages/adapters`, `packages/ingest`, `packages/contracts`, `apps/api`, `apps/worker`, `apps/models`, `apps/web`.
- Starter tier: single-process FastAPI app with SQLite metadata, filesystem object store, in-process persistent job queue, and the React SPA (`npm run setup`, `npm run start:starter`).
- Team (Docker Compose) and Production (Helm) deployment definitions; PostgreSQL, Redis/Dramatiq and Qdrant adapters.
- Authentication (JWT, argon2), registration modes, API tokens, workspaces, groups, collection ACLs, OIDC routes, audit log.
- Retrieval core: identifier-aware BM25 arms, weighted RRF fusion, ACL filter that fails closed, post-fusion authorization guard, reranking hook, answerability gate, diversity selection.
- Grounded generation: evidence-ID contract, sentence verification, numeric guard, balanced/strict grounding modes, typed refusals, server-rendered citations, evidence snapshots.
- Ingestion: format validation, parsers (TXT, MD, PDF, DOCX, HTML, RTF, PPTX, XLSX, ODT), sentence-boundary chunking, document versioning and activation, quarantine, bulk/folder ingestion, purge.
- Admin UI: users, providers (OpenAI-compatible, Anthropic, Gemini), ingestion monitor, glossary, analytics.
- Evaluation runner with golden sets, calibrations and recorded experiment decisions (`eval/`).
- Ops scripts: backup/restore, upgrade, reindex, tier migration, key rotation, doctor, egress self-test.
- CI: lint, typecheck, tests, core coverage gate (≥ 80%), `npm audit`, `pip-audit`.

### Known limitations
- Starter tier uses deterministic lightweight stand-ins for embeddings, reranking and claim verification, and lightweight parsers (no OCR/layout analysis).
- Qdrant adapters are implemented but not wired into the Starter API.
- Team-tier Docker images must be built locally (`npm run docker:build`).

[Unreleased]: https://github.com/OWNER/REPO/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/OWNER/REPO/releases/tag/v0.1.0
