"""Sign in with ChatGPT against a local stand-in that follows OpenAI's documented protocol."""

import json
import os
import stat
import sys
import time

import pytest
from conftest import sign_in

from schematerial.agent.chatgpt import ChatGPTAccount, SignInFailed, SignInNeeded


def stored(account):
    return json.loads(account.path.read_text(encoding="utf-8"))


def test_first_sign_in_registers_and_stores_tokens_privately(account, fake):
    query = sign_in(account)
    request = fake.authorize_requests[-1]
    assert request["client_id"] == "dynamic_agent_client"
    assert request["agent_name_hint"] == "schematerial"
    assert request["code_challenge_method"] == "S256"
    assert request["resource"] == "https://api.openai.com/v1"
    assert request["ext_agent_host_id"].startswith("urn:uuid:")
    assert "chatgpt.tokens.use.direct" in request["scope"].split()

    status = account.complete(query)
    assert status["signed_in"] and status["plan_usage"]
    record = stored(account)
    assert record["client_id"] == "oaiapp_test"
    if sys.platform != "win32":  # Windows has no POSIX modes; the file is in the user profile
        assert stat.S_IMODE(os.stat(account.path).st_mode) == 0o600
    assert account.access_token() == record["access_token"]


def test_returning_sign_in_reuses_the_registration_and_host(account, fake):
    account.complete(sign_in(account))
    host = fake.authorize_requests[-1]["ext_agent_host_id"]
    account.sign_out()
    query = sign_in(account)
    request = fake.authorize_requests[-1]
    assert request["client_id"] == "oaiapp_test"
    assert "agent_name_hint" not in request
    assert request["ext_agent_host_id"] == host
    assert "id_token_hint" in request
    account.complete(query)
    assert account.status()["signed_in"]


def test_state_and_issuer_are_checked(account, fake):
    query = sign_in(account)
    with pytest.raises(SignInFailed, match="unknown or expired"):
        account.complete({**query, "state": "forged"})
    fake.callback_iss = "https://evil.example"
    with pytest.raises(SignInFailed, match="unexpected issuer"):
        account.complete(sign_in(account))


def test_a_cancelled_sign_in_is_reported(account):
    sign_in(account)
    state = next(iter(account._pending))
    with pytest.raises(SignInFailed, match="cancelled"):
        account.complete({"state": state, "error": "access_denied"})


def test_without_the_plan_scope_no_token_is_handed_out(account, fake):
    fake.scope = "openid profile email offline_access"
    account.complete(sign_in(account))
    assert not account.status()["plan_usage"]
    with pytest.raises(SignInNeeded, match="not granted"):
        account.access_token()


def test_refresh_rotates_and_a_terminal_error_asks_for_sign_in(signed_in, fake):
    before = stored(signed_in)
    record = {**before, "expires_at": time.time() + 10}  # close to expiry
    signed_in.path.write_text(json.dumps(record), encoding="utf-8")
    token = signed_in.access_token()
    after = stored(signed_in)
    assert token == after["access_token"] != before["access_token"]
    assert after["refresh_token"] != before["refresh_token"]
    assert fake.token_requests[-1]["client_id"] == "oaiapp_test"
    assert "scope" not in fake.token_requests[-1]

    fake.refresh_tokens.clear()  # the refresh token was revoked elsewhere
    with pytest.raises(SignInNeeded):
        signed_in.refresh(force=True)
    assert not signed_in.status()["signed_in"]
    assert stored(signed_in)["client_id"] == "oaiapp_test"  # registration kept


def test_sign_out_revokes_and_forget_drops_the_registration(signed_in, fake):
    refresh = stored(signed_in)["refresh_token"]
    assert signed_in.sign_out() is True
    assert fake.revoked == [refresh]
    assert not signed_in.status()["signed_in"]
    signed_in.forget()
    assert "client_id" not in stored(signed_in)
    sign_in(signed_in)
    assert fake.authorize_requests[-1]["client_id"] == "dynamic_agent_client"


def test_another_account_on_the_same_registration_is_refused(signed_in, fake):
    signed_in.sign_out()
    fake.subject = "user-2"
    with pytest.raises(SignInFailed, match="different ChatGPT account"):
        signed_in.complete(sign_in(signed_in))


def test_tokens_never_appear_in_the_status(signed_in):
    text = json.dumps(signed_in.status())
    record = stored(signed_in)
    for key in ("access_token", "refresh_token", "id_token"):
        assert record[key] not in text


def test_disclosure_is_remembered(signed_in, tmp_path):
    assert not signed_in.status()["disclosure_seen"]
    signed_in.mark_disclosure_seen()
    again = ChatGPTAccount(home=signed_in.home, issuer=signed_in.issuer)
    assert again.status()["disclosure_seen"]


@pytest.mark.parametrize("force", [False, True])
def test_independent_processes_share_refresh_transaction(signed_in, fake, force):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    fake.refresh_delay = 0.5
    before = stored(signed_in)
    signed_in.path.write_text(
        json.dumps({**before, "expires_at": time.time() + 10}), encoding="utf-8"
    )
    code = """
import sys, time
from pathlib import Path
from schematerial.agent.chatgpt import ChatGPTAccount
account = ChatGPTAccount(Path(sys.argv[1]), sys.argv[2])
while not Path(sys.argv[3]).exists():
    time.sleep(0.01)
if sys.argv[4] == 'True':
    token = account.refresh(force=True, rejected_token=sys.argv[5])
else:
    token = account.access_token()
print(token)
"""
    gate = signed_in.home / "start"
    commands = [
        sys.executable,
        "-c",
        code,
        str(signed_in.home),
        signed_in.issuer,
        str(gate),
        str(force),
        before["access_token"],
    ]
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(
                subprocess.run, commands, capture_output=True, text=True, timeout=30, check=True
            )
            for _ in range(2)
        ]
        gate.touch()
        tokens = [future.result().stdout.strip() for future in futures]
    assert tokens[0] == tokens[1] == stored(signed_in)["access_token"]
    assert tokens[0] != before["access_token"]
    refreshes = [r for r in fake.token_requests if r["grant_type"] == "refresh_token"]
    assert len(refreshes) == 1
    # A delayed 401 for the old generation must also reuse the new credentials.
    another = ChatGPTAccount(signed_in.home, signed_in.issuer)
    assert another.refresh(force=True, rejected_token=before["access_token"]) == tokens[0]
    assert stored(signed_in)["refresh_token"] in fake.refresh_tokens
