"""
File: test_uncited_answer.py
Description: An answer the model did not cite is not given a citation
"""

from __future__ import annotations

from seismobrain_adapters.models.in_process import InProcessModelGateway
from seismobrain_core.context_builder import EvidenceItem
from seismobrain_core.doc_qa import DocQaResult, run_doc_qa
from seismobrain_core.grounding_balanced import GroundingMode
from seismobrain_core.ports.llm_provider import LLMCompletion, LLMProviderKind


def _run(mode: GroundingMode) -> DocQaResult:
    evidence = [EvidenceItem(chunk_id="c1", text="Torque is 40 Nm.", relevance=0.9)]

    def generate(messages, max_tokens, temperature, seed):  # type: ignore[no-untyped-def]
        return LLMCompletion(
            text="Torque is 40 Nm. It applies to all flange sizes.",
            provider=LLMProviderKind.OPENAI_COMPATIBLE,
            model_id="stub",
        )

    return run_doc_qa(
        "What is the torque?",
        retrieve=lambda _q: list(evidence),
        guard=lambda items: items,
        rerank=lambda _q, items: items,
        generate=generate,
        gateway=InProcessModelGateway(),
        citation_meta={},
        mode=mode,
    )


def test_balanced_releases_uncited_sentences_without_a_citation() -> None:
    result = _run(GroundingMode.BALANCED)
    assert result.grounding is not None
    assert [s.label for s in result.grounding.sentences] == ["no_citation", "no_citation"]
    assert result.citations == ()


def test_strict_refuses_an_uncited_answer() -> None:
    result = _run(GroundingMode.STRICT)
    assert result.refusal is not None
    assert result.answer_text is None
