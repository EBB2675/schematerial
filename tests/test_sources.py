"""The real schemas: bam-masterdata 0.19.0 v0/v1 and the bundled PMDco 3.1.0."""

from schematerial.crosswalk import Crosswalk
from schematerial.matching import Matcher
from schematerial.sources import PAIRS, schema


def test_bam_versions_carry_declared_links_and_parents():
    v1 = schema("bam-v1")
    simulation = v1.type("SIMULATION")
    assert simulation.previous == ("PYIRON_JOB",)
    assert simulation.parents == ("COMPUTATION",)
    assert "https://w3id.org/pmd/co/PMD_0000933" in simulation.iris
    name = next(entry for entry in simulation.fields if entry.code == "$NAME")
    assert name.previous == ("$NAME",) and name.id == "bamv1:SIMULATION/$NAME"
    v0 = schema("bam-v0")
    assert v0.type("PYIRON_JOB") is not None and len(v0.types) > len(v1.types)


def test_pmdco_classes_have_curies_hierarchy_and_no_fields():
    pmdco = schema("pmdco")
    simulation = pmdco.type("pmdco:PMD_0000933")
    assert simulation.label == "simulation process"
    assert simulation.uri == "https://w3id.org/pmd/co/PMD_0000933"
    assert "obo:BFO_0000015" in pmdco.ancestors(simulation.code)
    assert not pmdco.has_fields


def test_v0_to_v1_and_v1_to_pmdco_find_the_declared_links(tmp_path):
    matcher = Matcher(PAIRS["bam-v0_to_bam-v1"])
    crosswalk = Crosswalk(tmp_path / "a.tsv", matcher.pair, "a", "b")
    assert matcher.type_candidates("PYIRON_JOB", crosswalk)[0].object_id == "bamv1:SIMULATION"
    rows = matcher.field_rows("SAMPLE", crosswalk, "SAMPLE")
    name = next(row for row in rows if row["source"].code == "$NAME")
    assert name["candidates"][0].object_id == "bamv1:SAMPLE/$NAME"

    matcher = Matcher(PAIRS["bam-v1_to_pmdco"])
    crosswalk = Crosswalk(tmp_path / "b.tsv", matcher.pair, "a", "b")
    best = matcher.type_candidates("SIMULATION", crosswalk)[0]
    assert best.object_id == "pmdco:PMD_0000933" and best.declared
    assert any("pmdco:PMD_0000583" in text for text in best.evidence)  # under its parent's class


def test_formal_plan_definition_reaches_matcher_and_assistant(project):
    from schematerial.agent.tools import Context, get_type
    from schematerial.matching.text import words

    item = schema("pmdco").type("obo:IAO_0000104")
    assert item.description.startswith("A directive information entity")
    assert "2009" not in item.description
    matcher = Matcher(PAIRS["bam-v1_to_pmdco"])
    assert matcher.index.definitions[item.id] == set(words(item.description))
    context = Context(project, "bam-v1_to_pmdco", "urn:test", "Test")
    assert get_type(context, "target", item.id)["description"] == item.description


def test_parent_mapping_predicates_preserve_valid_declared_anchor(tmp_path):
    from schematerial.crosswalk import MANUAL, PREDICATES, Reviewer

    matcher = Matcher(PAIRS["bam-v1_to_pmdco"])
    crosswalk = Crosswalk(tmp_path / "hierarchy.tsv", matcher.pair, "a", "b")
    subject, target = "bamv1:ANALYSIS", "pmdco:PMD_0025012"
    baseline = matcher.check(subject, target, crosswalk)
    for predicate in PREDICATES:
        crosswalk.decide(
            decision="accept",
            reviewer=Reviewer("urn:reviewer"),
            subject_id="bamv1:COMPUTATION",
            subject_label="Computation",
            predicate=predicate,
            object_id="pmdco:PMD_0000933",
            object_label="simulation process",
            justification=MANUAL,
            author_id="urn:reviewer",
        )
        found = matcher.check(subject, target, crosswalk)
        if predicate in {"skos:narrowMatch", "skos:relatedMatch", "skos:closeMatch"}:
            assert found == baseline
            assert any("declared parent IRI" in e for e in found["evidence"])
        else:
            assert any("not below" in e and predicate in e for e in found["review"])


def test_pinned_ontology_loads_in_fresh_autocrlf_checkout(tmp_path):
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).parents[1]
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    shutil.copytree(root / "src", snapshot / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(root / ".gitattributes", snapshot / ".gitattributes")

    def git(*args, cwd=snapshot):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    git("init")
    git("-c", "core.autocrlf=false", "add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "Snapshot")
    checkout = tmp_path / "checkout"
    git("clone", "--no-local", "--config", "core.autocrlf=true", str(snapshot), str(checkout))
    assert git("config", "core.autocrlf", cwd=checkout).stdout.strip() == b"true"
    # Import the freshly checked-out package, not the editable working tree.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from schematerial.sources.pmdco import load; "
            "assert load().type('pmdco:PMD_0000933').label == 'simulation process'",
        ],
        cwd=checkout,
        env={**os.environ, "PYTHONPATH": str(checkout / "src")},
        check=True,
        capture_output=True,
        text=True,
    )
