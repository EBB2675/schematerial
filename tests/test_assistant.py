"""The assistant: tool calls on the real schemas, stateless requests, error handling."""

import json

from fake_openai import function_call

from schematerial.agent import tools
from schematerial.agent.chat import Conversation
from schematerial.crosswalk import AGENT

PAIR = "bam-v0_to_bam-v1"


def run(conversation, provider, text="Map PYIRON_JOB please", model="gpt-test", focus=None):
    return list(conversation.send(text, provider, model, focus))


def test_a_tool_round_trip_adds_a_suggestion(project, provider, fake):
    fake.script = [
        function_call("get_type", {"schema": "source", "type_id": "PYIRON_JOB"}, "call_1"),
        function_call(
            "suggest_mapping",
            {
                "subject_id": "bamv0:PYIRON_JOB",
                "predicate": "skos:closeMatch",
                "object_id": "bamv1:SIMULATION",
                "reason": "v1 declares it replaces it",
                "confidence": 0.9,
            },
            "call_2",
        ),
        {"text": "I suggested `bamv1:SIMULATION`."},
    ]
    conversation = Conversation(project, PAIR)
    events = run(conversation, provider, focus={"source_type": "PYIRON_JOB"})
    kinds = [event["type"] for event in events]
    assert kinds.count("tool") == 2 and "suggested" in kinds and kinds[-1] == "done"

    row = project.crosswalk(PAIR).get("bamv0:PYIRON_JOB", "bamv1:SIMULATION")
    assert row["status"] == "suggested" and row["mapping_justification"] == AGENT
    assert row["author_id"] == "urn:schematerial:assistant:gpt-test"
    assert row["confidence"] == "0.90"

    first, second, third = fake.responses_requests
    for body in (first, second, third):
        assert body["store"] is False and body["stream"] is True
        assert "previous_response_id" not in body
        assert all(item.get("role") != "system" for item in body["input"])
        assert body["include"] == ["reasoning.encrypted_content"]
    assert "PYIRON_JOB" in first["instructions"]  # the focus reaches the model
    # Stateless: the second request carries the reasoning item, the call and its result.
    types = [item.get("type") for item in second["input"]]
    assert types[-3:] == ["reasoning", "function_call", "function_call_output"]
    output = json.loads(second["input"][-1]["output"])
    assert output["id"] == "bamv0:PYIRON_JOB" and output["field_list"]

    again = Conversation(project, PAIR)  # history is kept in the project folder
    assert [m["role"] for m in again.display] == ["user", "tool", "tool", "assistant"]


def test_the_assistant_cannot_overwrite_a_review(project):
    crosswalk = project.crosswalk(PAIR)
    from schematerial.crosswalk import MANUAL

    reviewer = project.settings.reviewer()
    crosswalk.decide(
        decision="reject",
        reviewer=reviewer,
        subject_id="bamv0:PYIRON_JOB",
        subject_label="",
        predicate="skos:closeMatch",
        object_id="bamv1:SIMULATION",
        object_label="",
        justification=MANUAL,
        author_id=reviewer.curie,
    )
    context = tools.Context(project, PAIR, "urn:schematerial:assistant:x", "x")
    result = tools.suggest_mapping(
        context, "bamv0:PYIRON_JOB", "skos:closeMatch", "bamv1:SIMULATION", "again", 0.5
    )
    assert "already rejected" in result["error"]
    assert crosswalk.get("bamv0:PYIRON_JOB", "bamv1:SIMULATION")["status"] == "rejected"


def test_suggestions_are_checked_and_ids_must_exist(project):
    context = tools.Context(project, PAIR, "urn:schematerial:assistant:x", "x")
    made_up = tools.suggest_mapping(
        context, "bamv0:NOPE", "skos:exactMatch", "bamv1:SAMPLE", "", 0.5
    )
    assert "not in" in made_up["error"]
    mixed = tools.suggest_mapping(
        context, "bamv0:SAMPLE", "skos:exactMatch", "bamv1:SAMPLE/$NAME", "", 0.5
    )
    assert "types to types" in mixed["error"]
    ruled = tools.suggest_mapping(
        context, "bamv0:SAMPLE/SAMPLE_ID_NUMBER", "skos:exactMatch", "bamv1:SAMPLE/$NAME", "", 0.5
    )
    assert "rules this out" in ruled["error"]


def test_tool_schemas_are_strict():
    for tool in tools.TOOLS:
        parameters = tool["parameters"]
        assert tool["strict"] and parameters["additionalProperties"] is False
        assert set(parameters["required"]) == set(parameters["properties"])


def test_usage_limit_is_shown_with_the_manage_usage_link(project, provider, fake):
    fake.script = [
        {
            "status": 429,
            "body": {
                "error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}
            },
        }
    ]
    events = run(Conversation(project, PAIR), provider)
    assert events[-1]["kind"] == "usage_limit"
    assert events[-1]["title"] == "Usage limit reached"
    assert events[-1]["link"] == "https://chatgpt.com/settings/usage"


def test_a_failed_stream_is_not_treated_as_an_answer(project, provider, fake):
    fake.script = [
        lambda _: [
            {"type": "response.output_text.delta", "delta": "half an ans"},
            {
                "type": "response.failed",
                "response": {
                    "error": {"code": "subscription_sharing_usage_unavailable", "message": "busy"}
                },
            },
        ]
    ]
    conversation = Conversation(project, PAIR)
    events = run(conversation, provider)
    assert events[-1]["type"] == "error" and "unavailable" in events[-1]["message"]
    assert [m["role"] for m in conversation.display] == ["user"]  # nothing half-saved


def test_an_expired_token_is_refreshed_once(project, provider, fake, signed_in):
    record = json.loads(signed_in.path.read_text(encoding="utf-8"))
    original = record["access_token"]
    fake.script = [{"status": 401, "body": {"detail": "expired"}}, {"text": "fine"}]
    events = run(Conversation(project, PAIR), provider)
    assert events[-1]["type"] == "done"
    assert json.loads(signed_in.path.read_text(encoding="utf-8"))["access_token"] != original


def test_the_model_list_keeps_listed_entries_in_order(provider):
    assert provider.models() == [{"slug": "gpt-test", "name": "GPT Test"}]
