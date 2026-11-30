"""Compare whole types between bam-masterdata versions.

Lexical: code, name and description. Structural: how many fields find a
counterpart, and whether the parent types correspond as well.
"""

from __future__ import annotations

from schematerial.matching import fields as field_matching
from schematerial.matching.candidate import Candidate
from schematerial.matching.text import Weights, name_words, words
from schematerial.model import Schema, Type

GATE = 0.25


def _names(item: Type) -> set[str]:
    return name_words(item.code.rsplit(".", 1)[-1], item.label)


def type_weights(schema: Schema) -> Weights:
    return Weights(_names(item) | set(words(item.description)) for item in schema.types)


def field_overlap(source: Type, target: Type) -> tuple[float, int]:
    """Share of the target's fields that a source field declares, or shares a code with."""
    if not target.fields:
        return 0.0, 0
    codes = {entry.code.casefold() for entry in source.fields}
    found = sum(
        1
        for entry in target.fields
        if entry.code.casefold() in codes
        or any(previous.casefold() in codes for previous in entry.previous)
    )
    return found / len(target.fields), found


def corresponds(source_code: str, target: Type) -> bool:
    return source_code in target.previous or source_code.casefold() == target.code.casefold()


def compare(
    source: Type,
    target: Type,
    source_schema: Schema,
    target_schema: Schema,
    weights: Weights,
    gate: bool = True,
) -> Candidate | None:
    declared = source.code in target.previous
    shared_iris = sorted(set(source.iris) & set(target.iris))
    same_code = source.code.casefold() == target.code.casefold()
    name = weights.overlap(_names(source), _names(target))
    description = weights.overlap(set(words(source.description)), set(words(target.description)))
    share, count = field_overlap(source, target)
    if gate and not (declared or shared_iris or same_code) and max(name, description, share) < GATE:
        return None

    candidate = Candidate(source.id, target.id, target.label, 0.0, declared=declared)
    if declared:
        candidate.evidence.append(f"{target.code} declares it replaces {source.code}")
    if shared_iris:
        candidate.evidence.append("both point to " + ", ".join(shared_iris))
    if same_code:
        candidate.evidence.append("same code")
    shared = sorted(_names(source) & _names(target))
    if shared:
        candidate.evidence.append(f"names share: {', '.join(shared)} ({name:.2f})")
    if description >= 0.1:
        candidate.evidence.append(f"descriptions overlap ({description:.2f})")
    if count:
        candidate.structural = True
        candidate.evidence.append(
            f"{count} of {len(target.fields)} target fields have a counterpart in the source"
        )

    source_parent = source.parents[0] if source.parents else None
    target_parent = target.parents[0] if target.parents else None
    parent_fits = False
    if source_parent and target_parent:
        parent = target_schema.type(target_parent)
        if parent is not None and corresponds(source_parent, parent):
            parent_fits = True
            candidate.structural = True
            candidate.evidence.append(f"parents correspond too ({source_parent} → {target_parent})")
        elif not declared:
            candidate.review.append(f"parents differ: {source_parent} vs {target_parent}")

    if declared and len(target.previous) > 1:
        candidate.review.append("the target replaces several types: " + ", ".join(target.previous))
    candidate.score = (
        3 * declared
        + 3 * bool(shared_iris)
        + 1.5 * same_code
        + name
        + 0.5 * description
        + share
        + 0.5 * parent_fits
    )
    return candidate


def candidates(
    source: Type, source_schema: Schema, target_schema: Schema, weights: Weights, limit: int = 5
) -> list[Candidate]:
    found = [
        result
        for target in target_schema.types
        if (result := compare(source, target, source_schema, target_schema, weights))
    ]
    found.sort(key=lambda item: (-item.score, item.object_id))
    found = found[:limit]
    # How well do the fields fit? Only for the shortlist; it is the costly part.
    for candidate in found[:3]:
        target = target_schema.type(candidate.object_id)
        rows = field_matching.match(list(source.fields), list(target.fields), limit=1)
        matched = sum(1 for row in rows if row["candidates"])
        if source.fields:
            candidate.evidence.append(
                f"{matched} of {len(source.fields)} source fields find a candidate"
            )
    if len(found) > 1 and abs(found[0].score - found[1].score) < 1e-9:
        found[0].review.append("tied with the next candidate")
    return found
