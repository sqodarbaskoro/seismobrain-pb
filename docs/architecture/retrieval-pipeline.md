# Retrieval and Ingestion Pipeline

**Scope:** how the Starter tier turns uploads into searchable chunks and answers
questions from them, the decisions behind each stage (with the measurements they rest
on), and the work still open. Team and Production share the domain code in
`packages/core` and `packages/ingest`; differences are noted where they matter.

**Last updated:** 2026-11-29

---

## 1. Ingestion

```mermaid
flowchart LR
  A[Upload] --> B[Validate type, magic bytes, size]
  B --> C[Parse into typed nodes]
  C --> D[Build sections: text runs and tables]
  D --> E[Chunk: 100-word children, table row groups]
  E --> F[Embed chunks]
  F --> G[Index: BM25 + vectors, collection scope]
```

### 1.1 Parsing

Parsers (`packages/ingest`) produce a `DocumentTree` of typed nodes — `section`,
`paragraph`, `caption`, `table`, `list_item`, `procedure_step`, `note`, `warning` — each
with its heading path and, where the format records it, the source page in
`attrs["page"]`.

| Format | Parser | Structure kept |
|---|---|---|
| PDF | `pypdf` (`parsers_p0.py`) | Numbered headings, page of every paragraph |
| DOCX | `office_parsers.DocxParser` | Headings by style name (works with localised templates), tables with header rows, captions, pages from Word's rendered page breaks when present |
| PPTX | `office_parsers.PptxParser` | Slides in presentation order, titles, body text, tables, speaker notes; slide number as page |
| XLSX | `office_parsers.XlsxParser` | One table per sheet, shared and inline strings; only columns holding data |
| ODT | `office_parsers.OdtParser` | Outline headings, lists, tables with header rows |
| HTML | `parsers_p1._HtmlParser` | `h1`–`h6` headings, paragraphs, tables; scripts and styles skipped |
| Markdown / TXT | `parsers_p0._TextMarkdownParser` | Headings, lists, steps, notes, tables, figures |
| RTF | `parsers_p1._RtfParser` | Plain text |

The Office and HTML parsers use only the Python standard library. Safety limits for
uploaded packages: 128 MiB per part, 256 MiB decompressed per package (bytes actually
read, not declared sizes), 5,000 parts, any DTD refused by the XML parser itself.
Malformed XML falls back to flat text so the content stays searchable.

There is no OCR or layout analysis: scanned PDFs yield no text.

### 1.2 Sections and tables

`sections.build_sections` groups consecutive text nodes under one heading path into a
text section and turns every table into a section of its own. A table keeps its
column header (multi-row headers are merged per column), its page, and a caption: the
document's own caption, or a short lead-in sentence right before it. Its reference
("Table 3") comes from the caption when it has one, otherwise from its position.

### 1.3 Chunking

`seismobrain_core.chunking.chunk_document` (version `chunker-v3`):

- **Text:** sentences packed into chunks of up to **100 words**, within one section,
  never truncated (overlong sentences split at commas). Each chunk records the page
  span of the sentences it holds; a chunk crossing a page break is cited `pp.N-M`.
- **Tables:** row groups of whole rows, each repeating the column header, bounded by
  15 rows and 300 words; plus one summary chunk. The caption goes into the contextual
  header of every chunk cut from the table.
- **Contextual header**, prepended for indexing: `Document: … | Section: … [| caption]`
  (revision only when known).

Every chunk records its chunker version. At Starter startup, documents chunked by an
older version are re-ingested from their stored files; the job uses the document's
collection at the time it runs and keeps tags and corrected metadata.

### 1.4 Indexing

`apps/api/src/seismobrain_api/search_index.py` keeps chunks and their vectors in
memory, persisted to `search_index.db`. Vectors are tagged with the embedding model;
chunks without a vector for the current model (older installs, a changed model, ingest
while the models were unavailable) are embedded automatically once the models load.
Writers bump a shared generation counter inside the write transaction, and readers
reload only when it changed.

---

## 2. Answering a question

```mermaid
flowchart TD
  A[Question] --> B[Route]
  B --> C[Resolve readable collections]
  C --> D[BM25 arm]
  C --> E[Dense arm]
  D --> F[Weighted RRF]
  E --> F
  F --> G[Rerank top 50, keep 20]
  G --> H{Answerability gate}
  H -->|refuse| I[Typed refusal]
  H -->|pass| J[Context: 2,000-word budget, E1..En]
  J --> K[Generate with evidence IDs]
  K --> L[Verify sentences and numbers]
  L --> M[Server-rendered citations and evidence snapshots]
```

1. **Scope.** The chat route resolves the collections the user may read; both arms
   score only chunks in those collections, so neither can surface out-of-scope text.
   An empty scope returns nothing.
