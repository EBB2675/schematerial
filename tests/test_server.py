"""The local server: who it answers, reviewing through it, sign-in and the chat stream."""

import json
import urllib.parse

import httpx
import pytest
from fake_openai import function_call
from fastapi.testclient import TestClient

from schematerial.agent import providers
from schematerial.server import create_app

PAIR = "bam-v0_to_bam-v1"


@pytest.fixture
def client(project, account, fake):
    backend = providers.ResponsesProvider(
        "chatgpt",
        "ChatGPT plan",
        f"{fake.base}/v1",
        account.access_token,
        uses_plan=True,
        retry_auth=lambda token: account.refresh(force=True, rejected_token=token),
    )
    app = create_app(project, account, port=41234, backends={"chatgpt": backend})
    return TestClient(app, base_url="http://127.0.0.1:41234")


def test_only_local_requests_are_answered(client):
    assert client.get("/api/state", headers={"host": "evil.example"}).status_code == 421
    refused = client.put("/api/settings", json={}, headers={"origin": "https://evil.example"})
    assert refused.status_code == 403
    cross = client.put("/api/settings", json={}, headers={"sec-fetch-site": "cross-site"})
    assert cross.status_code == 403
    assert client.get("/").status_code == 200


def test_review_through_the_server_writes_sssom(client, project):
    detail = client.get(f"/api/pairs/{PAIR}/types/PYIRON_JOB").json()
    assert detail["candidates"][0]["object_id"] == "bamv1:SIMULATION"
    accepted = client.post(
        f"/api/pairs/{PAIR}/decisions",
        json={
            "decision": "accept",
            "origin": "matcher",
            "subject_id": "bamv0:PYIRON_JOB",
            "object_id": "bamv1:SIMULATION",
            "predicate": "skos:closeMatch",
        },
    ).json()
    assert accepted["status"] == "accepted"
    assert accepted["mapping_justification"] == "semapv:BackgroundKnowledgeBasedMatching"
    assert "declares it replaces PYIRON_JOB" in accepted["comment"]

    fields = client.get(
        f"/api/pairs/{PAIR}/fields", params={"source": "PYIRON_JOB", "target": "SIMULATION"}
    ).json()
    assert fields["rows"] and fields["target_fields"]

    manual = client.post(
        f"/api/pairs/{PAIR}/decisions",
        json={
            "decision": "reject",
            "origin": "manual",
            "subject_id": "bamv0:PYIRON_JOB",
            "object_id": "bamv1:SAMPLE",
            "predicate": "skos:exactMatch",
        },
    ).json()
    assert manual["mapping_justification"] == "semapv:ManualMappingCuration"
    assert manual["author_id"] == "orcid:0000-0002-1825-0097"

    text = client.get(f"/api/pairs/{PAIR}/download").text
    assert text.startswith("#curie_map:")
    assert (project.folder / "mappings" / f"{PAIR}.sssom.tsv").read_text(encoding="utf-8") == text
    types = client.get(f"/api/pairs/{PAIR}/types").json()["types"]
    job = next(item for item in types if item["code"] == "PYIRON_JOB")
    assert job["status"]["type_accepted"] == 1 and job["status"]["rejected"] == 1


def test_a_bare_orcid_is_completed_and_junk_is_refused(client):
    saved = client.put("/api/settings", json={"reviewer_id": "0000-0001-2345-6789"}).json()
    assert saved["reviewer_id"] == "https://orcid.org/0000-0001-2345-6789"
    assert client.put("/api/settings", json={"reviewer_id": "me"}).status_code == 400


def test_sign_in_through_the_callback(client, fake, account):
    url = client.post("/api/chatgpt/start").json()["url"]
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A41234%2Fauth%2Fcallback" in url
    location = httpx.get(url, follow_redirects=False).headers["location"]
    callback = urllib.parse.urlparse(location)
    done = client.get(f"/auth/callback?{callback.query}", follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"] == "/?signed_in=1"
    state = client.get("/api/state").json()
    assert state["account"]["plan_usage"] and state["providers"][0]["available"]
    assert "access_token" not in json.dumps(state) and "rt_" not in json.dumps(state)
    bad = client.get("/auth/callback?state=nope&code=x")
    assert bad.status_code == 400 and "expired" in bad.text


def test_the_chat_streams_events(client, fake, account):
    url = client.post("/api/chatgpt/start").json()["url"]
    location = httpx.get(url, follow_redirects=False).headers["location"]
    client.get(f"/auth/callback?{urllib.parse.urlparse(location).query}", follow_redirects=False)
    assert client.get("/api/models").json()["models"][0]["slug"] == "gpt-test"
    fake.script = [
        function_call("list_mappings", {"subject_id": "", "status": ""}),
        {"text": "Nothing mapped yet."},
    ]
    with client.stream(
        "POST",
        f"/api/pairs/{PAIR}/chat",
        json={"text": "What is mapped?", "provider": "chatgpt", "model": "gpt-test"},
    ) as response:
        events = [
            json.loads(line[5:]) for line in response.iter_lines() if line.startswith("data:")
        ]
    assert [event["type"] for event in events] == ["tool", "tool_done", "text", "done"]
    history = client.get(f"/api/pairs/{PAIR}/chat").json()["messages"]
    assert history[-1]["text"] == "Nothing mapped yet."
    assert client.delete(f"/api/pairs/{PAIR}/chat").json()["messages"] == []


def test_reopened_crosswalk_license_survives_settings_download_and_decision(project, account):
    from schematerial.crosswalk import DEFAULT_LICENSE
    from schematerial.project import Project

    license = "https://creativecommons.org/licenses/by/4.0/"
    project.settings.update({"license": license})
    crosswalk = project.crosswalk(PAIR)
    crosswalk._save()
    project.settings.update({"license": DEFAULT_LICENSE})
    reopened = Project(project.folder, project.settings)
    client = TestClient(
        create_app(reopened, account, port=41234, backends={}), base_url="http://127.0.0.1:41234"
    )
    for changes in (
        {"reviewer_label": "New name"},
        {"model": "another"},
        {"provider": "api-key"},
        {"license": DEFAULT_LICENSE},
    ):
        assert client.put("/api/settings", json=changes).status_code == 200
        assert f"#license: {license}" in client.get(f"/api/pairs/{PAIR}/download").text
    response = client.post(
        f"/api/pairs/{PAIR}/decisions",
        json={
            "decision": "accept",
            "origin": "manual",
            "subject_id": "bamv0:SAMPLE",
            "object_id": "bamv1:SAMPLE",
            "predicate": "skos:closeMatch",
        },
    )
    assert response.status_code == 200
    assert f"#license: {license}" in crosswalk.path.read_text(encoding="utf-8")


def test_license_default_applies_to_browsed_but_unsaved_crosswalk(client, project):
    project.crosswalk(PAIR)
    license = "https://creativecommons.org/licenses/by/4.0/"
    assert client.put("/api/settings", json={"license": license}).status_code == 200
    assert f"#license: {license}" in client.get(f"/api/pairs/{PAIR}/download").text
