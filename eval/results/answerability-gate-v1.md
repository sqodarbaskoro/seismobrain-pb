# Answerability gate: word overlap vs reranker score vs embedding similarity

**Date:** 2026-11-29 · **Command:** `npm run eval:retrieval -- --gate-thresholds=-10,-5,0 --gate-cosines=0.5,0.55,0.58,0.6,0.62,0.65` (add `--dataset DIR` for SQuAD)
**Models:** `BAAI/bge-small-en-v1.5`, `Xenova/ms-marco-MiniLM-L-6-v2` · 100-word chunks.

The gate runs before generation and decides whether retrieval found anything worth
sending to the model. Three question classes:

- **answerable**: the answer chunk reached the model's context (refusing these is
  the gate's fault, not retrieval's);
- **near-miss unanswerable**: on-topic for the documents, but they do not contain the
  answer ("What is the warranty period for the VX-90?");
- **off-topic**: nothing in the collection relates ("How do I bake banana bread?").

## Hand-written set (43 answerable, 20 near-miss, 12 off-topic)

| Gate | Answerable accepted | Near-miss rejected | Off-topic rejected |
|---|---|---|---|
| word overlap (previous) | 0.79 | 0.10 | 0.67 |
| rerank score >= -10 | 0.93 | 0.00 | 0.92 |
| rerank score >= -5 | 0.72 | 0.35 | 1.00 |
| rerank score >= 0 | 0.56 | 0.70 | 1.00 |
| cosine >= 0.50 | 1.00 | 0.00 | 0.58 |
| **cosine >= 0.55** | **1.00** | 0.00 | **0.92** |
| cosine >= 0.58 | 0.98 | 0.05 | 1.00 |
| cosine >= 0.60 | 0.88 | 0.10 | 1.00 |
| word overlap or cosine >= 0.55 | 1.00 | 0.00 | 0.67 |

Score ranges by class:

| Class | Reranker top score | Top cosine similarity |
|---|---|---|
| answerable | -11.3 … 9.8 | 0.56 … 0.89 |
| near-miss unanswerable | -9.6 … 5.4 | 0.58 … 0.79 |
| off-topic | -11.4 … -11.0 | 0.38 … 0.59 |

## Findings

- **The previous word-overlap gate refused 21% of answerable questions** whose
  answer was already in the context — mostly paraphrases, the questions hybrid
  retrieval was added to answer — while letting a third of off-topic requests through.
- **The reranker's absolute score is not an answerability signal.** It ranks chunks
  well for one question, but colloquial questions score as low as off-topic ones
  ("Can a puffed up cell go on the plane?" -11.3, "How do I bake banana bread?" -11.1),
  and near-miss questions score high because the chunk is on-topic.
- **No retrieval score separates near-miss unanswerable questions from answerable
  ones** — they are about the same thing by construction. Those are left to the model's
  INSUFFICIENT_EVIDENCE reply and sentence verification, which come after the gate.
- **Embedding similarity separates off-topic requests on this set** (but see SQuAD below).

## SQuAD validation (148 answerable, 150 adversarial unanswerable, 12 off-topic)

`eval/tools/squad_to_bench.py ... --v2-parquet`: 12 Wikipedia articles from SQuAD v1.1 dev,
with SQuAD 2.0's unanswerable questions for the same articles (written to look answerable).

| Gate | Answerable accepted | Near-miss rejected | Off-topic rejected |
|---|---|---|---|
| word overlap (previous) | 1.00 | 0.01 | 0.25 |
| rerank score >= -5 | 0.98 | 0.06 | 0.92 |
| rerank score >= 0 | 0.90 | 0.25 | 1.00 |
| cosine >= 0.55 | 0.99 | 0.02 | 0.67 |
| cosine >= 0.62 | 0.88 | 0.12 | 0.92 |
| **cosine >= 0.55 or rerank >= -5** | **1.00** | 0.01 | **0.67** |

On broad Wikipedia text, off-topic requests reach higher similarity (up to 0.63) than on
the technical set, so similarity alone lets more through; SQuAD questions are well
formed, so the reranker does better here than on the colloquial hand-written set. The
two signals fail in opposite cases, but they do not open a clean gap: colloquial
answerable questions in the hand-written set (similarity 0.56–0.62, rerank about -11)
look like off-topic requests on SQuAD.

## Decision

Accept when **top cosine >= 0.55 or top rerank score >= -5** (`bge-small-en-v1.5`,
`ms-marco-MiniLM-L-6-v2`); refuse otherwise. Chosen as the most permissive setting that
accepts every answerable question on both sets, because the two errors are not equal:

- refusing an answerable question is a wrong answer the user sees;
- letting an off-topic request through costs one LLM call, after which the model's
  INSUFFICIENT_EVIDENCE reply and sentence verification still refuse it.

| | Answerable accepted (hand / SQuAD) | Off-topic rejected (hand / SQuAD) |
|---|---|---|
| word overlap (previous) | 0.79 / 1.00 | 0.67 / 0.25 |
| **new gate** | **1.00 / 1.00** | **0.92 / 0.67** |

Both columns improve on both sets. Near-miss unanswerable questions are not caught by
either gate (0.00 / 0.01); that is unchanged and stays with the post-retrieval checks.

Limits: 12 off-topic questions per set is a small sample, and the thresholds are
specific to these two models. Other models fall back to word overlap unless
`SB_MODELS_GATE_MIN_SIMILARITY` / `SB_MODELS_GATE_MIN_RERANK_SCORE` are set.
