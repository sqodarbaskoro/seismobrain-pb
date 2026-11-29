# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed
- DOCX, PPTX, XLSX and ODT are parsed with the standard library into headings, paragraphs, captions and tables instead of one flattened paragraph per file. DOCX headings are detected by style name (localised style ids work) and pages come from Word's rendered page breaks when present. PPTX follows presentation order and includes speaker notes. XLSX sheets become tables. Malformed XML falls back to flat text; DTDs and oversized parts are refused.
- HTML is parsed with `html.parser`: headings, paragraphs and tables, with scripts and styles skipped.
- Markdown table rows form one table (the `|---|` separator is no longer indexed as text).
- Starter ingest feeds tables to the table-aware chunker: row groups repeat the column header and carry the table caption in their contextual header; citations show the table reference.
- Chunks carry the page span reported by the parser; citations render `pp.N-M` for chunks that cross pages. Fuzzy page alignment is kept only as a fallback.
- Table row groups are also bounded by a token budget (whole rows only). The contextual header omits the revision when it is unknown (`chunker-v2`; reindex to apply).
- Chat generation retries rate-limited or transient provider errors once with backoff, and skips a provider whose circuit breaker is open.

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
