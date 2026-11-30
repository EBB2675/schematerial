"""The shapes everything else works on: schemas, their types and the types' fields.

A schema is one side of a mapping: bam-masterdata v0, bam-masterdata v1 or PMDco.
Every type and field has a CURIE, used as subject_id or object_id in SSSOM.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    """A property of a type (bam-masterdata property assignment)."""

    id: str  # CURIE, e.g. bamv1:SAMPLE/$NAME
    code: str  # the code inside its type, e.g. $NAME
    label: str
    description: str = ""
    data_type: str = ""  # openBIS data type: VARCHAR, REAL, OBJECT, ...
    units: str | None = None
    multivalued: bool = False
    mandatory: bool = False
    object_code: str | None = None  # target type of an OBJECT field
    vocabulary_code: str | None = None
    iris: tuple[str, ...] = ()
    previous: tuple[str, ...] = ()  # codes in the previous version this field replaces


@dataclass(frozen=True)
class Type:
    """An object type (bam-masterdata) or a class (PMDco)."""

    id: str  # CURIE, e.g. bamv0:SAMPLE or pmdco:PMD_0000933
    code: str
    label: str
    description: str = ""
    parents: tuple[str, ...] = ()  # codes of direct parent types or superclasses
    fields: tuple[Field, ...] = ()
    iris: tuple[str, ...] = ()  # ontology IRIs the source itself declares
    synonyms: tuple[str, ...] = ()
    previous: tuple[str, ...] = ()  # codes in the previous version this type replaces
    uri: str | None = None  # full IRI, for ontology terms


@dataclass(frozen=True)
class Schema:
    key: str  # bam-v0, bam-v1, pmdco
    title: str
    prefix: str  # CURIE prefix for its ids
    base: str  # what the prefix expands to
    version: str  # goes into subject_source_version / object_source_version
    source: str  # where it comes from, for SSSOM subject_source / object_source
    types: tuple[Type, ...]
    has_fields: bool = True

    def type(self, code_or_id: str) -> Type | None:
        return self._index().get(code_or_id)

    def field(self, identifier: str) -> tuple[Type, Field] | None:
        """Find a field by CURIE."""
        return self._fields().get(identifier)

    def element(self, identifier: str) -> Type | Field | None:
        found = self.type(identifier)
        if found is not None:
            return found
        pair = self.field(identifier)
        return pair[1] if pair else None

    def children(self, code: str) -> list[Type]:
        return [item for item in self.types if code in item.parents]

    def ancestors(self, code: str) -> list[str]:
        """Codes of every ancestor, nearest first."""
        seen: list[str] = []
        queue = list(self.type(code).parents) if self.type(code) else []
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.append(current)
            parent = self.type(current)
            if parent is not None:
                queue.extend(parent.parents)
        return seen

    def _index(self) -> dict[str, Type]:
        cached = self.__dict__.get("_type_index")
        if cached is None:
            cached = {}
            for item in self.types:
                cached[item.code] = item
                cached[item.id] = item
            object.__setattr__(self, "_type_index", cached)
        return cached

    def _fields(self) -> dict[str, tuple[Type, Field]]:
        cached = self.__dict__.get("_field_index")
        if cached is None:
            cached = {entry.id: (item, entry) for item in self.types for entry in item.fields}
            object.__setattr__(self, "_field_index", cached)
        return cached
