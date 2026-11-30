"""The matcher on small, hand-made schemas: what it proposes, flags and rules out."""

from schematerial.matching import fields, objects, ontology
from schematerial.matching.candidate import COMPOSITE, DECLARED, LEXICAL, Candidate, Ruled
from schematerial.matching.text import Weights, name_words, words
from schematerial.model import Field, Schema, Type


def field(code, **values):
    values.setdefault("data_type", "REAL")
    return Field(id=f"x:T/{code}", code=code, label=values.pop("label", code), **values)


def weights(*items):
    return fields.field_weights(list(items))


def test_words_split_codes_and_drop_plurals_and_units():
    assert words("CreepTestGrainSizes") == ["creep", "test", "grain", "size"]
    assert name_words("MAX_STRESS", "Maximum stress [MPa]") == {"max", "stress", "maximum"}
    assert words("the length of a sample") == ["length", "sample"]


def test_rare_words_count_more_than_common_ones():
    corpus = Weights([{"sample", "stress"}, {"sample", "width"}, {"sample", "mass"}])
    assert corpus.overlap({"sample", "stress"}, {"stress"}) > corpus.overlap(
        {"sample", "stress"}, {"sample"}
    )
    assert corpus.overlap(set(), {"x"}) == 0


def test_units_that_convert_are_a_candidate_with_the_conversion():
    source = field("STRESS", units="MPa", description="Engineering stress")
    target = field("stress", units="Pa", description="Engineering stress")
    found = fields.compare(source, target, weights(target))
    assert isinstance(found, Candidate)
    assert found.conversion == {"from": "MPa", "to": "Pa"}
    assert found.structural and found.justification == COMPOSITE
    assert fields.convert(250, "MPa", "Pa") == 250_000_000
    assert round(fields.convert(25, "celsius", "kelvin"), 2) == 298.15


def test_units_of_different_quantities_rule_a_pair_out():
    source = field("TEST_TEMPERATURE", units="degC")
    target = field("TEST_TEMPERATURE_S", label="test temperature", units="s")
    found = fields.compare(source, target, weights(target))
    assert isinstance(found, Ruled) and "different quantities" in found.reason


def test_conflicting_qualifiers_rule_a_pair_out():
    source = field("INITIAL_GAUGE_LENGTH")
    target = field("FINAL_GAUGE_LENGTH")
    found = fields.compare(source, target, weights(target))
    assert isinstance(found, Ruled) and "initial vs final" in found.reason


def test_a_declared_link_survives_a_structural_problem_but_is_flagged():
    source = field("AGE", data_type="VARCHAR")
    target = field("AGE_DAYS", data_type="INTEGER", previous=("AGE",))
    found = fields.compare(source, target, weights(target))
    assert isinstance(found, Candidate) and found.declared
    assert found.justification == DECLARED
    assert any("data types do not fit" in note for note in found.review)


def test_incompatible_data_types_rule_out_and_text_kinds_only_need_a_check():
    found = fields.compare(
        field("NOTE", data_type="BOOLEAN"), field("NOTE", data_type="VARCHAR"), Weights([])
    )
    assert isinstance(found, Ruled)
    found = fields.compare(
        field("NOTE", data_type="VARCHAR"),
        field("NOTE", data_type="MULTILINE_VARCHAR"),
        Weights([]),
    )
    assert isinstance(found, Candidate)
    assert "check VARCHAR → MULTILINE_VARCHAR" in found.review


def test_cardinality_requiredness_and_references_are_review_notes():
    source = field("OWNER", data_type="OBJECT", object_code="PERSON")
    target = field(
        "OWNER", data_type="OBJECT", object_code="BAM_PERSON", multivalued=True, mandatory=True
    )
    found = fields.compare(source, target, Weights([]))
    assert "one is a list, the other a single value" in found.review
    assert "the target is required, the source is optional" in found.review
    assert any("map those types too" in note for note in found.review)


