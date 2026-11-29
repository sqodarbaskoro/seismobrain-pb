"""
File: squad_to_bench.py
Description: Convert SQuAD v1.1 (validation) into the retrieval-bench dataset layout
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

SQuAD is CC BY-SA 4.0, so it is not committed here. To reproduce:

    curl -L -o validation.parquet \\
      https://huggingface.co/datasets/rajpurkar/squad/resolve/main/plain_text/validation-00000-of-00001.parquet
    curl -L -o v2_validation.parquet \\
      https://huggingface.co/datasets/rajpurkar/squad_v2/resolve/main/squad_v2/validation-00000-of-00001.parquet
    uv run --with pyarrow python eval/tools/squad_to_bench.py validation.parquet /tmp/squad-bench \\
      --v2-parquet v2_validation.parquet
    npm run eval:retrieval -- --dataset /tmp/squad-bench --chunk-sizes 50,100,150,200,300

Each selected Wikipedia article becomes one Markdown document (paragraphs joined, no
headings, so chunk boundaries are decided by chunk size alone). A question is kept
only when its answer string occurs exactly once in its article, so "the retrieved
chunk contains the answer" cannot be satisfied by an unrelated mention.
"""

from __future__ import annotations

import argparse
import random
import re
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq
import yaml


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("parquet", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--articles", type=int, default=12)
    parser.add_argument("--questions", type=int, default=150)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--v2-parquet",
        type=Path,
        help="SQuAD v2 dev parquet: adds its unanswerable questions for the chosen articles",
    )
    parser.add_argument("--unanswerable", type=int, default=150)
    args = parser.parse_args()

    rows = pq.read_table(args.parquet).to_pylist()
    paragraphs: dict[str, list[str]] = defaultdict(list)
    questions: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for row in rows:
        title = row["title"]
        if row["context"] not in paragraphs[title]:
            paragraphs[title].append(row["context"])
        answer = row["answers"]["text"][0]
        questions[title].append((row["id"], row["question"], answer))

    rng = random.Random(args.seed)
    titles = sorted(paragraphs)
    rng.shuffle(titles)
    chosen = sorted(titles[: args.articles])

    (args.out / "corpus").mkdir(parents=True, exist_ok=True)
    kept: list[dict[str, str]] = []
    for title in chosen:
        stem = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_").lower()
        body = "\n\n".join(paragraphs[title])
        (args.out / "corpus" / f"{stem}.md").write_text(
            f"# {title.replace('_', ' ')}\n\n{body}\n", encoding="utf-8"
        )
        lowered = body.lower()
        for qid, question, answer in questions[title]:
            if len(answer) >= 4 and lowered.count(answer.lower()) == 1:
                kept.append(
                    {"id": qid, "type": "squad", "doc": stem, "answer": answer, "q": question}
                )
    rng.shuffle(kept)
    kept = sorted(kept[: args.questions], key=lambda q: (q["doc"], q["id"]))
    if args.v2_parquet:
        # SQuAD 2.0 unanswerable questions: written by crowdworkers to look like
        # answerable ones about the same article, so they are hard negatives for
        # an answerability gate.
        stems = {t: re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_").lower() for t in chosen}
        negatives = [
            {"id": row["id"], "type": "unanswerable", "doc": stems[row["title"]],
             "answer": "", "q": row["question"]}
            for row in pq.read_table(args.v2_parquet).to_pylist()
            if row["title"] in stems and not row["answers"]["text"]
        ]
        rng.shuffle(negatives)
        kept += sorted(negatives[: args.unanswerable], key=lambda q: (q["doc"], q["id"]))
    (args.out / "questions.yaml").write_text(
        yaml.safe_dump({"name": "squad-v1.1-dev-subset", "questions": kept}, sort_keys=False),
        encoding="utf-8",
    )
    words = sum(len(p.split()) for t in chosen for p in paragraphs[t])
    negative_count = sum(1 for q in kept if q["type"] == "unanswerable")
    print(
        f"{len(chosen)} articles, {words} words, {len(kept) - negative_count} answerable + "
        f"{negative_count} unanswerable questions -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
