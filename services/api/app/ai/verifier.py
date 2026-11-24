"""Deterministic post-generation numeric fidelity checker (§8.3).

Every percentage the LLM writes next to a probability keyword must be traceable to a
number in the evidence pack (or tool results). Untraceable figures are violations.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import get_logger

log = get_logger(__name__)

PCT_RE = re.compile(r"(?<![\w.])([+-]?\d{1,3}(?:\.\d+)?)\s?%")
KEYWORD_RE = re.compile(
    r"\b(probabilit(?:y|ies)|chance|chances|likelihood|likely|odds|EV|expected value|"
    r"implied|win rate|hit rate)\b",
    re.IGNORECASE,
)
TOLERANCE_PP = 0.2  # percentage points
CONTEXT_CHARS = 80


@dataclass(frozen=True)
class Violation:
    token: str
    value: float
    context: str


@dataclass
class VerificationResult:
    violations: list[Violation] = field(default_factory=list)
    checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.violations

    def notice(self) -> str:
        figs = ", ".join(v.token for v in self.violations)
        return (
            f"Automated verification: {len(self.violations)} probability figure(s) ({figs}) "
            "could not be matched to the engine's evidence pack and should be disregarded."
        )


def _walk_numbers(obj: Any, out: set[float], key: str = "") -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        v = float(obj)
        out.add(round(v, 6))
        if -1.0 <= v <= 1.0:  # fractions → percentage points; complements for probabilities
            out.add(round(v * 100, 6))
            out.add(round(100 - v * 100, 6))
        return
    if isinstance(obj, str):
        # Engine-authored text (e.g. conflicting_signals: "model 33.4% vs market 22.8%
        # (+10.6%)") is deterministic output, so the percentages it states are traceable.
        for m in PCT_RE.finditer(obj):
            out.add(round(abs(float(m.group(1))), 6))
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk_numbers(v, out, str(k))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _walk_numbers(v, out, key)


def allowed_numbers(*sources: Any) -> set[float]:
    out: set[float] = set()
    for s in sources:
        _walk_numbers(s, out)
    return out


def _matches(x: float, token: str, allowed: Iterable[float]) -> bool:
    decimals = len(token.split(".")[1].rstrip("%").strip()) if "." in token else 0
    return any(abs(x - a) <= TOLERANCE_PP or round(a, decimals) == x for a in allowed)


def verify_text(text: str, *sources: Any) -> VerificationResult:
    allowed = allowed_numbers(*sources)
    res = VerificationResult()
    for m in PCT_RE.finditer(text):
        lo, hi = max(0, m.start() - CONTEXT_CHARS), min(len(text), m.end() + CONTEXT_CHARS)
        ctx = text[lo:hi]
        # Restrict context to the containing sentence.
        sent_lo = max(ctx.rfind(".", 0, m.start() - lo) + 1, 0)
        sentence = ctx[sent_lo:]
        if not KEYWORD_RE.search(sentence):
            continue
        res.checked += 1
        value = float(m.group(1))
        if not _matches(abs(value), m.group(1), allowed):
            res.violations.append(Violation(m.group(0), value, ctx.strip()))
    if res.violations:
        log.warning(
            "guardrail_violation",
            count=len(res.violations),
            tokens=[v.token for v in res.violations],
        )
    return res


def explanation_text(expl: dict[str, Any]) -> str:
    parts: list[str] = [str(expl.get("executive_summary", ""))]
    for k in (
        "supporting_drivers",
        "conflicting_signals",
        "data_limitations",
        "invalidation_triggers",
    ):
        parts += [str(x) for x in expl.get(k, [])]
    return "\n".join(parts)
