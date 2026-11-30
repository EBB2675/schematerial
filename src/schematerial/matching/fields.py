"""Compare two fields: what their names share, and whether their structure fits.

Structure means data type, units, single value vs list, required or not,
qualifiers such as minimum/maximum, and what an OBJECT field points to.
"""

from __future__ import annotations

from functools import cache

from schematerial.matching.candidate import Candidate, Ruled
from schematerial.matching.text import Weights, name_words, words
from schematerial.model import Field

GROUPS = {
    "VARCHAR": "text",
    "MULTILINE_VARCHAR": "text",
    "HYPERLINK": "text",
    "XML": "text",
    "INTEGER": "number",
    "REAL": "number",
    "DATE": "time",
    "TIMESTAMP": "time",
    "BOOLEAN": "boolean",
    "OBJECT": "object",
    "CONTROLLEDVOCABULARY": "vocabulary",
    "JSON": "json",
}
# Values from the same set mean different things: a minimum is not a maximum.
QUALIFIERS = (
    frozenset({"initial", "final"}),
    frozenset({"minimum", "maximum", "min", "max", "mean", "median", "average"}),
    frozenset({"start", "end"}),
    frozenset({"nominal", "actual", "measured"}),
    frozenset({"engineering", "true"}),
    frozenset({"inner", "outer"}),
    frozenset({"upper", "lower"}),
    frozenset({"width", "height", "length", "depth", "thickness", "diameter"}),
)
UNIT_ALIASES = {"celsius": "degC", "%": "percent", "pixels": "pixel", "days": "day"}
GATE = 0.25


@cache
def _units():
    from pint import UnitRegistry

    return UnitRegistry()


def _unit(value: str) -> str:
    return UNIT_ALIASES.get(value.strip(), value.strip())


def unit_check(source: str, target: str) -> tuple[str, str | None]:
    """('same' | 'convertible' | 'incompatible' | 'unknown', detail)."""
    from pint.errors import DimensionalityError, PintError

    left, right = _unit(source), _unit(target)
    if left == right:
        return "same", None
    registry = _units()
    try:
        registry.Quantity(1, left).to(right)
    except DimensionalityError:
        return "incompatible", f"{source} and {target} measure different quantities"
    except (PintError, ValueError, TypeError, AttributeError):
        return "unknown", f"could not interpret the units {source!r} / {target!r}"
    return "convertible", None


def convert(value: float, source: str, target: str) -> float:
    return _units().Quantity(value, _unit(source)).to(_unit(target)).magnitude


def qualifiers(entry: Field, group: frozenset[str]) -> set[str]:
    """Qualifiers in the name; the description only counts for the first three groups,
    because words like 'true' or 'length' appear in descriptions for other reasons."""
    found = name_words(entry.code, entry.label) & group
    if not found and group in QUALIFIERS[:3]:
        found = set(words(entry.description)) & group
    return found


