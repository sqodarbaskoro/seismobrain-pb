"""
File: test_claim_checks.py
Description: Wrong numbers and contradictions must not be labelled supported
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2027-01-01
Modified: 2027-01-01
Version: 0.1.0
Copyright: © 2027 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from seismobrain_adapters.models.in_process import InProcessModelGateway
from seismobrain_core.numeric_guard import check_numeric_consistency
from seismobrain_core.sentence_tag_validation import ValidatedSentence
from seismobrain_core.sentence_verifier import verify_sentences
from seismobrain_models.backends import DeterministicBackend
from seismobrain_models.nli import NliChecker


def _label(claim: str, evidence: str, gateway: InProcessModelGateway | None = None) -> str:
    (result,) = verify_sentences(
        [ValidatedSentence(text=f"{claim} [E1]", evidence_ids=("E1",))],
        evidence_text={"E1": evidence},
        gateway=gateway or InProcessModelGateway(),
    )
    return result.label


@pytest.mark.parametrize(
    ("claim", "evidence"),
    [
        ("Casing pressure is 250 bar.", "Casing pressure is 150 bar."),
        ("Pressure is 50 bar.", "Pressure is 150 bar."),
        ("Casing pressure is 150 psi.", "Casing pressure is 150 bar."),
        ("The clearance gap is 5 mm.", "The clearance gap is 5 m."),
        ("The flange torque is 3 Nm.", "Document: m | Section: 3\nThe flange torque is 40 Nm."),
    ],
)
def test_wrong_quantity_is_unsupported(claim: str, evidence: str) -> None:
    assert _label(claim, evidence) == "unsupported"


@pytest.mark.parametrize(
    ("claim", "evidence"),
    [
        ("Torque is 95 Nm.", "| Bolt | Torque (Nm) |\n| M16 | 95 |"),
        ("1. Grease the bearings every 500 h.", "Grease the bearings every 500 hours."),
        ("Capacity is 1500 kg.", "Capacity is 1,500 kg."),
    ],
)
def test_same_quantity_written_differently_passes(claim: str, evidence: str) -> None:
    assert check_numeric_consistency(claim, evidence).ok


def test_without_the_model_a_flipped_negation_is_not_supported() -> None:
    assert _label("The pump must run dry.", "The pump must not run dry.") == "partial"


class _Records(DeterministicBackend):
    claim = ""

    def contradicts(self, claim: str, evidence: str) -> bool | None:
        self.claim = claim
        return False


def test_removing_a_tag_leaves_no_space_before_the_punctuation() -> None:
    backend = _Records()
    (result,) = verify_sentences(
        [ValidatedSentence(text="The interval is 500 hours [E1] [E2].", evidence_ids=("E1", "E2"))],
        evidence_text={"E1": "The interval is 500 hours.", "E2": "Check the oil."},
        gateway=InProcessModelGateway(backend=backend),
    )
    assert backend.claim == "The interval is 500 hours."
    assert result.text == "The interval is 500 hours [E1] [E2]."


class _Contradicts(DeterministicBackend):
    def contradicts(self, claim: str, evidence: str) -> bool | None:
        return True


def test_contradiction_from_the_backend_lowers_the_label() -> None:
    gateway = InProcessModelGateway(backend=_Contradicts())
    assert _label("The valve opens.", "The valve closes; it never opens.", gateway) == "unsupported"


# The real model is ~330 MB, so this runs only where it has been downloaded:
# SB_TEST_NLI_CACHE=data/models uv run pytest apps/models/tests/test_claim_checks.py
@pytest.mark.skipif("SB_TEST_NLI_CACHE" not in os.environ, reason="needs the NLI model")
def test_real_model_separates_contradictions_from_paraphrases() -> None:
    checker = NliChecker(cache_dir=Path(os.environ["SB_TEST_NLI_CACHE"]), offline=True)
    assert checker.load()
    contradicted = [
        ("The pump must run dry.", "The pump must not run dry."),
        ("The relief valve opens at 50 bar.", "The relief valve closes at 50 bar."),
        ("The alarm is enabled in calibration.", "The alarm is disabled in calibration."),
    ]
    faithful = [
        ("Running the pump dry is not permitted.", "The pump must not run dry."),
        ("At 50 bar the relief valve shuts.", "The relief valve closes at 50 bar."),
        ("The torque for an M16 bolt is 95 Nm.", "| M12 | 40 Nm |\n| M16 | 95 Nm |"),
    ]
    assert all(checker.contradicts(c, e) for c, e in contradicted)
    assert not any(checker.contradicts(c, e) for c, e in faithful)
    # A verbatim sentence among many, and a contradiction that needs the sentence before.
    chunk = (
        "The maintenance interval is 500 hours. Check the oil level before each start. "
        "Record all readings in the logbook. Wear eye protection when bleeding the line."
    )
    assert not checker.contradicts("The maintenance interval is 500 hours.", chunk)
    assert checker.contradicts(
        "The relief valve must be closed during operation.",
        "The relief valve is fitted on line two. It must not be closed during operation.",
    )