2. **Retrieval.** BM25 with IDF over the scoped chunks (exact terms, identifiers,
   part numbers) and dense cosine similarity, fused with weighted reciprocal rank
   fusion.
3. **Rerank.** A cross-encoder scores the top 50 fused candidates; the best 20 go on.
   Reranking a deeper pool than the model sees lets it promote a chunk from below
   position 20.
4. **Answerability gate** (`seismobrain_core.answerability`). The question passes when
   its closest in-scope chunk has embedding similarity ≥ 0.55 **or** the reranker's best
   score is ≥ −5. It exists to refuse clearly off-topic requests before an LLM call.
   On-topic questions the documents do not answer are not distinguishable by any
   retrieval score; the model's `INSUFFICIENT_EVIDENCE` reply and sentence verification
   handle those. The gate falls back to word overlap when the models are not serving
   or some in-scope chunk has no vector yet.
5. **Context, generation, verification, citations.** Unchanged grounding contract: the
   model cites evidence IDs, every sentence is verified, citations are rendered from
   server metadata (section, page or page range, table reference), and each citation's
   evidence snapshot stores the exact text the model was given.

---

## 3. Models

`apps/models/src/seismobrain_models/backends.py`, run in-process by the Starter app
through ONNX Runtime on CPU (no PyTorch):

| Role | Model | Notes |
|---|---|---|
| Embeddings | `BAAI/bge-small-en-v1.5` | 384 dimensions |
| Reranker | `Xenova/ms-marco-MiniLM-L-6-v2` | ~10 ms per candidate on a laptop-class CPU |

Footprint: 152 MB on disk, about 420 MB of RAM once loaded.

- `npm run setup` downloads them into `<SB_DATA_DIR>/models`; `npm run models:download`
  does it on its own. With `AIR_GAPPED=true` (or `SB_MODELS_OFFLINE=true`) they are
  loaded from that directory only; copy it from a connected machine.
- They load in the background at startup. Requests never wait for a load: until the
  models serve, retrieval is keyword-only with a lexical reranker, and `GET /ready`
  reports `"retrieval": "keyword_only"` (then `"hybrid"`). A failed load is retried in
  the background.
- `SB_MODELS_BACKEND=deterministic` disables them (tests, smoke runs).
- Claim verification remains lexical.

Settings: `.env.example`, section "Models".

---

## 4. How the numbers were chosen

`npm run eval:retrieval` runs the real ingest and search path over a labelled set.
Two sets were used:

- `eval/datasets/starter-retrieval-v1`: 7 field-equipment documents, 43 answerable
  questions (paraphrase, keyword, identifier), 20 on-topic unanswerable questions.
- A SQuAD subset built with `eval/tools/squad_to_bench.py` (not committed, CC BY-SA):
  12 Wikipedia articles (65,746 words), 150 answerable and 150 unanswerable questions.

| Decision | Result | Details |
|---|---|---|
| Hybrid retrieval + rerank | Paraphrased questions found in the top 5: 0.68 → 0.95; keyword and identifier lookups unchanged at 1.00 | `eval/results/starter-retrieval-v1.md` |
| 100-word chunks | Retrieval flat from 50 to 300 words; at 100 the 20 chunks carry twice the context and still fit the 2,000-word budget | same file, chunk-size sweep |
| Gate thresholds | Answerable questions accepted: 1.00 on both sets (word overlap: 0.79 on the hand-written set); off-topic refused: 0.92 / 0.67 | `eval/results/answerability-gate-v1.md` |

The hand-written set was written by the same author as its questions and is smaller
than the context budget; use it to compare configurations, not as a quality claim.

---

## 5. Open work

| Item | Why | Notes |
|---|---|---|
| Measure answer quality | Retrieval is measured; whether answers improved is not | Needs an LLM-judged evaluation over real questions |
| Benchmark on real documents and questions | Current sets are synthetic or Wikipedia | Collect from pilot users with consent |
| OCR and layout analysis | Scanned PDFs yield no text | Optional parser service so the Starter stays light; per-page routing with `ocr_quality.should_route_to_ocr` |
| Figure and table descriptions | Diagrams and charts are not searchable | Describe with the configured vision-capable provider, label as AI interpretation, verify accordingly; needs image parts in `LLMMessage` |
| Dense retrieval on Team / Production | Qdrant adapters are not on the chat path | `VectorStore.search` must take the collection filter first; it has no filter parameter today |
| Identifier links between chunks | Multi-hop questions (error code → part → torque table) | Link chunks that share identifiers already extracted by `identifiers.py`, expand after scoping |
| Parse cache | Re-chunking re-parses every file | Worth it once an expensive parser (OCR) exists |
| Model-based claim verification | Verification is lexical | Small NLI model on the same runtime |
