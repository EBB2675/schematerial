"""The schemas schematerial maps between, and the mapping directions it offers."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from schematerial.model import Schema

SCHEMAS = {
    "bam-v0": "bam-masterdata v0",
    "bam-v1": "bam-masterdata v1",
    "pmdco": "PMDco 3.1.0",
}


@dataclass(frozen=True)
class Pair:
    key: str
    source: str
    target: str
    title: str

    @property
    def filename(self) -> str:
        return f"{self.key}.sssom.tsv"


PAIRS = {
    pair.key: pair
    for pair in (
        Pair("bam-v0_to_bam-v1", "bam-v0", "bam-v1", "bam-masterdata v0 → v1"),
        Pair("bam-v1_to_pmdco", "bam-v1", "pmdco", "bam-masterdata v1 → PMDco"),
        Pair("bam-v0_to_pmdco", "bam-v0", "pmdco", "bam-masterdata v0 → PMDco"),
    )
}

_cache: dict[str, Schema] = {}
_lock = threading.Lock()


def schema(key: str) -> Schema:
    """Load a schema once per process."""
    with _lock:
        if key not in _cache:
            if key in ("bam-v0", "bam-v1"):
                from schematerial.sources import bam

                _cache[key] = bam.load(key.removeprefix("bam-"))
            elif key == "pmdco":
                from schematerial.sources import pmdco

                _cache[key] = pmdco.load()
            else:
                raise KeyError(f"unknown schema {key!r}")
        return _cache[key]


def prefixes() -> dict[str, str]:
    """Every CURIE prefix the crosswalks can use."""
    from schematerial.sources.pmdco import PREFIXES

    return {
        "bamv0": "urn:bam-masterdata:v0:",
        "bamv1": "urn:bam-masterdata:v1:",
        **PREFIXES,
        "skos": "http://www.w3.org/2004/02/skos/core#",
        "semapv": "https://w3id.org/semapv/vocab/",
        "orcid": "https://orcid.org/",
        "urn": "urn:",
    }