def compare(
    source: Field, target: Field, weights: Weights, gate: bool = True
) -> Candidate | Ruled | None:
    """None when there is too little in common to be worth showing (unless gate=False)."""
    declared = source.code in target.previous
    shared_iris = sorted(set(source.iris) & set(target.iris))
    same_code = source.code.casefold() == target.code.casefold()
    source_name, target_name = (
        name_words(source.code, source.label),
        name_words(target.code, target.label),
    )
    name = weights.overlap(source_name, target_name)
    description = weights.overlap(set(words(source.description)), set(words(target.description)))
    if gate and not (declared or shared_iris or same_code) and max(name, description) < GATE:
        return None

    candidate = Candidate(source.id, target.id, target.label, 0.0, declared=declared)
    if declared:
        candidate.evidence.append(f"the target declares it replaces {source.code}")
    if shared_iris:
        candidate.evidence.append("both point to " + ", ".join(shared_iris))
    if same_code:
        candidate.evidence.append("same code")
    shared = sorted(source_name & target_name)
    if shared:
        candidate.evidence.append(f"names share: {', '.join(shared)} ({name:.2f})")
    if description >= 0.1:
        candidate.evidence.append(f"descriptions overlap ({description:.2f})")

    def rule_out(reason: str) -> Ruled | None:
        if declared or shared_iris:  # the source says so: keep it, but flag the problem
            candidate.review.append(reason)
            return None
        return Ruled(target.id, target.label, reason)

    left, right = (
        GROUPS.get(source.data_type, source.data_type),
        GROUPS.get(target.data_type, target.data_type),
    )
    if left != right:
        ruled = rule_out(f"data types do not fit: {source.data_type} vs {target.data_type}")
        if ruled:
            return ruled
    elif source.data_type != target.data_type:
        candidate.review.append(f"check {source.data_type} → {target.data_type}")
    else:
        candidate.structural = True
        candidate.evidence.append(f"same data type ({source.data_type})")

    for group in QUALIFIERS:
        mine, theirs = qualifiers(source, group), qualifiers(target, group)
        if mine and theirs and mine.isdisjoint(theirs):
            ruled = rule_out(
                f"different qualifiers: {', '.join(sorted(mine))} vs {', '.join(sorted(theirs))}"
            )
            if ruled:
                return ruled

    if source.units and target.units:
        verdict, detail = unit_check(source.units, target.units)
        if verdict == "incompatible":
            ruled = rule_out(detail or "units do not fit")
            if ruled:
                return ruled
        elif verdict == "unknown":
            candidate.review.append(detail or "units unclear")
        else:
            candidate.structural = True
            if verdict == "same":
                candidate.evidence.append(f"same unit ({source.units})")
            else:
                candidate.evidence.append(f"units convert: {source.units} → {target.units}")
                candidate.conversion = {"from": source.units, "to": target.units}
                if target.data_type == "INTEGER":
                    candidate.review.append("converted values may not be whole numbers")
    elif source.units or target.units:
        candidate.review.append(f"only one side has a unit ({source.units or target.units})")

    if source.multivalued != target.multivalued:
        candidate.review.append("one is a list, the other a single value")
    if target.mandatory and not source.mandatory:
        candidate.review.append("the target is required, the source is optional")
    if (source.object_code or target.object_code) and source.object_code != target.object_code:
        candidate.review.append(
            f"points to {source.object_code or 'any type'} vs "
            f"{target.object_code or 'any type'}: map those types too"
        )
    if source.vocabulary_code != target.vocabulary_code and "vocabulary" in (left, right):
        candidate.review.append("different controlled vocabularies: the terms need mapping too")

    candidate.score = (
        3 * declared
        + 3 * bool(shared_iris)
        + 1.5 * same_code
        + name
        + 0.5 * description
        + 0.25 * candidate.structural
    )
    return candidate


def field_weights(fields: list[Field]) -> Weights:
    return Weights(
        name_words(entry.code, entry.label) | set(words(entry.description)) for entry in fields
    )


def match(
    source_fields: list[Field],
    target_fields: list[Field],
    limit: int = 3,
    weights: Weights | None = None,
) -> list[dict]:
    """For each source field: its best candidates, and what was ruled out."""
    weights = weights or field_weights(target_fields)
    rows = []
    for source in source_fields:
        candidates, ruled = [], []
        for target in target_fields:
            result = compare(source, target, weights)
            if isinstance(result, Candidate):
                candidates.append(result)
            elif isinstance(result, Ruled):
                ruled.append(result)
        candidates.sort(key=lambda item: (-item.score, item.object_id))
        rows.append({"source": source, "candidates": candidates[:limit], "ruled": ruled})

    # A target that is the first choice of several source fields: flag the weaker ones.
    firsts: dict[str, list[tuple[float, str]]] = {}
    for row in rows:
        if row["candidates"]:
            best = row["candidates"][0]
            firsts.setdefault(best.object_id, []).append((best.score, row["source"].code))
    for row in rows:
        if not row["candidates"]:
            continue
        best = row["candidates"][0]
        stronger = [
            code
            for score, code in firsts[best.object_id]
            if code != row["source"].code and score >= best.score
        ]
        if stronger:
            best.review.append("fits " + ", ".join(stronger) + " at least as well")
        if len(row["candidates"]) > 1 and abs(best.score - row["candidates"][1].score) < 1e-9:
            best.review.append("tied with the next candidate")
    return rows
