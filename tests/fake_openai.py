"""A local stand-in for OpenAI's sign-in and Responses endpoints, for tests.

It follows the documented protocol and records what clients send, so tests can
check PKCE, the loopback redirect, refresh rotation and the stateless requests.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

PLAN_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


class FakeOpenAI:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": "k1", "alg": "RS256", "use": "sig"})
        self.jwk = jwk
        self.codes: dict[str, dict[str, Any]] = {}
        self.refresh_delay = 0.0
        self.refresh_tokens: dict[str, str] = {}
        self.revoked: list[str] = []
        self.authorize_requests: list[dict[str, str]] = []
        self.token_requests: list[dict[str, str]] = []
        self.responses_requests: list[dict[str, Any]] = []
        self.scope = PLAN_SCOPES
        self.subject = "user-1"
        self.issue_client_id = "oaiapp_test"
        self.callback_iss: str | None = None  # None: send the real issuer
        self.script: list[Callable[[dict[str, Any]], list[dict[str, Any]]] | dict[str, Any]] = []
        self.counter = 0
        handler = self._handler()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()

    # --- tokens -------------------------------------------------------------------------

    def tokens(self, client_id: str, nonce: str | None, id_token: bool = True) -> dict[str, Any]:
        self.counter += 1
        now = int(time.time())
        refresh = f"rt_{self.counter}"
        self.refresh_tokens[refresh] = client_id
        body = {
            "access_token": f"at_{self.counter}",
            "refresh_token": refresh,
            "token_type": "Bearer",
            "expires_in": 3600,
            "earliest_refresh_at": now - 1,
            "scope": self.scope,
        }
        if id_token:
            body["id_token"] = jwt.encode(
                {
                    "iss": self.base,
                    "aud": client_id,
                    "sub": self.subject,
                    "exp": now + 3600,
                    "iat": now,
                    "email": "someone@example.org",
                    "nonce": nonce,
                },
                self.key,
                algorithm="RS256",
                headers={"kid": "k1"},
            )
        return body

    # --- HTTP ---------------------------------------------------------------------------

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                return

            def reply(self, code: int, body: Any, content: str = "application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", content)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if url.path == "/.well-known/openid-configuration":
                    return self.reply(
                        200,
                        {
                            "issuer": fake.base,
                            "jwks_uri": f"{fake.base}/jwks",
                            "revocation_endpoint": f"{fake.base}/revoke",
                        },
                    )
                if url.path == "/jwks":
                    return self.reply(200, {"keys": [fake.jwk]})
                if url.path == "/api/accounts/authorize":
                    fake.authorize_requests.append(query)
                    new = query.get("client_id") == "dynamic_agent_client"
                    client_id = fake.issue_client_id if new else query["client_id"]
                    code = f"code_{len(fake.codes)}_{time.time_ns()}"
                    fake.codes[code] = {
                        "challenge": query["code_challenge"],
                        "nonce": query.get("nonce"),
                        "redirect": query["redirect_uri"],
                        "client_id": client_id,
                    }
                    back = {
                        "code": code,
                        "state": query["state"],
                        "scope": query["scope"],
                        "iss": fake.callback_iss or fake.base,
                    }
                    if new:
                        back["client_id"] = client_id
                    self.send_response(302)
                    self.send_header(
                        "Location", f"{query['redirect_uri']}?{urllib.parse.urlencode(back)}"
                    )
                    self.end_headers()
                    return None
                if url.path == "/v1/models":
                    return self.reply(
                        200,
                        {
                            "models": [
                                {
                                    "slug": "gpt-test",
                                    "display_name": "GPT Test",
                                    "visibility": "list",
                                },
                                {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"},
                            ]
                        },
                    )
                return self.reply(404, {"error": "not found"})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                if self.path == "/revoke":
                    form = dict(urllib.parse.parse_qsl(raw))
                    fake.revoked.append(form.get("token", ""))
                    fake.refresh_tokens.pop(form.get("token", ""), None)
                    return self.reply(200, b"", "text/plain")
                if self.path == "/api/accounts/oauth/token":
                    form = dict(urllib.parse.parse_qsl(raw))
                    fake.token_requests.append(form)
                    if form.get("grant_type") == "authorization_code":
                        pending = fake.codes.pop(form.get("code", ""), None)
                        if pending is None:
                            return self.reply(400, {"error": "invalid_grant"})
                        challenge = (
                            base64.urlsafe_b64encode(
                                hashlib.sha256(form["code_verifier"].encode()).digest()
                            )
                            .rstrip(b"=")
                            .decode()
                        )
                        if (
                            challenge != pending["challenge"]
                            or form.get("redirect_uri") != pending["redirect"]
                            or form.get("client_id") != pending["client_id"]
                        ):
                            return self.reply(400, {"error": "invalid_grant"})
                        return self.reply(200, fake.tokens(pending["client_id"], pending["nonce"]))
                    if form.get("grant_type") == "refresh_token":
                        time.sleep(fake.refresh_delay)
                        owner = fake.refresh_tokens.pop(form.get("refresh_token", ""), None)
                        if owner is None or owner != form.get("client_id"):
                            return self.reply(400, {"error": "refresh_token_reused"})
                        return self.reply(200, fake.tokens(owner, None, id_token=False))
                    return self.reply(400, {"error": "unsupported_grant_type"})
                if self.path == "/v1/responses":
                    body = json.loads(raw)
                    fake.responses_requests.append(body)
                    step = fake.script.pop(0) if fake.script else {"text": "ok"}
                    if isinstance(step, dict) and "status" in step:
                        return self.reply(step["status"], step["body"])
                    events = (
                        step(body)
                        if callable(step)
                        else [
                            {"type": "response.output_text.delta", "delta": step["text"]},
                            {
                                "type": "response.output_item.done",
                                "item": {
                                    "type": "message",
                                    "id": "msg_1",
                                    "role": "assistant",
                                    "content": [{"type": "output_text", "text": step["text"]}],
                                },
                            },
                            {"type": "response.completed", "response": {"status": "completed"}},
                        ]
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for event in events:
                        self.wfile.write(
                            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                        )
                        self.wfile.flush()
                    return None
                return self.reply(404, {"error": "not found"})

        return Handler


def function_call(name: str, arguments: dict[str, Any], call_id: str = "call_1"):
    """A scripted turn in which the model calls one tool (after a reasoning item)."""

    def events(_: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "reasoning",
                    "id": f"rs_{call_id}",
                    "summary": [],
                    "encrypted_content": "opaque",
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "id": f"fc_{call_id}",
                    "call_id": call_id,
                    "name": name,
                    "arguments": json.dumps(arguments),
                },
            },
            {"type": "response.completed", "response": {"status": "completed"}},
        ]

    return events
