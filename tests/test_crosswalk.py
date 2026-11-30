"""The SSSOM file: review states with standard fields, and what may overwrite what."""

import csv
import io

import pytest

from schematerial.crosswalk import AGENT, COLUMNS, MANUAL, Crosswalk, Refused, Reviewer
from schematerial.sources import PAIRS

# Mapping slots of the SSSOM specification (https://mapping-commons.github.io/sssom/Mapping/).
SSSOM_SLOTS = {
    "subject_id",
    "subject_label",
    "subject_category",
    "predicate_id",
    "predicate_label",
    "predicate_modifier",
    "object_id",
    "object_label",
    "object_category",
    "mapping_justification",
    "author_id",
    "author_label",
    "reviewer_id",
    "reviewer_label",
    "creator_id",
    "creator_label",
    "license",
    "subject_type",
    "subject_source",
    "subject_source_version",
    "object_type",
    "object_source",
    "object_source_version",
    "predicate_type",
    "mapping_provider",
    "mapping_source",
    "mapping_cardinality",
    "mapping_tool",
    "mapping_tool_version",
    "mapping_date",
    "publication_date",
    "confidence",
    "curation_rule",
    "curation_rule_text",
    "subject_match_field",
    "object_match_field",
    "match_string",
    "subject_preprocessing",
    "object_preprocessing",
    "similarity_score",
    "similarity_measure",
    "see_also",
    "issue_tracker_item",
    "other",
    "comment",
}
ME = Reviewer("https://orcid.org/0000-0002-1825-0097", "Test Reviewer")
PAIR = PAIRS["bam-v0_to_bam-v1"]


def new(tmp_path):
    return Crosswalk(tmp_path / "x.sssom.tsv", PAIR, "0.19.0/v0", "0.19.0/v1")


def suggestion(**changes):
    values = dict(
        subject_id="bamv0:SAMPLE",
        subject_label="Sample",
        predicate="skos:closeMatch",
        object_id="bamv1:SAMPLE",
        object_label="Sample",
        justification=AGENT,
        author_id="urn:schematerial:assistant:gpt-test",
        comment="looks alike",
        confidence=0.8,
    )
    values.update(changes)
    return values


def decision(decision, **changes):
    values = suggestion(justification=MANUAL, author_id=ME.curie, **changes)
    return dict(decision=decision, reviewer=ME, **values)


def table(crosswalk):
    text = crosswalk.text()
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    return text, list(csv.DictReader(io.StringIO(body), delimiter="\t"))


def test_only_sssom_columns_are_written():
    assert set(COLUMNS) <= SSSOM_SLOTS


def test_states_use_reviewer_and_predicate_modifier(tmp_path):
    crosswalk = new(tmp_path)
    assert crosswalk.suggest(**suggestion())["status"] == "suggested"
    assert crosswalk.decide(**decision("accept"))["status"] == "accepted"
    rejected = crosswalk.decide(**decision("reject", object_id="bamv1:MATERIAL"))
    assert rejected["status"] == "rejected" and rejected["predicate_modifier"] == "Not"
    text, rows = table(crosswalk)
    assert {row["object_id"]: row["reviewer_id"] for row in rows} == {
        "bamv1:SAMPLE": "orcid:0000-0002-1825-0097",
        "bamv1:MATERIAL": "orcid:0000-0002-1825-0097",
    }
    assert "#  orcid: https://orcid.org/" in text and "#  bamv1: urn:bam-masterdata:v1:" in text
    assert "#license: " in text and "#mapping_set_id: urn:schematerial:mappings:" in text


def test_a_suggestion_never_overwrites_a_review(tmp_path):
    crosswalk = new(tmp_path)
    crosswalk.decide(**decision("reject"))
    with pytest.raises(Refused, match="already rejected"):
        crosswalk.suggest(**suggestion())
    assert crosswalk.get("bamv0:SAMPLE", "bamv1:SAMPLE")["status"] == "rejected"


def test_reviewing_needs_an_identity_and_valid_values(tmp_path):
    crosswalk = new(tmp_path)
    with pytest.raises(Refused, match="Settings"):
        crosswalk.decide(**{**decision("accept"), "reviewer": Reviewer("")})
    with pytest.raises(Refused, match="predicate"):
        crosswalk.suggest(**suggestion(predicate="owl:sameAs"))
    with pytest.raises(Refused, match="confidence"):
        crosswalk.suggest(**suggestion(confidence=1.5))


def test_the_file_survives_a_round_trip_and_cleans_tabs_and_newlines(tmp_path):
    crosswalk = new(tmp_path)
    crosswalk.suggest(**suggestion(comment="two\tparts\nand a line"))
    again = new(tmp_path)
    row = again.get("bamv0:SAMPLE", "bamv1:SAMPLE")
    assert row["comment"] == "two parts and a line" and row["confidence"] == "0.80"
    again.remove("bamv0:SAMPLE", "bamv1:SAMPLE")
    assert new(tmp_path).rows() == []


def test_rows_of_a_type_include_its_fields(tmp_path):
    crosswalk = new(tmp_path)
    crosswalk.suggest(**suggestion())
    crosswalk.suggest(**suggestion(subject_id="bamv0:SAMPLE/$NAME", object_id="bamv1:SAMPLE/$NAME"))
    crosswalk.suggest(**suggestion(subject_id="bamv0:SAMPLE_X", object_id="bamv1:SAMPLE"))
    assert {row["subject_id"] for row in crosswalk.rows("bamv0:SAMPLE")} == {
        "bamv0:SAMPLE",
        "bamv0:SAMPLE/$NAME",
    }
