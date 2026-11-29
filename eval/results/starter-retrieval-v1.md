# Starter retrieval: keyword vs hybrid vs reranked

**Dataset:** `eval/datasets/starter-retrieval-v1` — 6 field-equipment documents (1,312 words,
37 chunks), 36 labelled questions: 15 paraphrase, 13 keyword, 8 identifier.
**Command:** `npm run eval:retrieval`
**Models:** `BAAI/bge-small-en-v1.5` (embeddings), `Xenova/ms-marco-MiniLM-L-6-v2` (reranker),
fastembed 0.9.1 on CPU. **Date:** 2026-11-29

A question counts as retrieved at k when a top-k chunk is from the labelled document and
contains the labelled answer string.

| Config | R@5 all | R@5 paraphrase | R@5 keyword | R@5 identifier | R@1 all | R@20 all | MRR@20 | Median ms |
|---|---|---|---|---|---|---|---|---|
| bm25 (previous default) | 0.86 | 0.67 | 1.00 | 1.00 | 0.69 | 0.86 | 0.76 | 0.1 |
| bm25 + rerank | 0.86 | 0.67 | 1.00 | 1.00 | 0.86 | 0.86 | 0.86 | 33 |
| hybrid (BM25 + dense, RRF) | 0.94 | 0.87 | 1.00 | 1.00 | 0.83 | 1.00 | 0.88 | 5 |
| **hybrid + rerank (default)** | **1.00** | **1.00** | **1.00** | **1.00** | **0.92** | **1.00** | **0.94** | 336 |

Misses at 5: bm25 — p03, p05, p06, p08, p13; hybrid — p03, p05; hybrid + rerank — none.

## Reading this

- The gain is in paraphrased questions ("How hard is the main pump allowed to push?"
  vs "discharge pressure … 250 bar"). Keyword and identifier lookups were already
  perfect with BM25 and stay perfect: fusion does not drown exact matches.
- Reranking alone cannot help BM25 on paraphrases: a chunk BM25 never retrieves never
  reaches the reranker. Dense retrieval brings it into the pool; the reranker then
  puts it first (R@1 0.83 -> 0.92).
- Latency: rerank costs about 9 ms per candidate on this CPU; chat reranks up to 50.
  The LLM call that follows takes seconds, so this is a small share of a chat turn.

## Caveats

- Small set, and corpus and questions were written by the same author: absolute
  numbers are optimistic. With 37 chunks the 50-candidate pool covers the whole corpus,
  which flatters the reranker. Use this to compare configurations; build a set from
  real documents and real user questions before quoting quality numbers.