def test_a_target_claimed_by_several_fields_is_flagged_on_the_weaker_ones():
    name = field("NAME", data_type="VARCHAR")
    alias = field("ALIAS_NAME", data_type="VARCHAR")
    rows = fields.match([name, alias], [field("NAME", data_type="VARCHAR")])
    by_code = {row["source"].code: row["candidates"][0] for row in rows}
    assert not any("as well" in note for note in by_code["NAME"].review)
    assert any("fits NAME at least as well" in note for note in by_code["ALIAS_NAME"].review)


def test_little_in_common_is_not_shown_unless_asked():
    source, target = field("COLOUR"), field("MASS")
    assert fields.compare(source, target, Weights([])) is None
    assert isinstance(fields.compare(source, target, Weights([]), gate=False), Candidate)


def make_schema(key, types, has_fields=True):
    return Schema(
        key=key,
        title=key,
        prefix=key,
        base="urn:x:",
        version="1",
        source="test",
        types=tuple(types),
        has_fields=has_fields,
    )


def test_type_candidates_use_declared_links_fields_and_parents():
    old_parent = Type(id="v0:ACTIVITY", code="ACTIVITY", label="Activity")
    old = Type(
        id="v0:PYIRON_JOB",
        code="PYIRON_JOB",
        label="Pyiron job",
        parents=("ACTIVITY",),
        fields=(field("CODE_VERSION"),),
    )
    new_parent = Type(id="v1:ACTIVITY", code="ACTIVITY", label="Activity", previous=("ACTIVITY",))
    new = Type(
        id="v1:SIMULATION",
        code="SIMULATION",
        label="Simulation",
        parents=("ACTIVITY",),
        previous=("PYIRON_JOB",),
        fields=(field("CODE_VERSION"),),
    )
    source = make_schema("v0", [old_parent, old])
    target = make_schema("v1", [new_parent, new])
    found = objects.candidates(old, source, target, objects.type_weights(target))
    best = found[0]
    assert best.object_id == "v1:SIMULATION" and best.declared
    assert any("replaces PYIRON_JOB" in text for text in best.evidence)
    assert any("parents correspond" in text for text in best.evidence)
    assert any("1 of 1 target fields" in text for text in best.evidence)


def ontology_schema():
    return make_schema(
        "onto",
        [
            Type(id="onto:process", code="onto:process", label="process", uri="urn:onto:process"),
            Type(
                id="onto:computing",
                code="onto:computing",
                label="computing process",
                parents=("onto:process",),
                uri="urn:onto:computing",
                description="A process that computes.",
            ),
            Type(
                id="onto:simulation",
                code="onto:simulation",
                label="simulation process",
                parents=("onto:computing",),
                uri="urn:onto:simulation",
                description="A computing process that simulates a system.",
            ),
            Type(
                id="onto:simulation_role",
                code="onto:simulation_role",
                label="simulation role",
                uri="urn:onto:simulation_role",
                description="A role.",
            ),
        ],
        has_fields=False,
    )


def test_ontology_candidates_follow_declared_iris_and_the_hierarchy():
    index = ontology.Index(ontology_schema())
    simulation = Type(
        id="v1:SIMULATION", code="SIMULATION", label="Simulation", iris=("urn:onto:simulation",)
    )
    found = ontology.candidates(simulation, index, ["onto:computing"])
    assert found[0].object_id == "onto:simulation" and found[0].declared
    assert any("sits below onto:computing" in text for text in found[0].evidence)
    role = next(c for c in found if c.object_id == "onto:simulation_role")
    assert any("not below the class the parent type maps to" in note for note in role.review)
    assert role.justification == LEXICAL


def test_a_german_synonym_does_not_dilute_the_english_label():
    onto = make_schema(
        "onto",
        [
            Type(
                id="onto:s",
                code="onto:s",
                label="sample role",
                synonyms=("Probenrolle", "Rolle einer Probe"),
            )
        ],
        has_fields=False,
    )
    found = ontology.candidates(
        Type(id="v1:SAMPLE", code="SAMPLE", label="Sample"), ontology.Index(onto)
    )
    assert found and found[0].object_id == "onto:s"
