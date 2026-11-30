"""The crosswalk file: one SSSOM TSV per mapping direction.

Every row is one statement about a subject and an object. Its review state is
written with standard SSSOM fields only:

- suggested: no reviewer_id
- accepted: reviewer_id set
- rejected: reviewer_id set and predicate_modifier `Not` (the subject is *not*
  a match of the object)

There is at most one row per subject and object. A new decision replaces the
row; the history is in version control.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from schematerial import __version__
from schematerial.sources import Pair, prefixes

PREDICATES = (
    "skos:exactMatch",
    "skos:closeMatch",
    "skos:broadMatch",
    "skos:narrowMatch",
    "skos:relatedMatch",
)
MANUAL = "semapv:ManualMappingCuration"
AGENT = "semapv:AgentBasedMatching"
COLUMNS = (
    "subject_id",
    "subject_label",
    "predicate_id",
    "predicate_modifier",
    "object_id",
    "object_label",
    "mapping_justification",
    "author_id",
    "author_label",
    "reviewer_id",
    "reviewer_label",
    "confidence",
    "mapping_tool",
    "mapping_date",
    "subject_source_version",
    "object_source_version",
    "comment",
)
MATCHER_AUTHOR = "urn:schematerial:matcher"
DEFAULT_LICENSE = "https://creativecommons.org/publicdomain/zero/1.0/"


def status(row: dict[str, str]) -> str:
    if row.get("predicate_modifier") == "Not":
        return "rejected"
    return "accepted" if row.get("reviewer_id") else "suggested"


def _clean(value: object) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.replace("\t", " ").splitlines()).strip()


class Refused(ValueError):
    """A change the crosswalk does not allow."""


@dataclass
class Reviewer:
    id: str  # an ORCID URL or another URI
    label: str = ""

    @property
    def curie(self) -> str:
        if self.id.startswith("https://orcid.org/"):
            return "orcid:" + self.id.removeprefix("https://orcid.org/")
        return self.id


class Crosswalk:
    def __init__(
        self,
        path: Path,
        pair: Pair,
        subject_version: str,
        object_version: str,
        license: str = DEFAULT_LICENSE,
    ):
        self.path = path
        self.pair = pair
        self.subject_version = subject_version
        self.object_version = object_version
        self.license = license
        self._lock = threading.RLock()
        self._rows: dict[tuple[str, str], dict[str, str]] = {}
        self.metadata = {
            "curie_map": {},
            "mapping_set_id": f"urn:schematerial:mappings:{self.pair.key}",
            "mapping_set_title": self.pair.title,
            "license": license,
            "subject_source_version": subject_version,
            "object_source_version": object_version,
            "mapping_tool": f"schematerial {__version__}",
        }
        self._read()

    # --- reading and writing -------------------------------------------------

    def _read(self) -> None:
        if not self.path.is_file():
            return
        text = self.path.read_text(encoding="utf-8")
        header = "\n".join(line[1:] for line in text.splitlines() if line.startswith("#"))
        try:
            metadata = yaml.safe_load(header) if header.strip() else {}
            if not isinstance(metadata, dict):
                raise ValueError("expected a YAML mapping")
            curies = metadata.get("curie_map", {})
            if not isinstance(curies, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) for k, v in curies.items()
            ):
                raise ValueError("curie_map must map strings to strings")
        except (yaml.YAMLError, ValueError) as error:
            raise ValueError(
                f"Invalid SSSOM metadata in {self.path}; file left unchanged: {error}"
            ) from error
        self.metadata.update(metadata)
        self.license = self.metadata["license"]
        self.subject_version = self.metadata["subject_source_version"]
        self.object_version = self.metadata["object_source_version"]
        body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        for row in csv.DictReader(io.StringIO(body), delimiter="\t"):
            clean = {column: (row.get(column) or "").strip() for column in COLUMNS}
            if clean["subject_id"] and clean["object_id"]:
                self._rows[(clean["subject_id"], clean["object_id"])] = clean

    def text(self) -> str:
        with self._lock:
            curies = prefixes()
            used = {
                value.split(":", 1)[0]
                for row in self._rows.values()
                for key in (
                    "subject_id",
                    "object_id",
                    "predicate_id",
                    "mapping_justification",
                    "author_id",
                    "reviewer_id",
                )
                if (value := row.get(key)) and ":" in value
            }
            metadata = dict(self.metadata)
            metadata["license"] = self.license
            metadata["curie_map"] = {
                **{prefix: curies[prefix] for prefix in sorted(used) if prefix in curies},
                **self.metadata.get("curie_map", {}),
            }
            header = [
                "#" + line
                for line in yaml.safe_dump(
                    metadata, sort_keys=False, allow_unicode=True
                ).splitlines()
            ]
            out = io.StringIO()
            writer = csv.DictWriter(
                out, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n", extrasaction="ignore"
            )
            writer.writeheader()
            for key in sorted(self._rows):
                writer.writerow(self._rows[key])
            return "\n".join(header) + "\n" + out.getvalue()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
                stream.write(self.text())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    # --- queries ---------------------------------------------------------------

    def rows(self, subject_id: str | None = None) -> list[dict[str, str]]:
        with self._lock:
            found = [
                dict(row, status=status(row))
                for row in self._rows.values()
                if subject_id is None
                or row["subject_id"] == subject_id
                or row["subject_id"].startswith(subject_id + "/")
            ]
            return sorted(found, key=lambda row: (row["subject_id"], row["object_id"]))

    def get(self, subject_id: str, object_id: str) -> dict[str, str] | None:
        with self._lock:
            row = self._rows.get((subject_id, object_id))
            return dict(row, status=status(row)) if row else None

    def accepted_mappings(self, subject_id: str) -> list[dict[str, str]]:
        return [
            row
            for row in self.rows(subject_id)
            if row["subject_id"] == subject_id and row["status"] == "accepted"
        ]

    def accepted_objects(self, subject_id: str) -> list[str]:
        return [row["object_id"] for row in self.accepted_mappings(subject_id)]

    def counts(self) -> dict[str, int]:
        found = {"suggested": 0, "accepted": 0, "rejected": 0}
        for row in self.rows():
            found[row["status"]] += 1
        return found

    # --- changes ---------------------------------------------------------------

    def _row(
        self,
        subject_id: str,
        subject_label: str,
        predicate: str,
        object_id: str,
        object_label: str,
        justification: str,
        author_id: str,
        author_label: str,
        comment: str,
        confidence: float | None,
    ) -> dict[str, str]:
        if predicate not in PREDICATES:
            raise Refused(f"predicate must be one of {', '.join(PREDICATES)}")
        if confidence is not None and not 0 <= confidence <= 1:
            raise Refused("confidence must be between 0 and 1")
        return {
            "subject_id": subject_id,
            "subject_label": _clean(subject_label),
            "predicate_id": predicate,
            "predicate_modifier": "",
            "object_id": object_id,
            "object_label": _clean(object_label),
            "mapping_justification": justification,
            "author_id": author_id,
            "author_label": _clean(author_label),
            "reviewer_id": "",
            "reviewer_label": "",
            "confidence": "" if confidence is None else f"{confidence:.2f}",
            "mapping_tool": f"schematerial {__version__}",
            "mapping_date": date.today().isoformat(),
            "subject_source_version": self.subject_version,
            "object_source_version": self.object_version,
            "comment": _clean(comment),
        }

    def suggest(
        self,
        *,
        subject_id: str,
        subject_label: str,
        predicate: str,
        object_id: str,
        object_label: str,
        justification: str,
        author_id: str,
        author_label: str = "",
        comment: str = "",
        confidence: float | None = None,
    ) -> dict[str, str]:
        """Add a suggestion. A reviewed row for the same pair is never overwritten."""
        with self._lock:
            existing = self._rows.get((subject_id, object_id))
            if existing and status(existing) != "suggested":
                raise Refused(
                    f"{subject_id} → {object_id} was already {status(existing)} by a "
                    f"reviewer; suggestions cannot change that"
                )
            row = self._row(
                subject_id,
                subject_label,
                predicate,
                object_id,
                object_label,
                justification,
                author_id,
                author_label,
                comment,
                confidence,
            )
            self._rows[(subject_id, object_id)] = row
            self._save()
            return dict(row, status="suggested")

    def decide(
        self,
        *,
        decision: str,
        reviewer: Reviewer,
        subject_id: str,
        subject_label: str,
        predicate: str,
        object_id: str,
        object_label: str,
        justification: str,
        author_id: str,
        author_label: str = "",
        comment: str = "",
        confidence: float | None = None,
    ) -> dict[str, str]:
        """Accept or reject a correspondence, as a reviewer."""
        if decision not in ("accept", "reject"):
            raise Refused("decision must be accept or reject")
        if not reviewer.id:
            raise Refused("set your ORCID or another identifier in Settings before reviewing")
        with self._lock:
            row = self._row(
                subject_id,
                subject_label,
                predicate,
                object_id,
                object_label,
                justification,
                author_id,
                author_label,
                comment,
                confidence,
            )
            row["reviewer_id"] = reviewer.curie
            row["reviewer_label"] = _clean(reviewer.label)
            if decision == "reject":
                row["predicate_modifier"] = "Not"
            self._rows[(subject_id, object_id)] = row
            self._save()
            return dict(row, status=status(row))

    def remove(self, subject_id: str, object_id: str) -> None:
        with self._lock:
            if self._rows.pop((subject_id, object_id), None) is not None:
                self._save()
