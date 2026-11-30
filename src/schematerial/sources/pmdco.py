"""PMDco 3.1.0, from the unmodified release file bundled with schematerial.

Every named, non-deprecated OWL class in the file is a possible target: PMDco's
own classes and the ones it imports (BFO, IAO, OBI, ChEBI, ...), because
bam-masterdata annotates types with both.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from importlib.resources import files

from schematerial.model import Schema, Type

PREFIXES = {
    "pmdco": "https://w3id.org/pmd/co/",
    "obo": "http://purl.obolibrary.org/obo/",
    "qudt": "http://qudt.org/schema/qudt/",
    "nfdicore": "https://nfdi.fiz-karlsruhe.de/ontology/",
}
DEFINITION = "http://purl.obolibrary.org/obo/IAO_0000115"
SYNONYM = "http://www.geneontology.org/formats/oboInOwl#hasExactSynonym"


def curie(uri: str) -> str | None:
    for prefix, base in PREFIXES.items():
        if uri.startswith(base) and len(uri) > len(base):
            return f"{prefix}:{uri[len(base) :]}"
    return None


def expand(identifier: str) -> str | None:
    prefix, _, local = identifier.partition(":")
    base = PREFIXES.get(prefix)
    return base + local if base and local else None


def _manifest() -> tuple[dict, bytes]:
    root = files("schematerial.sources").joinpath("assets")
    manifest = json.loads(root.joinpath("pmdco.json").read_text(encoding="utf-8"))
    data = root.joinpath(manifest["artifact"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest["sha256"]:
        raise ValueError("the bundled PMDco file does not match its checksum")
    return manifest, data


@cache
def load() -> Schema:
    from rdflib import Graph, Literal, URIRef
    from rdflib.namespace import OWL, RDF, RDFS, SKOS

    manifest, data = _manifest()
    graph = Graph().parse(data=data.decode("utf-8"), format="turtle")

    def texts(subject: URIRef, *predicates: URIRef) -> list[str]:
        found = [
            value
            for predicate in predicates
            for value in graph.objects(subject, predicate)
            if isinstance(value, Literal)
        ]
        # English first, then untagged, then others.
        found.sort(
            key=lambda value: (
                0
                if (value.language or "").startswith("en")
                else 1
                if value.language is None
                else 2,
                str(value),
            )
        )
        return list(dict.fromkeys(str(value).strip() for value in found if str(value).strip()))

    types = []
    for subject in set(graph.subjects(RDF.type, OWL.Class)):
        if not isinstance(subject, URIRef):
            continue
        identifier = curie(str(subject))
        if identifier is None:
            continue
        flags = graph.objects(subject, OWL.deprecated)
        if any(str(value).lower() in {"true", "1"} for value in flags):
            continue
        labels = texts(subject, RDFS.label, SKOS.prefLabel)
        definitions = (
            texts(subject, URIRef(DEFINITION))
            or texts(subject, SKOS.definition)
            or texts(subject, RDFS.comment)
        )
        parents = sorted(
            {
                found
                for parent in graph.objects(subject, RDFS.subClassOf)
                if isinstance(parent, URIRef) and (found := curie(str(parent)))
            }
        )
        synonyms = labels[1:] + texts(subject, SKOS.altLabel, URIRef(SYNONYM))
        types.append(
            Type(
                id=identifier,
                code=identifier,
                label=labels[0] if labels else identifier.split(":", 1)[1],
                description=definitions[0] if definitions else "",
                parents=tuple(parents),
                synonyms=tuple(dict.fromkeys(synonyms)),
                uri=str(subject),
            )
        )
    return Schema(
        key="pmdco",
        title=f"PMDco {manifest['version']}",
        prefix="pmdco",
        base=PREFIXES["pmdco"],
        version=manifest["version"],
        source=manifest["version_iri"],
        types=tuple(sorted(types, key=lambda item: (item.label.casefold(), item.id))),
        has_fields=False,
    )
