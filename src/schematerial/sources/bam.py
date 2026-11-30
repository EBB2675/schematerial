"""bam-masterdata v0 and v1, read in-process through its Schema Explorer exporter.

The exporter gives each object type with all its property assignments. Two
things it leaves out are read from the type definitions directly: the parent
type and `prev_versions`, which v1 uses to name the v0 type or property it
replaces.
"""

from __future__ import annotations

from importlib.metadata import version as package_version

from schematerial.model import Field, Schema, Type

VERSIONS = ("v0", "v1")


def _previous(values: list[str] | None, version: str) -> tuple[str, ...]:
    """'CODE:v0' -> 'CODE', keeping only links into the given version."""
    found = []
    for value in values or []:
        code, _, tag = value.rpartition(":")
        if code and tag == version:
            found.append(code)
    return tuple(found)


def _text(value: object) -> str:
    return str(value).strip() if value else ""


def load(version: str) -> Schema:
    if version not in VERSIONS:
        raise ValueError(f"unknown bam-masterdata version {version!r}")
    from bam_masterdata.checker.schema_validator import get_object_types
    from bam_masterdata.metadata.entities import ObjectType
    from bam_masterdata.schema_explorer.exporter import export_schema

    exported = {node.id: node for node in export_schema(version).nodes}
    previous_version = "v0" if version == "v1" else None
    prefix = f"bam{version}"
    types = []
    for cls in get_object_types(version):
        definition = cls.defs
        node = exported.get(definition.code)
        if node is None:
            continue
        parents = []
        for base in cls.__mro__[1:]:
            if base is ObjectType:
                break
            defs = base.__dict__.get("defs")
            if defs is not None and getattr(defs, "code", None) in exported:
                parents.append(defs.code)
                break
        fields = []
        seen = set()
        for prop in node.properties:
            if prop.code in seen:  # a code assigned twice; keep the first
                continue
            seen.add(prop.code)
            data_type = getattr(prop.data_type, "value", prop.data_type)
            iris = prop.iri if isinstance(prop.iri, list) else [prop.iri] if prop.iri else []
            fields.append(
                Field(
                    id=f"{prefix}:{definition.code}/{prop.code}",
                    code=prop.code,
                    label=_text(prop.property_label) or prop.code,
                    description=_text(prop.description),
                    data_type=str(data_type or ""),
                    units=_text(prop.units) or None,
                    multivalued=bool(prop.multivalued),
                    mandatory=bool(prop.mandatory),
                    object_code=prop.object_code
                    if prop.object_code not in (None, "(ALL)")
                    else None,
                    vocabulary_code=prop.vocabulary_code or None,
                    iris=tuple(iris),
                    previous=_previous(prop.prev_versions, previous_version)
                    if previous_version
                    else (),
                )
            )
        types.append(
            Type(
                id=f"{prefix}:{definition.code}",
                code=definition.code,
                label=node.name,
                description=_text(definition.description),
                parents=tuple(parents),
                fields=tuple(fields),
                iris=tuple(definition.iri or ()),
                previous=_previous(definition.prev_versions, previous_version)
                if previous_version
                else (),
            )
        )
    release = package_version("bam-masterdata")
    return Schema(
        key=f"bam-{version}",
        title=f"bam-masterdata {version}",
        prefix=prefix,
        base=f"urn:bam-masterdata:{version}:",
        version=f"{release}/{version}",
        source="https://github.com/BAMresearch/bam-masterdata",
        types=tuple(sorted(types, key=lambda item: item.code)),
    )
