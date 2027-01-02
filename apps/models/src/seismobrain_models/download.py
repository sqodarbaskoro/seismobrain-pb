"""
File: download.py
Description: Pre-download the fastembed embedding + reranker models (setup, air-gapped bundles)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Usage: `npm run models:download` (or `uv run python -m seismobrain_models.download`).
Files go to SB_MODELS_CACHE_DIR, else <SB_DATA_DIR>/models — the directory the
Starter app reads. For an air-gapped host, run this on a connected machine and copy
the directory across; AIR_GAPPED=true then loads it without any network access.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from seismobrain_models.backends import FastEmbedBackend
from seismobrain_models.config import ModelsSettings
from seismobrain_models.nli import NliChecker


def main(argv: list[str] | None = None) -> int:
    settings = ModelsSettings()
    default_dir = settings.cache_dir or Path(os.environ.get("SB_DATA_DIR", "data")) / "models"
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--cache-dir", type=Path, default=default_dir)
    parser.add_argument("--embed-model", default=settings.embed_model)
    parser.add_argument("--rerank-model", default=settings.rerank_model)
    args = parser.parse_args(argv)

    backend = FastEmbedBackend(
        embed_model=args.embed_model,
        rerank_model=args.rerank_model,
        cache_dir=args.cache_dir,
    )
    started = time.monotonic()
    try:
        backend.warm_up()
        # A real call proves the files load, not just that they downloaded.
        backend.rerank_scores("check", ["check"])
        backend.embed_query("check")
        nli = NliChecker(model=settings.nli_model, cache_dir=args.cache_dir)
        if settings.nli_model and not nli.load():
            raise RuntimeError(f"entailment model {settings.nli_model} did not load")
    except Exception as exc:  # noqa: BLE001 — report and exit non-zero
        print(f"FAIL: could not download/load models: {exc}", file=sys.stderr)
        return 1
    print(
        f"OK: {args.embed_model} + {args.rerank_model} + {settings.nli_model or 'no NLI'} "
        f"ready in {args.cache_dir} "
        f"({time.monotonic() - started:.1f}s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
