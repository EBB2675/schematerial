"""The lexical and structural matcher, for one mapping direction.

It never writes to the crosswalk. It reads accepted rows from it, because a
type's accepted mapping tells where its subtypes should sit in an ontology.
"""

from __future__ import annotations

import threading
from functools import cache

from schematerial.crosswalk import Crosswalk
from schematerial.matching import fields as field_matching
from schematerial.matching import objects, ontology
from schematerial.matching.candidate import Candidate, Ruled
from schematerial.model import Field, Schema, Type
from schematerial.sources import Pair, schema


@cache
def _ontology_index(key: str) -> ontology.Index:
    return ontology.Index(schema(key))


class Matcher:
    def __init__(self, pair: Pair):
        self.pair = pair
        self.source: Schema = schema(pair.source)
        self.target: Schema = schema(pair.target)
        self.to_ontology = not self.target.has_fields
        self._lock = threading.Lock()
        self._best: dict[str, dict | None] = {}
        self._weights = None if self.to_ontology else objects.type_weights(self.target)

    @property
    def index(self) -> ontology.Index:
        return _ontology_index(self.target.key)

    def forget(self) -> None:
        """Drop cached results after the crosswalk changed."""
        with self._lock:
            self._best.clear()

    # --- types -------------------------------------------------------------------

    def parent_targets(self, item: Type, crosswalk: Crosswalk) -> list[ontology.Anchor]:
        """Nearest sound superclass anchors; approximate mappings are not equivalence."""
        for code in self.source.ancestors(item.code):
            parent = self.source.type(code)
            if parent is None:
                continue
            found = [
                ontology.Anchor(row["object_id"], f"reviewed {row['predicate_id']}")
                for row in crosswalk.accepted_mappings(parent.id)
                if row["predicate_id"] in {"skos:exactMatch", "skos:broadMatch"}
            ] or [
                ontology.Anchor(identifier, "declared parent IRI")
                for identifier in ontology.declared_targets(parent, self.index)
            ]
            if found:
                return found
        return []

    def type_candidates(self, code: str, crosswalk: Crosswalk, limit: int = 5) -> list[Candidate]:
        item = self._type(code)
        if self.to_ontology:
            return ontology.candidates(
                item, self.index, self.parent_targets(item, crosswalk), limit=limit
            )
        return objects.candidates(item, self.source, self.target, self._weights, limit=limit)

    def best(self, code: str, crosswalk: Crosswalk) -> dict | None:
        with self._lock:
            if code in self._best:
                return self._best[code]
        found = self.type_candidates(code, crosswalk, limit=1)
        result = found[0].payload() if found else None
        with self._lock:
            self._best[code] = result
        return result

    # --- fields ------------------------------------------------------------------

    def field_rows(
        self, code: str, crosswalk: Crosswalk, target_code: str | None = None, limit: int = 3
    ) -> list[dict]:
        item = self._type(code)
        if self.to_ontology:
            # No hierarchy check for fields: a property of a process is not a kind of process.
            return [
                {
                    "source": entry,
                    "ruled": [],
                    "candidates": ontology.candidates(entry, self.index, None, limit=limit),
                }
                for entry in item.fields
            ]
        if target_code is None:
            raise ValueError("choose the target type to compare fields with")
        target = self.target.type(target_code)
        if target is None:
            raise KeyError(f"{target_code} is not a type in {self.target.title}")
        return field_matching.match(list(item.fields), list(target.fields), limit=limit)

    # --- checking any pair ----------------------------------------------------------

    def check(self, subject_id: str, object_id: str, crosswalk: Crosswalk) -> dict:
        """Run the structural and lexical checks on one pair, however weak it is."""
        subject = self.source.element(subject_id)
        target = self.target.element(object_id)
        if subject is None:
            return {"error": f"{subject_id} is not in {self.source.title}"}
        if target is None:
            return {"error": f"{object_id} is not in {self.target.title}"}
        if self.to_ontology:
            parents = self.parent_targets(subject, crosswalk) if isinstance(subject, Type) else []
            found = ontology.candidates(
                subject, self.index, parents or None, limit=1, only=target.id
            )
            return found[0].payload() if found else {"error": "nothing to compare"}
        if isinstance(subject, Type) and isinstance(target, Type):
            result = objects.compare(
                subject, target, self.source, self.target, self._weights, gate=False
            )
        elif isinstance(subject, Field) and isinstance(target, Field):
            weights = field_matching.field_weights(
                list(self._owner_in(self.target, object_id).fields)
            )
            result = field_matching.compare(subject, target, weights, gate=False)
        else:
            return {"error": "map types to types and fields to fields"}
        if isinstance(result, Ruled):
            return {"ruled_out": True, **result.payload()}
        return result.payload() if result else {"error": "nothing to compare"}

    # --- helpers ---------------------------------------------------------------------

    def _type(self, code: str) -> Type:
        item = self.source.type(code)
        if item is None:
            raise KeyError(f"{code} is not a type in {self.source.title}")
        return item

    def _owner(self, field_id: str) -> Type:
        return self._owner_in(self.source, field_id)

    @staticmethod
    def _owner_in(where: Schema, field_id: str) -> Type:
        found = where.field(field_id)
        if found is None:
            raise KeyError(field_id)
        return found[0]
