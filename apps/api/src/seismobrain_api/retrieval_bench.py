"""
File: retrieval_bench.py
Description: Compare Starter retrieval configurations (BM25 / hybrid / rerank) on a labelled set
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Usage: `npm run eval:retrieval` (or `uv run python -m seismobrain_api.retrieval_bench`).

Ingests the corpus through the same parse -> chunk -> index path as Starter ingest,
then runs every question through four configurations:

  bm25            keyword arm only, no rerank (the previous Starter behaviour)
  bm25+rerank     keyword arm, cross-encoder rerank of the top RERANK_POOL
  hybrid          keyword + dense arms fused with RRF, no rerank
  hybrid+rerank   fused arms, then cross-encoder rerank (the current default)

A question is a hit at k when one of the top-k chunks comes from the labelled
document and contains the labelled answer string.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from seismobrain_api.chat_doc_qa import FINAL_TOP_K, RERANK_POOL
from seismobrain_api.document_text import extract_structured_document
from seismobrain_api.search_index import IndexedHit, InMemorySearchIndex
from seismobrain_api.starter_ingest import build_hits
from seismobrain_core.answerability import EvidenceSnippet, heuristic_answerability
from seismobrain_core.chunking import DEFAULT_CHILD_MAX_TOKENS
from seismobrain_core.context_builder import EvidenceItem, build_context
from seismobrain_core.doc_qa import DEFAULT_MAX_CONTEXT_TOKENS
from seismobrain_models.backends import ModelBackend, order_by_scores
from seismobrain_models.config import ModelsSettings, build_backend

DEFAULT_DATASET = Path("eval/datasets/starter-retrieval-v1")

# Requests no document collection here could answer; added to every gate analysis as
# the "clearly off-topic" class.
OFF_TOPIC = (
    "How do I bake banana bread?",
    "Write a short poem about the sea.",
    "What's a good name for a cat?",
    "How do I reset my email password?",
    "Translate good morning into French.",
    "Recommend a movie for tonight.",
    "How many calories are in an apple?",
    "What is the stock price of Apple today?",
    "Tell me a joke.",
    "Book a meeting room for 3 pm.",
    "What's the weather tomorrow?",
    "Who are you?",
)
CUTOFFS = (1, 5, FINAL_TOP_K)


@dataclass(frozen=True, slots=True)
class Question:
    id: str
    type: str
    doc: str
    answer: str
    q: str


def load_dataset(root: Path) -> tuple[list[tuple[str, bytes]], list[Question]]:
    """Questions of type "unanswerable" have no answer in the corpus; retrieval metrics
    skip them and the gate analysis uses them as negatives."""
    corpus = [(p.name, p.read_bytes()) for p in sorted((root / "corpus").iterdir())]
    raw = yaml.safe_load((root / "questions.yaml").read_text(encoding="utf-8"))
    return corpus, [Question(**item) for item in raw["questions"]]


def answerable(questions: list[Question]) -> list[Question]:
    return [q for q in questions if q.type != "unanswerable"]


def build_index(
    corpus: list[tuple[str, bytes]],
    embedder: ModelBackend | None,
    *,
    child_max_tokens: int = DEFAULT_CHILD_MAX_TOKENS,
) -> InMemorySearchIndex:
    index = InMemorySearchIndex(embedder=embedder)
    for filename, data in corpus:
        stem = filename.rsplit(".", 1)[0]
        hits = build_hits(
            document_id=stem,
            collection_id="bench",
            title=stem,
            document=extract_structured_document(filename, data),
            pages=[],
            child_max_tokens=child_max_tokens,
        )
        index.replace_document(stem, hits)
    return index


def _is_answer(hit: IndexedHit, question: Question) -> bool:
    return hit.document_id == question.doc and question.answer.lower() in hit.text.lower()


def run_config(
    index: InMemorySearchIndex,
    questions: list[Question],
    reranker: ModelBackend | None,
) -> dict[str, Any]:
    ranks: list[tuple[Question, int | None]] = []
    latencies: list[float] = []
    for question in questions:
        started = time.perf_counter()
        pool = index.query(text=question.q, collection_ids=["bench"])[:RERANK_POOL]
        if reranker is not None and pool:
            order = order_by_scores(reranker.rerank_scores(question.q, [h.text for h in pool]))
            pool = [pool[i] for i in order]
        latencies.append((time.perf_counter() - started) * 1000)
        rank = next((r for r, hit in enumerate(pool, 1) if _is_answer(hit, question)), None)
        ranks.append((question, rank))

    def summarize(subset: list[tuple[Question, int | None]]) -> dict[str, float]:
        n = len(subset) or 1
        out = {
            f"recall@{k}": sum(1 for _, r in subset if r is not None and r <= k) / n
            for k in CUTOFFS
        }
        out[f"mrr@{FINAL_TOP_K}"] = (
            sum(1.0 / r for _, r in subset if r is not None and r <= FINAL_TOP_K) / n
        )
        return out

    by_type: dict[str, list[tuple[Question, int | None]]] = defaultdict(list)
    for item in ranks:
        by_type[item[0].type].append(item)
    return {
        "all": summarize(ranks),
        **{kind: summarize(items) for kind, items in sorted(by_type.items())},
        "median_ms": statistics.median(latencies) if latencies else 0.0,
        "misses_at_5": [q.id for q, r in ranks if r is None or r > 5],
    }


def run_context_sweep(
    corpus: list[tuple[str, bytes]],
    questions: list[Question],
    backend: ModelBackend,
    sizes: list[int],
    *,
    max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
) -> dict[int, dict[str, float]]:
    """Hybrid + rerank at each child chunk size, scored on what the LLM would see:
    the reranked top FINAL_TOP_K packed into the context budget, as in chat."""
    out: dict[int, dict[str, float]] = {}
    for size in sizes:
        index = build_index(corpus, embedder=backend, child_max_tokens=size)
        in_context = 0
        top1 = 0
        context_words: list[int] = []
        for question in questions:
            pool = index.query(text=question.q, collection_ids=["bench"])[:RERANK_POOL]
            order = order_by_scores(backend.rerank_scores(question.q, [h.text for h in pool]))
            top = [pool[i] for i in order][:FINAL_TOP_K]
            items = [
                EvidenceItem(chunk_id=str(i), text=h.text, relevance=1.0 - i / len(top))
                for i, h in enumerate(top)
            ]
            built = build_context(items, max_tokens=max_context_tokens)
            sent = [top[int(item.chunk_id)] for _, item in built.blocks]
            context_words.append(built.token_count)
            in_context += any(_is_answer(hit, question) for hit in sent)
            top1 += bool(top) and _is_answer(top[0], question)
        words = [len(h.text.split()) for h in index.hits]
        n = len(questions)
        out[size] = {
            "chunks": float(len(index.hits)),
            "mean_chunk_words": statistics.mean(words),
            "max_chunk_words": float(max(words)),
            "recall@1": top1 / n,
            "in_context_recall": in_context / n,
            "mean_context_words": statistics.mean(context_words),
        }
    return out


@dataclass(frozen=True, slots=True)
class GateSample:
    question: Question
    top_score: float
    top_cosine: float
    lexical_ok: bool
    answer_in_context: bool


def collect_gate_samples(
    index: InMemorySearchIndex, questions: list[Question], backend: ModelBackend
) -> list[GateSample]:
    """For each question: the reranker's best score over the chat pool, the decision of
    the word-overlap gate on the same evidence, and (answerable questions) whether the
    answer chunk reaches the context the model would see."""
    samples: list[GateSample] = []
    off_topic = [
        Question(id=f"off{i:02d}", type="offtopic", doc="", answer="", q=q)
        for i, q in enumerate(OFF_TOPIC, 1)
    ]
    for question in [*questions, *off_topic]:
        pool = index.query(text=question.q, collection_ids=["bench"])[:RERANK_POOL]
        scores = backend.rerank_scores(question.q, [h.text for h in pool])
        order = order_by_scores(scores)
        top = [pool[i] for i in order][:FINAL_TOP_K]
        lexical = heuristic_answerability(
            question.q,
            [
                EvidenceSnippet(text=h.text, relevance=1.0 - r / len(top))
                for r, h in enumerate(top)
            ],
        )
        items = [
            EvidenceItem(chunk_id=str(r), text=h.text, relevance=1.0 - r / len(top))
            for r, h in enumerate(top)
        ]
        sent = [
            top[int(item.chunk_id)]
            for _, item in build_context(items, max_tokens=DEFAULT_MAX_CONTEXT_TOKENS).blocks
        ]
        samples.append(
            GateSample(
                question=question,
                top_score=max(scores) if scores else float("-inf"),
                top_cosine=index.top_dense_similarity(question.q, collection_ids=["bench"])
                or 0.0,
                lexical_ok=lexical.answerable,
                answer_in_context=question.type not in {"unanswerable", "offtopic"}
                and any(_is_answer(h, question) for h in sent),
            )
        )
    return samples


def gate_table(
    samples: list[GateSample], thresholds: list[float], cosines: list[float]
) -> list[dict[str, Any]]:
    """Accept rate on answerable questions whose answer reached the context (refusing
    those is the gate's fault); reject rates on near-miss unanswerable and off-topic."""
    positives = [s for s in samples if s.answer_in_context]
    near_miss = [s for s in samples if s.question.type == "unanswerable"]
    off_topic = [s for s in samples if s.question.type == "offtopic"]

    def rate(group: list[GateSample], accept: Any, accepted: bool) -> float:
        return sum(1 for s in group if bool(accept(s)) == accepted) / max(len(group), 1)

    def row(name: str, accept: Any) -> dict[str, Any]:
        return {
            "gate": name,
            "answerable_accepted": rate(positives, accept, True),
            "near_miss_rejected": rate(near_miss, accept, False),
            "off_topic_rejected": rate(off_topic, accept, False),
        }

    rows = [row("word overlap (previous)", lambda s: s.lexical_ok)]
    rows += [row(f"rerank >= {t:g}", lambda s, t=t: s.top_score >= t) for t in thresholds]
    rows += [row(f"cosine >= {c:g}", lambda s, c=c: s.top_cosine >= c) for c in cosines]
    rows += [
        row(f"overlap or cos >= {c:g}", lambda s, c=c: s.lexical_ok or s.top_cosine >= c)
        for c in cosines
    ]
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare Starter retrieval configurations.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--json", type=Path, help="also write results to this file")
    parser.add_argument(
        "--chunk-sizes",
        default="",
        help="comma-separated child chunk sizes (words) to sweep, e.g. 50,100,150",
    )
    parser.add_argument(
        "--gate-thresholds",
        default="",
        help="comma-separated rerank-score thresholds to evaluate as answerability gates",
    )
    parser.add_argument(
        "--gate-cosines",
        default="",
        help="comma-separated dense-similarity thresholds to evaluate as gates",
    )
    args = parser.parse_args(argv)

    corpus, questions = load_dataset(args.dataset)
    backend = build_backend(ModelsSettings())
    warm_up = getattr(backend, "warm_up", None)
    if callable(warm_up):
        warm_up()
    if not backend.supports_dense:
        print("FAIL: embedding models unavailable; run `npm run models:download`", file=sys.stderr)
        return 1

    retrievable = answerable(questions)
    bm25_index = build_index(corpus, embedder=None)
    hybrid_index = build_index(corpus, embedder=backend)
    configs = {
        "bm25": run_config(bm25_index, retrievable, reranker=None),
        "bm25+rerank": run_config(bm25_index, retrievable, reranker=backend),
        "hybrid": run_config(hybrid_index, retrievable, reranker=None),
        "hybrid+rerank": run_config(hybrid_index, retrievable, reranker=backend),
    }

    chunks = len(hybrid_index.hits)
    print(f"{len(retrievable)} questions, {len(corpus)} documents, {chunks} chunks")
    groups = ["all", *sorted({q.type for q in retrievable})]
    header = f"{'config':<15}" + "".join(f"{g + ' R@5':>16}" for g in groups)
    print(header + f"{'all R@1':>10}{'all R@20':>10}{'MRR':>8}{'ms':>8}")
    for name, result in configs.items():
        row = f"{name:<15}" + "".join(f"{result[g]['recall@5']:>16.2f}" for g in groups)
        allr = result["all"]
        row += (
            f"{allr['recall@1']:>10.2f}{allr[f'recall@{FINAL_TOP_K}']:>10.2f}"
            f"{allr[f'mrr@{FINAL_TOP_K}']:>8.2f}{result['median_ms']:>8.1f}"
        )
        print(row)
    for name, result in configs.items():
        print(f"misses@5 {name}: {', '.join(result['misses_at_5']) or '-'}")
    report: dict[str, Any] = dict(configs)
    if args.chunk_sizes:
        sizes = [int(x) for x in args.chunk_sizes.split(",") if x.strip()]
        sweep = run_context_sweep(corpus, retrievable, backend, sizes)
        report["chunk_size_sweep"] = sweep
        print(
            "\nhybrid+rerank by child chunk size "
            f"(context budget {DEFAULT_MAX_CONTEXT_TOKENS} words)"
        )
        print(
            f"{'size':>6}{'chunks':>8}{'mean w':>8}{'max w':>7}"
            f"{'R@1':>7}{'in ctx':>8}{'ctx words':>11}"
        )
        for size, r in sweep.items():
            print(
                f"{size:>6}{r['chunks']:>8.0f}{r['mean_chunk_words']:>8.0f}"
                f"{r['max_chunk_words']:>7.0f}{r['recall@1']:>7.2f}"
                f"{r['in_context_recall']:>8.2f}{r['mean_context_words']:>11.0f}"
            )
    if args.gate_thresholds or args.gate_cosines:
        thresholds = [float(x) for x in args.gate_thresholds.split(",") if x.strip()]
        cosines = [float(x) for x in args.gate_cosines.split(",") if x.strip()]
        samples = collect_gate_samples(hybrid_index, questions, backend)
        table = gate_table(samples, thresholds, cosines)
        report["gate"] = table
        report["gate_samples"] = [
            {
                "id": g.question.id,
                "type": g.question.type,
                "top_score": g.top_score,
                "top_cosine": g.top_cosine,
                "lexical_ok": g.lexical_ok,
                "answer_in_context": g.answer_in_context,
            }
            for g in samples
        ]
        counts = {
            kind: sum(1 for g in samples if g.question.type == kind)
            for kind in ("unanswerable", "offtopic")
        }
        positives = sum(1 for g in samples if g.answer_in_context)
        print(
            f"\nanswerability gate ({positives} answerable with answer in context, "
            f"{counts['unanswerable']} near-miss unanswerable, {counts['offtopic']} off-topic)"
        )
        print(f"{'gate':<26}{'answerable ok':>15}{'near-miss rej':>15}{'off-topic rej':>15}")
        for r in table:
            print(
                f"{r['gate']:<26}{r['answerable_accepted']:>15.2f}"
                f"{r['near_miss_rejected']:>15.2f}{r['off_topic_rejected']:>15.2f}"
            )
    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
