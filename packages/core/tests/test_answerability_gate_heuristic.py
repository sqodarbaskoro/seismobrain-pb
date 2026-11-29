"""
File: test_answerability_gate_heuristic.py
Description: FR-RET-05 — heuristic query-level answerability gate
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-09-17
Version: 0.2.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

from seismobrain_core.answerability import (
    EvidenceSnippet,
    SemanticGateInput,
    heuristic_answerability,
)


def test_overlapping_evidence_is_answerable() -> None:
    decision = heuristic_answerability(
        "pump seal procedure",
        [EvidenceSnippet("The pump seal procedure requires isolation.", 0.8)],
    )
    assert decision.answerable is True


def test_unrelated_evidence_not_answerable() -> None:
    decision = heuristic_answerability(
        "pump seal procedure",
        [EvidenceSnippet("The cafeteria menu changes weekly.", 0.9)],
    )
    assert decision.answerable is False
    assert decision.reason == "insufficient_evidence"


def test_empty_evidence_refuses() -> None:
    decision = heuristic_answerability("anything", [])
    assert decision.answerable is False
    assert decision.reason == "no_evidence"


def test_inventory_question_with_scoped_evidence_is_answerable() -> None:
    decision = heuristic_answerability(
        "What's in my documents?",
        [EvidenceSnippet("Torque for flange P2/94 is 40 Nm.", 1.0)],
    )
    assert decision.answerable is True
    assert decision.reason == "scoped_inventory"


_PUMP = [EvidenceSnippet("Maximum discharge pressure of the pump is 250 bar.", 1.0)]


def test_semantic_gate_accepts_a_paraphrase_word_overlap_refuses() -> None:
    question = "How hard can the vibe push?"
    assert not heuristic_answerability(question, _PUMP).answerable
    decision = heuristic_answerability(
        question, _PUMP, semantic=SemanticGateInput(top_similarity=0.66, min_similarity=0.6)
    )
    assert decision.answerable is True
    assert decision.reason == "semantic_match"


def test_semantic_gate_refuses_off_topic_despite_shared_words() -> None:
    question = "What pressure should my bike tyres have?"
    decision = heuristic_answerability(
        question, _PUMP, semantic=SemanticGateInput(top_similarity=0.41, min_similarity=0.6)
    )
    assert decision.answerable is False
    assert decision.reason == "low_similarity"


def test_inventory_question_passes_the_semantic_gate_too() -> None:
    decision = heuristic_answerability(
        "What's in my documents?",
        _PUMP,
        semantic=SemanticGateInput(top_similarity=0.2, min_similarity=0.6),
    )
    assert decision.reason == "scoped_inventory"


def test_strong_rerank_score_passes_when_similarity_is_low() -> None:
    gate = SemanticGateInput(
        top_similarity=0.40, min_similarity=0.55, top_rerank_score=2.0, min_rerank_score=-5.0
    )
    decision = heuristic_answerability("pump pressure limit", _PUMP, semantic=gate)
    assert decision.reason == "semantic_match"


def test_both_signals_low_is_refused() -> None:
    gate = SemanticGateInput(
        top_similarity=0.40, min_similarity=0.55, top_rerank_score=-11.0, min_rerank_score=-5.0
    )
    decision = heuristic_answerability("bake banana bread", _PUMP, semantic=gate)
    assert decision.reason == "low_similarity"
