"""What the assistant can do: read the schemas and the crosswalk, run the matcher,
check a pair, and add suggestions. It cannot accept or reject anything; that stays
with the person reviewing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from schematerial.crosswalk import AGENT, PREDICATES, Refused
from schematerial.matching.text import Weights, name_words, words
from schematerial.model import Field, Schema, Type
from schematerial.project import Project
from schematerial.sources import PAIRS


@dataclass
class Context:
    project: Project
    pair_key: str
    author_id: str  # e.g. urn:schematerial:assistant:gpt-6.2-sol
    author_label: str

    @property
    def pair(self):
        return PAIRS[self.pair_key]

    @property
    def matcher(self):
        return self.project.matcher(self.pair_key)

    @property
    def crosswalk(self):
        return self.project.crosswalk(self.pair_key)

    def side(self, name: str) -> Schema:
        if name not in ("source", "target"):
            raise ValueError("schema must be 'source' or 'target'")
        return self.matcher.source if name == "source" else self.matcher.target


def _short(text: str, limit: int = 240) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _type_summary(item: Type) -> dict[str, Any]:
    return {
        "id": item.id,
        "label": item.label,
        "parents": list(item.parents),
        "description": _short(item.description, 160),
        "fields": len(item.fields),
    }


def _field(entry: Field) -> dict[str, Any]:
    found = {
        "id": entry.id,
        "code": entry.code,
        "label": entry.label,
        "data_type": entry.data_type,
        "description": _short(entry.description, 160),
    }
    for key in ("units", "object_code", "vocabulary_code"):
        if getattr(entry, key):
            found[key] = getattr(entry, key)
    if entry.multivalued:
        found["list"] = True
    if entry.mandatory:
        found["required"] = True
    if entry.iris:
        found["iris"] = list(entry.iris)
    if entry.previous:
        found["replaces"] = list(entry.previous)
    return found


# --- the tools ------------------------------------------------------------------------


def list_types(context: Context, schema: str, query: str = "", limit: int = 40) -> dict:
    side = context.side(schema)
    items = list(side.types)
    if query:
        wanted = name_words(query) | set(words(query))
        weights = Weights(
            name_words(item.label, item.code) | set(words(item.description)) for item in items
        )
        scored = [
            (
                weights.overlap(
                    wanted,
                    name_words(item.label, item.code, *item.synonyms)
                    | set(words(item.description)),
                ),
                item,
            )
            for item in items
        ]
        items = [item for score, item in sorted(scored, key=lambda pair: -pair[0]) if score > 0]
    limit = max(1, min(int(limit), 100))
    return {
        "schema": side.title,
        "total": len(items),
        "types": [_type_summary(item) for item in items[:limit]],
    }


def get_type(context: Context, schema: str, type_id: str) -> dict:
    side = context.side(schema)
    item = side.type(type_id) or side.type(type_id.split(":", 1)[-1])
    if item is None:
        return {"error": f"{type_id} is not a type in {side.title}"}
    found = _type_summary(item)
    found["description"] = item.description
    if item.synonyms:
        found["synonyms"] = list(item.synonyms)
    if item.iris:
        found["iris"] = list(item.iris)
    if item.previous:
        found["replaces"] = list(item.previous)
    if item.uri:
        found["uri"] = item.uri
    found["children"] = [child.id for child in side.children(item.code)][:30]
    found["field_list"] = [_field(entry) for entry in item.fields]
    return found


def matcher_candidates(context: Context, source_type: str, target_type: str = "") -> dict:
    """Type candidates, or field candidates when target_type is given (or the target
    is an ontology)."""
    matcher, crosswalk = context.matcher, context.crosswalk
    item = matcher.source.type(source_type) or matcher.source.type(source_type.split(":", 1)[-1])
    if item is None:
        return {"error": f"{source_type} is not a type in {matcher.source.title}"}
    result: dict[str, Any] = {"source_type": item.id}
    if not target_type:
        result["type_candidates"] = [
            _candidate(c.payload()) for c in matcher.type_candidates(item.code, crosswalk)
        ]
    if target_type or matcher.to_ontology:
        target = None
        if target_type:
            target = matcher.target.type(target_type) or matcher.target.type(
                target_type.split(":", 1)[-1]
            )
            if target is None:
                return {"error": f"{target_type} is not a type in {matcher.target.title}"}
        if target is not None or matcher.to_ontology:
            rows = matcher.field_rows(
                item.code, crosswalk, target.code if target else None, limit=2
            )
            result["field_candidates"] = [
                {
                    "field": row["source"].id,
                    "candidates": [_candidate(c.payload()) for c in row["candidates"]],
                    "ruled_out": [f"{r.object_id}: {r.reason}" for r in row["ruled"][:3]],
                }
                for row in rows
            ]
    return result


def _candidate(payload: dict) -> dict:
    keep = ("object_id", "object_label", "score", "evidence", "review", "conversion")
    return {key: payload[key] for key in keep if payload.get(key)}


def check_mapping(context: Context, subject_id: str, object_id: str) -> dict:
    return context.matcher.check(subject_id, object_id, context.crosswalk)


def list_mappings(context: Context, subject_id: str = "", status: str = "") -> dict:
    rows = context.crosswalk.rows(subject_id or None)
    if status:
        rows = [row for row in rows if row["status"] == status]
    keep = (
        "subject_id",
        "predicate_id",
        "object_id",
        "object_label",
        "status",
        "mapping_justification",
        "comment",
    )
    return {
        "total": len(rows),
        "counts": context.crosswalk.counts(),
        "mappings": [{key: row[key] for key in keep if row.get(key)} for row in rows[:60]],
    }


def suggest_mapping(
    context: Context,
    subject_id: str,
    predicate: str,
    object_id: str,
    reason: str,
    confidence: float,
) -> dict:
    matcher, crosswalk = context.matcher, context.crosswalk
    subject = matcher.source.element(subject_id)
    target = matcher.target.element(object_id)
    if subject is None:
        return {"error": f"{subject_id} is not in {matcher.source.title}; use exact ids"}
    if target is None:
        return {"error": f"{object_id} is not in {matcher.target.title}; use exact ids"}
    if predicate not in PREDICATES:
        return {"error": f"predicate must be one of {', '.join(PREDICATES)}"}
    if isinstance(subject, Type) != isinstance(target, Type) and not matcher.to_ontology:
        return {"error": "map types to types and fields to fields"}
    check = matcher.check(subject.id, target.id, crosswalk)
    if check.get("ruled_out"):
        return {
            "error": "the structural check rules this out: " + check.get("reason", ""),
            "check": check,
        }
    try:
        row = crosswalk.suggest(
            subject_id=subject.id,
            subject_label=subject.label,
            predicate=predicate,
            object_id=target.id,
            object_label=target.label,
            justification=AGENT,
            author_id=context.author_id,
            author_label=context.author_label,
            comment=reason,
            confidence=max(0.0, min(1.0, float(confidence))),
        )
    except Refused as error:
        return {"error": str(error)}
    context.project.changed(context.pair_key)
    return {
        "saved": True,
        "status": row["status"],
        "note": "Added as a suggestion. The reviewer decides in the review table.",
        "check": _candidate(check) if "error" not in check else check,
    }


# --- the schema the model sees -------------------------------------------------------

SCHEMA_ARG = {
    "type": "string",
    "enum": ["source", "target"],
    "description": "source or target side of the current mapping direction",
}
SPECS: list[dict[str, Any]] = [
    {
        "name": "list_types",
        "description": "List or search the types of one side. With a "
        "query, types are ranked by word overlap with names and descriptions.",
        "parameters": {
            "type": "object",
            "properties": {
                "schema": SCHEMA_ARG,
                "query": {"type": "string"},
                "limit": {"type": "integer", "description": "1 to 100"},
            },
            "required": ["schema", "query", "limit"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_type",
        "description": "Everything about one type: description, parents, "
        "children, IRIs, the types it replaces, and all fields with data type, units, "
        "cardinality and references.",
        "parameters": {
            "type": "object",
            "properties": {"schema": SCHEMA_ARG, "type_id": {"type": "string"}},
            "required": ["schema", "type_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "matcher_candidates",
        "description": "Run schematerial's lexical and structural "
        "matcher. Without target_type: candidate target types for a source type. With "
        "target_type (or when the target is an ontology): candidates for each field.",
        "parameters": {
            "type": "object",
            "properties": {
                "source_type": {"type": "string"},
                "target_type": {"type": "string", "description": "empty string for none"},
            },
            "required": ["source_type", "target_type"],
            "additionalProperties": False,
        },
    },
    {
        "name": "check_mapping",
        "description": "Run the structural and lexical checks on one "
        "subject and object: data types, units, list vs single value, qualifiers, hierarchy. "
        "Says whether the pair is ruled out.",
        "parameters": {
            "type": "object",
            "properties": {"subject_id": {"type": "string"}, "object_id": {"type": "string"}},
            "required": ["subject_id", "object_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_mappings",
        "description": "Mappings already in the crosswalk, with their "
        "status (suggested, accepted, rejected). Filter by subject id (a type id also returns "
        "its fields) and status; empty strings for no filter.",
        "parameters": {
            "type": "object",
            "properties": {
                "subject_id": {"type": "string"},
                "status": {"type": "string", "enum": ["", "suggested", "accepted", "rejected"]},
            },
            "required": ["subject_id", "status"],
            "additionalProperties": False,
        },
    },
    {
        "name": "suggest_mapping",
        "description": "Add one mapping as a suggestion for the "
        "reviewer. It is checked first and refused if the structure rules it out or a reviewer "
        "already decided on this pair. Use exact ids from the other tools.",
        "parameters": {
            "type": "object",
            "properties": {
                "subject_id": {"type": "string"},
                "predicate": {"type": "string", "enum": list(PREDICATES)},
                "object_id": {"type": "string"},
                "reason": {
                    "type": "string",
                    "description": "one or two sentences for the reviewer",
                },
                "confidence": {"type": "number", "description": "0 to 1"},
            },
            "required": ["subject_id", "predicate", "object_id", "reason", "confidence"],
            "additionalProperties": False,
        },
    },
]
TOOLS: list[dict[str, Any]] = [{"type": "function", "strict": True, **spec} for spec in SPECS]
HANDLERS: dict[str, Callable[..., dict]] = {
    "list_types": list_types,
    "get_type": get_type,
    "matcher_candidates": matcher_candidates,
    "check_mapping": check_mapping,
    "list_mappings": list_mappings,
    "suggest_mapping": suggest_mapping,
}


def run(context: Context, name: str, arguments: str) -> dict:
    handler = HANDLERS.get(name)
    if handler is None:
        return {"error": f"unknown tool {name}"}
    try:
        values = json.loads(arguments or "{}")
        if not isinstance(values, dict):
            raise ValueError("arguments must be an object")
        return handler(context, **values)
    except (TypeError, ValueError, KeyError) as error:
        return {"error": f"{type(error).__name__}: {error}"}
