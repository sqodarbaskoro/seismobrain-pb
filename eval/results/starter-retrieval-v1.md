# Starter retrieval: keyword vs hybrid vs reranked, and chunk size

**Date:** 2026-11-29 · **Models:** `BAAI/bge-small-en-v1.5` (embeddings),
`Xenova/ms-marco-MiniLM-L-6-v2` (reranker), fastembed 0.9.1, CPU.
**Command:** `npm run eval:retrieval` (add `--chunk-sizes 50,100,150` for the sweep,
`--dataset DIR` for another set).

A question counts as retrieved at k when a top-k chunk comes from the labelled document
and contains the labelled answer string. "Answer in context" applies the chat path end
to end: rerank the top 50 fused candidates, keep 20, pack them into the 2,000-word
context budget, and check whether the answer chunk made it in.

## 1. Retrieval configurations (hand-written set)

`eval/datasets/starter-retrieval-v1`: 7 field-equipment documents (1,926 words), 43
questions (19 paraphrase, 16 keyword, 8 identifier). 100-word chunks (38 chunks).

| Config | R@5 all | R@5 paraphrase | R@5 keyword | R@5 identifier | R@1 all | MRR@20 | Median ms |
|---|---|---|---|---|---|---|---|
| bm25 (previous default) | 0.86 | 0.68 | 1.00 | 1.00 | 0.65 | 0.75 | 0.1 |
| bm25 + rerank | 0.91 | 0.79 | 1.00 | 1.00 | 0.88 | 0.89 | 49 |
| hybrid (BM25 + dense, RRF) | 0.95 | 0.89 | 1.00 | 1.00 | 0.81 | 0.87 | 4 |
| **hybrid + rerank (default)** | **0.98** | **0.95** | **1.00** | **1.00** | **0.88** | **0.92** | 373 |

The gain is in paraphrased questions; keyword and identifier lookups were already
perfect and stay perfect. With 50-word chunks the default scored R@5 0.95, R@1 0.88,
MRR 0.91 on the same 43 questions.

Caveat: corpus and questions share an author and the corpus is smaller than the context
budget, so this set compares configurations but cannot judge chunk size (every setting
fits entirely in context).

## 2. Configurations and chunk size on SQuAD (independent labels)

`eval/tools/squad_to_bench.py`: 12 Wikipedia articles from SQuAD v1.1 dev (65,746 words,
33x the context budget), 150 questions whose answer occurs once in its article.
Articles have no headings, so chunk boundaries come from chunk size alone. Not committed
(CC BY-SA); the tool's docstring has the commands to regenerate it.

At 50-word chunks (1,757 chunks):

| Config | R@5 | R@1 | R@20 | MRR@20 | Median ms |
|---|---|---|---|---|---|
| bm25 | 0.89 | 0.67 | 0.93 | 0.76 | 1 |
| bm25 + rerank | 0.93 | 0.81 | 0.95 | 0.87 | 295 |
| hybrid | 0.91 | 0.67 | 0.96 | 0.78 | 32 |
| hybrid + rerank | 0.96 | 0.83 | 0.98 | 0.89 | 402 |

Chunk-size sweep, hybrid + rerank:

| Child chunk (words) | Chunks | Mean words | R@1 | Answer in context | Context words used | Rerank median ms |
|---|---|---|---|---|---|---|
| 50 (previous) | 1757 | 44 | 0.83 | 0.98 | 902 | 343 |
| **100 (default)** | 770 | 92 | 0.82 | **0.99** | 1841 | 500 |
| 150 | 490 | 140 | 0.85 | 0.99 | 1952 | 803 |
| 200 | 358 | 190 | 0.82 | 0.99 | 1920 | — |
| 300 | 236 | 285 | 0.82 | 0.98 | 1860 | — |

## Decision: 100-word child chunks (`chunker-v3`)

- Retrieval accuracy is flat from 50 to 300 words (differences of one or two questions
  out of 150). SQuAD questions target single sentences, which favours small chunks, so
  "no loss" here is a conservative result for larger chunks.
- What changes is what the model reads. At 50 words it gets 20 fragments filling under
  half the budget; at 100 the same 20 chunks carry twice the surrounding text (units,
  conditions, the rest of a procedure step) and just fit the 2,000-word budget. From 150
  words up the budget overflows and the lowest of the top 20 are dropped.
- 2.3x fewer chunks to embed and store; rerank latency +160 ms per question.
- Answer quality (does more context per chunk produce better-grounded answers?) is not
  measured here; that needs an LLM-judged eval.
