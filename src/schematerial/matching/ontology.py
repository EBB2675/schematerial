"""Compare bam-masterdata types and fields with ontology classes (PMDco).

Lexical: names against labels and synonyms, descriptions against definitions.
Declared: an IRI the bam element itself carries. Structural: the class
hierarchy, checked against what the parent type is already mapped to.
"""

from __future__ import annotations

from dataclasses import dataclass

from schematerial.matching.candidate import Candidate
from schematerial.matching.text import Weights, name_words, normalized, words
from schematerial.model import Field, Schema, Type

GATE = 0.3


@dataclass(frozen=True)
class Anchor:
    id: str
    evidence: str


class Index:
    """The ontology's classes, prepared for repeated lookups."""

    def __init__(self, ontology: Schema):
        self.ontology = ontology
        # Label and each synonym separately: a German synonym must not dilute the English label.
        self.alternatives = {
            item.id: [found for text in (item.label, *item.synonyms) if (found := name_words(text))]
            for item in ontology.types
        }
        self.names = {item.id: set().union(*self.alternatives[item.id]) for item in ontology.types}
        self.exact = {}
        for item in ontology.types:
            for text in (item.label, *item.synonyms):
                self.exact.setdefault(normalized(text), []).append(item.id)
        self.definitions = {item.id: set(words(item.description)) for item in ontology.types}
        self.by_uri = {item.uri: item for item in ontology.types if item.uri}
        self.weights = Weights(
            self.names[item.id] | self.definitions[item.id] for item in ontology.types
        )

    def name_overlap(self, names: set[str], identifier: str) -> float:
        return max(
            (
                self.weights.overlap(names, alternative)
                for alternative in self.alternatives[identifier]
            ),
            default=0.0,
        )

    def under(self, identifier: str, ancestor: str) -> bool:
        return identifier == ancestor or ancestor in self.ontology.ancestors(identifier)


def _label(element: Type | Field) -> str:
    code = element.code.rsplit(".", 1)[-1]
    return element.label or code


def candidates(
    element: Type | Field,
    index: Index,
    parent_targets: list[str] | list[Anchor] | None = None,
    limit: int = 5,
    only: str | None = None,
) -> list[Candidate]:
    """Best ontology classes for one type or field.

    parent_targets: classes the element's parent type is mapped to (accepted, or
    declared by the parent's IRIs). A candidate below one of them fits the
    hierarchy; a candidate elsewhere is flagged.
    """
    anchors = [
        parent if isinstance(parent, Anchor) else Anchor(parent, "parent mapping")
        for parent in parent_targets or []
    ]
    parent_ids = [anchor.id for anchor in anchors]
    names = name_words(element.code.rsplit(".", 1)[-1].lstrip("$"), element.label)
    description = set(words(element.description))
    declared_ids = {found.id for iri in element.iris if (found := index.by_uri.get(iri))}
    exact_ids = set(index.exact.get(normalized(_label(element)), []))
    results = []
    for item in index.ontology.types:
        if only is not None and item.id != only:
            continue
        declared = item.id in declared_ids
        exact = item.id in exact_ids
        name = index.name_overlap(names, item.id)
        definition = index.weights.overlap(description, index.definitions[item.id])
        if only is None and not (declared or exact) and max(name, definition * 0.8) < GATE:
            continue
        candidate = Candidate(element.id, item.id, item.label, 0.0, declared=declared)
        if declared:
            candidate.evidence.append(f"{element.code} declares this IRI itself")
        if exact:
            candidate.evidence.append("the name equals the label or a synonym")
        shared = sorted(names & index.names[item.id])
        if shared and not exact:
            candidate.evidence.append(f"name shares: {', '.join(shared)} ({name:.2f})")
        if definition >= 0.1:
            candidate.evidence.append(f"description and definition overlap ({definition:.2f})")
        fits = False
        for anchor in anchors:
            parent = anchor.id
            if index.under(item.id, parent) and item.id != parent:
                fits = True
                candidate.structural = True
                candidate.evidence.append(
                    f"sits below {parent}, where the parent type maps ({anchor.evidence})"
                )
                break
        if parent_targets and not fits:
            if item.id in parent_ids:
                candidate.review.append(
                    "the parent type already maps to this class: is this "
                    "type the same, or a narrower kind?"
                )
            else:
                candidate.review.append(
                    "not below the class the parent type maps to ("
                    + ", ".join(f"{a.id}; {a.evidence}" for a in anchors)
                    + ")"
                )
        if not item.description:
            candidate.review.append("the class has no definition to compare with")
        candidate.score = 3 * declared + 2 * exact + name + 0.8 * definition + 0.5 * fits
        results.append(candidate)
    results.sort(key=lambda item: (-item.score, item.object_id))
    found = results[:limit]
    if len(found) > 1 and abs(found[0].score - found[1].score) < 1e-9:
        found[0].review.append("tied with the next candidate")
    return found


def declared_targets(element: Type | Field, index: Index) -> list[str]:
    return [found.id for iri in element.iris if (found := index.by_uri.get(iri))]
