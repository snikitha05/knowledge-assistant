"""Results shared by the guardrail checks."""

from dataclasses import asdict, dataclass, field


@dataclass
class CheckResult:
    name: str  # injection | toxicity | topic | pii_fishing | pii | length
    passed: bool
    reason: str = ""  # message key in prompts/guardrails.yaml when it failed (e.g. "jailbreak")
    score: float = 0.0
    detail: str = ""  # what matched (for logs only; never shown to the user)
    ms: float = 0.0


@dataclass
class GuardDecision:
    allowed: bool
    masked_question: str
    # What is searched and answered: the masked question without sentences that only carried
    # personal data (see `guard_search_without_masked_sentences`).
    search_question: str = ""
    reason: str = ""  # message key of the deciding check ("" when allowed)
    message: str = ""  # polite text for the user when blocked
    masked: dict[str, int] = field(default_factory=dict)  # entity → how many were masked
    checks: list[CheckResult] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)

    def summary(self) -> dict:
        """Small, safe summary for the answer payload and logs (no matched text)."""
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "masked": self.masked,
            "failed": [c.name for c in self.checks if not c.passed],
            "timings_ms": self.timings_ms,
        }

    def to_dict(self) -> dict:
        return asdict(self)
