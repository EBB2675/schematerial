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
