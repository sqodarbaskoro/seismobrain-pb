"""
File: nli.py
Description: CPU entailment check that catches claims contradicting their evidence
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2027-01-01
Modified: 2027-01-01
Version: 0.1.0
Copyright: © 2027 Sri Yanto Qodarbaskoro

Word overlap cannot tell "must run dry" from "must not run dry". A small natural
language inference cross-encoder can. It only ever lowers a label, never raises one.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

DEFAULT_NLI_MODEL = "cross-encoder/nli-MiniLM2-L6-H768"
# Pinned so an upstream change cannot silently alter verification.
_REVISIONS = {DEFAULT_NLI_MODEL: "b95119ce93d3e065de6214e38cd4a97b0f2f2c6d"}
_FILES = ["config.json", "tokenizer.json", "onnx/model.onnx"]
_CONTRADICTION, _ENTAILMENT = 0, 1  # the model's label order
_THRESHOLD = 0.5
_MAX_UNITS = 64
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n")


def closest(claim: str, units: list[str]) -> int:
    """Index of the sentence or row sharing the most words with the claim (the whole
    evidence, at index 0, is judged separately)."""
    words = set(re.findall(r"[a-z0-9]+", claim.lower()))
    return max(
        range(1 if len(units) > 1 else 0, len(units)),
        key=lambda i: len(words & set(re.findall(r"[a-z0-9]+", units[i].lower()))),
    )


def premises(evidence: str) -> list[str]:
    """The whole evidence plus each sentence or table row, without context headers."""
    lines = [x for x in evidence.splitlines() if not x.startswith("Document: ")]
    whole = "\n".join(lines).strip()
    units = [u.strip() for u in _SENTENCE.split(whole) if u.strip()]
    return list(dict.fromkeys([whole, *units]))[:_MAX_UNITS] if whole else []


@dataclass
class NliChecker:
    model: str = DEFAULT_NLI_MODEL
    cache_dir: Path | None = None
    offline: bool = False
    threads: int | None = None
    retry_seconds: float = 300.0
    _session: Any = field(default=None, init=False, repr=False)
    _tokenizer: Any = field(default=None, init=False, repr=False)
    _failed_at: float | None = field(default=None, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def ready(self) -> bool:
        return self._session is not None

    def load(self) -> bool:
        """Load now (blocking). Never raises: verification degrades without it."""
        with self._lock:
            if self.ready:
                return True
            try:
                import onnxruntime as ort  # type: ignore[import-untyped]
                from huggingface_hub import snapshot_download
                from tokenizers import Tokenizer

                root = Path(
                    snapshot_download(
                        self.model,
                        revision=_REVISIONS.get(self.model),
                        cache_dir=str(self.cache_dir) if self.cache_dir else None,
                        allow_patterns=_FILES,
                        local_files_only=self.offline,
                    )
                )
                tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
                tokenizer.enable_truncation(512)
                tokenizer.enable_padding()
                options = ort.SessionOptions()
                if self.threads:
                    options.intra_op_num_threads = self.threads
                session = ort.InferenceSession(
                    str(root / "onnx" / "model.onnx"),
                    options,
                    providers=["CPUExecutionProvider"],
                )
            except Exception as exc:  # noqa: BLE001 — any load failure degrades
                self._failed_at = time.monotonic()
                _log.warning(
                    "Entailment model unavailable (%s: %s); contradictions are only "
                    "partly detected until it loads.",
                    type(exc).__name__,
                    exc,
                )
                return False
            self._tokenizer, self._session = tokenizer, session
            return True

    def contradicts(self, claim: str, evidence: str) -> bool | None:
        """True when the evidence contradicts the claim. None while the model is not
        loaded; a load is then started in the background so no request waits."""
        if not self.ready:
            due = self._failed_at is None or (
                time.monotonic() - self._failed_at >= self.retry_seconds
            )
            if due and not self._lock.locked():
                threading.Thread(target=self.load, name="nli-load", daemon=True).start()
            return None
        units = premises(evidence)
        if not units:
            return False
        import numpy as np

        # Only the whole passage and the closest sentence are scored: an unrelated row
        # or sentence ("M12: 40 Nm") says nothing about a claim about M16, and every
        # extra pair costs CPU time. The whole passage stays because a contradiction
        # can depend on an earlier sentence ("It must not be closed").
        picked = sorted({0, closest(claim, units)})
        encoded = self._tokenizer.encode_batch([(units[i], claim) for i in picked])
        columns = {
            "input_ids": [e.ids for e in encoded],
            "attention_mask": [e.attention_mask for e in encoded],
            "token_type_ids": [e.type_ids for e in encoded],
        }
        feed = {
            i.name: np.array(columns[i.name], dtype=np.int64)
            for i in self._session.get_inputs()
        }
        logits = self._session.run(None, feed)[0]
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs = exp / exp.sum(axis=1, keepdims=True)
        return bool(
            probs[:, _CONTRADICTION].max() >= _THRESHOLD
            and probs[:, _ENTAILMENT].max() < _THRESHOLD
        )
