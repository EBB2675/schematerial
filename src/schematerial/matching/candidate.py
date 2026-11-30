from __future__ import annotations

from dataclasses import asdict, dataclass, field

DECLARED = "semapv:BackgroundKnowledgeBasedMatching"
LEXICAL = "semapv:LexicalMatching"
COMPOSITE = "semapv:CompositeMatching"


@dataclass
class Candidate:
    """One proposed correspondence, with the reasons for and against it."""

    subject_id: str
    object_id: str
    object_label: str
    score: float
    evidence: list[str] = field(default_factory=list)  # what speaks for it
    review: list[str] = field(default_factory=list)  # what a reviewer has to check
    declared: bool = False  # the source schema itself states the link
    structural: bool = False  # structure (types, units, fields, hierarchy) supports it
    conversion: dict[str, str] | None = None  # unit conversion, e.g. {"from": "MPa", "to": "Pa"}

    @property
    def justification(self) -> str:
        if self.declared:
            return DECLARED
        return COMPOSITE if self.structural else LEXICAL

    def payload(self) -> dict:
        return {**asdict(self), "score": round(self.score, 3), "justification": self.justification}


@dataclass
class Ruled:
    """A target considered and ruled out, with why."""

    object_id: str
    object_label: str
    reason: str

    def payload(self) -> dict:
        return asdict(self)
