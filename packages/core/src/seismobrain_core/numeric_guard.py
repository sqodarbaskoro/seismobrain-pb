"""
File: numeric_guard.py
Description: Numeric consistency guard after unit normalization (FR-GEN-07)
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-09-16
Modified: 2026-09-16
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Unit symbols are case-sensitive ("A" is amps, "a" is a word); unit words are not.
# A unit must not run into further letters, so "mm" is never read as "m".
_UNIT = (
    r"(?:mbar|kPa|MPa|Pa|kNm|Nm|N·m|mm|cm|km|mL|kV|mA|kW|MW|kHz|MHz|Hz|kg|ms|"
    r"m|g|V|A|W|L|l|s|h|°C|°F|%|"
    r"(?i:bar|psi|rpm|knots?|kts?|kn|inch(?:es)?|ft|feet|foot|"
    r"seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|"
    r"lit(?:re|er)s?))(?![A-Za-z])"
)
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_NUM_UNIT = re.compile(rf"(?P<value>{_NUMBER})(?:\s*(?P<unit>{_UNIT}))?")
_ANY_UNIT = re.compile(rf"(?<![A-Za-z])(?P<unit>{_UNIT})")
_LIST_MARKER = re.compile(r"^\s*(?:\d+[.)]|[Ss]tep\s+\d+[:.)]?)\s+")

_UNIT_ALIASES = {
    "knot": "kn",
    "knots": "kn",
    "kts": "kn",
    "kt": "kn",
    "inches": "inch",
    "feet": "ft",
    "foot": "ft",
    "second": "s",
    "seconds": "s",
    "sec": "s",
    "secs": "s",
    "minute": "min",
    "minutes": "min",
    "mins": "min",
    "hour": "h",
    "hours": "h",
    "hr": "h",
    "hrs": "h",
    "day": "days",
    "week": "weeks",
    "month": "months",
    "year": "years",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "n·m": "nm",
}


@dataclass(frozen=True, slots=True)
class NumericGuardResult:
    ok: bool
    mismatches: tuple[str, ...]


def _normalize_unit(unit: str | None) -> str:
    if not unit:
        return ""
    # Keep the case of symbols where it changes the meaning (mW vs MW).
    if unit in {"MPa", "MW", "MHz", "mL", "mA"}:
        return unit
    return _UNIT_ALIASES.get(unit.lower(), unit.lower())


def extract_quantities(text: str) -> set[tuple[float, str]]:
    return {
        (float(m.group("value").replace(",", "")), _normalize_unit(m.group("unit")))
        for m in _NUM_UNIT.finditer(text)
    }


def check_numeric_consistency(sentence: str, evidence: str) -> NumericGuardResult:
    """Numbers/units in sentence must appear in evidence after normalization.

    A bare evidence number also matches a unit named elsewhere in the evidence, as
    in a table headed "Torque (Nm)"."""
    sent_q = extract_quantities(_LIST_MARKER.sub("", sentence))
    if not sent_q:
        return NumericGuardResult(ok=True, mismatches=())
    evid_q = extract_quantities(evidence)
    values = {value for value, _ in evid_q}
    units = {_normalize_unit(m.group("unit")) for m in _ANY_UNIT.finditer(evidence)}
    mismatches = [
        f"{value} {unit}".strip()
        for value, unit in sorted(sent_q)
        if not (
            (value in values and not unit)
            or (value, unit) in evid_q
            or ((value, "") in evid_q and unit in units)
        )
    ]
    return NumericGuardResult(ok=not mismatches, mismatches=tuple(mismatches))
