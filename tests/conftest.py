from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_openai import FakeOpenAI

from schematerial.agent import providers
from schematerial.agent.chatgpt import ChatGPTAccount
from schematerial.project import Project, Settings


@pytest.fixture
def fake():
    server = FakeOpenAI()
    yield server
    server.close()


@pytest.fixture
def account(tmp_path, fake):
    return ChatGPTAccount(home=tmp_path / "config", issuer=fake.base)


def sign_in(account: ChatGPTAccount, port: int = 41234) -> dict[str, str]:
    """Do what the browser does: open the authorize URL, return the callback query."""
    url = account.begin(port)
    response = httpx.get(url, follow_redirects=False)
    assert response.status_code == 302
    location = urllib.parse.urlparse(response.headers["location"])
    assert location.netloc == f"127.0.0.1:{port}" and location.path == "/auth/callback"
    return dict(urllib.parse.parse_qsl(location.query))


@pytest.fixture
def signed_in(account):
    account.complete(sign_in(account))
    return account


@pytest.fixture
def provider(fake, signed_in):
    return providers.ResponsesProvider(
        "chatgpt",
        "ChatGPT plan",
        f"{fake.base}/v1",
        signed_in.access_token,
        uses_plan=True,
        retry_auth=lambda token: signed_in.refresh(force=True, rejected_token=token),
    )


@pytest.fixture
def project(tmp_path):
    settings = Settings(tmp_path / "config")
    settings.update(
        {"reviewer_id": "https://orcid.org/0000-0002-1825-0097", "reviewer_label": "Test Reviewer"}
    )
    return Project(tmp_path / "project", settings)
