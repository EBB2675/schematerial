"""Sign in with ChatGPT, so the assistant can use the user's ChatGPT plan.

Follows OpenAI's guide for open-source apps
(https://developers.openai.com/siwc/token-sharing-open-source):

- one registration per user and host: the first sign-in uses
  client_id=dynamic_agent_client and receives an `oaiapp_...` client id, which
  later sign-ins reuse, together with a stable `ext_agent_host_id`;
- the browser returns to http://127.0.0.1:<port>/auth/callback on the local
  schematerial server (only the port may vary);
- state, nonce and PKCE (S256); the ID token is checked against OpenAI's keys;
- plan usage needs the `chatgpt.tokens.use.direct` scope;
- tokens live in one owner-only file, never in the browser, URLs or logs;
- refreshes are serialized; the refresh token rotates.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from filelock import FileLock

ISSUER = os.environ.get("SCHEMATERIAL_CHATGPT_ISSUER", "https://auth.openai.com").rstrip("/")
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
APP_NAME = "schematerial"
CALLBACK = "/auth/callback"
REFRESH_MARGIN = 300  # seconds before expiry
# Refresh errors after which the tokens are unusable and a new sign-in is needed.
TERMINAL = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}


class SignInNeeded(Exception):
    """No usable tokens: the user has to sign in (again)."""


class SignInFailed(Exception):
    """The sign-in did not complete; the message is safe to show."""


def config_home() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "schematerial"


def write_private(path: Path, data: dict[str, Any]) -> None:
    """Atomic, owner-only write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _error_code(payload: Any) -> str:
    if isinstance(payload, dict):
        inner = payload.get("error")
        if isinstance(inner, dict):
            return str(inner.get("code") or inner.get("type") or "")
        if isinstance(inner, str):
            return inner
    return ""


@dataclass
class _Pending:
    state: str
    nonce: str
    verifier: str
    redirect_uri: str
    client_id: str | None  # None: new registration
    started: float


class ChatGPTAccount:
    """The signed-in ChatGPT account of this computer, if any."""

    def __init__(self, home: Path | None = None, issuer: str = ISSUER):
        self.home = home or config_home()
        self.issuer = issuer
        self.path = self.home / "chatgpt.json"
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()  # serializes refreshes and file writes
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._file_lock = FileLock(self.home / "chatgpt.lock", mode=0o600)
        self._discovery: dict[str, Any] | None = None

    # --- stored record ------------------------------------------------------------

    def _record(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _host_id(self) -> str:
        path = self.home / "host.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get("ext_agent_host_id", "")
        except (OSError, json.JSONDecodeError):
            value = ""
        if not str(value).startswith("urn:uuid:"):
            value = f"urn:uuid:{uuid.uuid4()}"
            write_private(path, {"ext_agent_host_id": value})
        return value

    def status(self) -> dict[str, Any]:
        record = self._record()
        signed_in = bool(record.get("refresh_token") or record.get("access_token"))
        return {
            "signed_in": signed_in,
            "email": record.get("email") if signed_in else None,
            "plan_usage": signed_in and PLAN_SCOPE in record.get("scopes", []),
            "disclosure_seen": bool(record.get("disclosure_seen")),
            "registered": bool(record.get("client_id")),
        }

    def mark_disclosure_seen(self) -> None:
        with self._lock, self._file_lock:
            record = self._record()
            if record:
                record["disclosure_seen"] = True
                write_private(self.path, record)

    # --- endpoints ---------------------------------------------------------------

    def discovery(self) -> dict[str, Any]:
        if self._discovery is None:
            response = httpx.get(f"{self.issuer}/.well-known/openid-configuration", timeout=30)
            response.raise_for_status()
            self._discovery = response.json()
        return self._discovery

    def _token_endpoint(self) -> str:
        return f"{self.issuer}/api/accounts/oauth/token"

    # --- sign-in -------------------------------------------------------------------

    def begin(self, port: int) -> str:
        """The address to send the browser to. The server must already listen on port."""
        record = self._record()
        client_id = record.get("client_id")
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        redirect_uri = f"http://127.0.0.1:{port}{CALLBACK}"
        params = {
            "response_type": "code",
            "client_id": client_id or "dynamic_agent_client",
            "redirect_uri": redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
            "ext_agent_host_id": self._host_id(),
        }
        if client_id:
            if record.get("id_token"):
                params["id_token_hint"] = record["id_token"]
            if record.get("email"):
                params["login_hint"] = record["email"]
        else:
            params["agent_name_hint"] = APP_NAME
        now = time.time()
        with self._lock:
            self._pending = {
                key: value for key, value in self._pending.items() if now - value.started < 900
            }
            self._pending[state] = _Pending(state, nonce, verifier, redirect_uri, client_id, now)
        return f"{self.issuer}/api/accounts/authorize?{urllib.parse.urlencode(params)}"

    def complete(self, query: dict[str, str]) -> dict[str, Any]:
        """Finish the sign-in from the callback's query parameters."""
        with self._lock:
            pending = self._pending.pop(query.get("state", ""), None)
        if pending is None:
            raise SignInFailed(
                "This sign-in link is unknown or expired. Start again from schematerial."
            )
        if "iss" in query and query["iss"].rstrip("/") != self.issuer:
            raise SignInFailed("The sign-in came back from an unexpected issuer.")
        if "error" in query:
            if query["error"] == "access_denied":
                raise SignInFailed("Sign-in was cancelled.")
            raise SignInFailed(
                f"OpenAI refused the sign-in ({query['error']}): "
                f"{query.get('error_description', '')[:300]}"
            )
        issued = query.get("client_id")
        if pending.client_id:
            if issued and issued != pending.client_id:
                raise SignInFailed("The sign-in named a different app registration.")
            client_id = pending.client_id
        else:
            if not issued:
                raise SignInFailed("OpenAI did not issue an app registration.")
            client_id = issued
        if "code" not in query:
            raise SignInFailed("The sign-in returned no authorization code.")
        response = httpx.post(
            self._token_endpoint(),
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": query["code"],
                "code_verifier": pending.verifier,
                "redirect_uri": pending.redirect_uri,
                "resource": RESOURCE,
            },
            headers={"Accept": "application/json"},
            timeout=60,
        )
        tokens = self._json(response)
        if response.status_code != 200 or "access_token" not in tokens:
            raise SignInFailed(
                f"The code exchange failed (HTTP {response.status_code} {_error_code(tokens)})."
            )
        claims = self._validate_id_token(tokens.get("id_token", ""), client_id, pending.nonce)
        previous = self._record()
        if previous.get("client_id") == client_id and previous.get("subject") not in (
            None,
            claims.get("sub"),
        ):
            raise SignInFailed(
                "This is a different ChatGPT account than the one registered "
                "here. Sign out first to switch accounts."
            )
        scopes = sorted(str(tokens.get("scope", "")).split())
        record = {
            "client_id": client_id,
            "ext_agent_host_id": self._host_id(),
            "subject": claims.get("sub"),
            "email": claims.get("email"),
            "id_token": tokens.get("id_token"),
            "access_token": tokens["access_token"],
            "refresh_token": tokens.get("refresh_token"),
            "expires_at": time.time() + float(tokens.get("expires_in") or 3600),
            "earliest_refresh_at": tokens.get("earliest_refresh_at"),
            "scopes": scopes,
            "disclosure_seen": bool(
                previous.get("disclosure_seen") and previous.get("subject") == claims.get("sub")
            ),
        }
        with self._lock, self._file_lock:
            write_private(self.path, record)
        return self.status()

    def _validate_id_token(self, id_token: str, client_id: str, nonce: str) -> dict[str, Any]:
        import jwt

        if not id_token:
            raise SignInFailed("OpenAI returned no ID token.")
        try:
            keys = jwt.PyJWKClient(self.discovery()["jwks_uri"])
            key = keys.get_signing_key_from_jwt(id_token)
            algorithm = jwt.get_unverified_header(id_token).get("alg", "RS256")
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=[algorithm],
                audience=client_id,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, httpx.HTTPError, KeyError) as error:
            raise SignInFailed(
                f"The ID token did not pass its checks ({type(error).__name__})."
            ) from error
        if claims.get("nonce") != nonce:
            raise SignInFailed("The ID token does not belong to this sign-in.")
        return claims

    # --- tokens --------------------------------------------------------------------

    def access_token(self) -> str:
        """A valid access token, refreshed first when it is close to expiring."""
        record = self._record()
        if not record.get("access_token"):
            raise SignInNeeded("Sign in with ChatGPT first.")
        if PLAN_SCOPE not in record.get("scopes", []):
            raise SignInNeeded("ChatGPT plan usage was not granted. Sign in again and allow it.")
        if time.time() < float(record.get("expires_at", 0)) - REFRESH_MARGIN:
            return record["access_token"]
        return self.refresh()

    def refresh(self, force: bool = False, rejected_token: str | None = None) -> str:
        # Capture the rejected generation before waiting for the shared transaction lock.
        observed = (
            rejected_token if rejected_token is not None else self._record().get("access_token")
        )
        with self._lock, self._file_lock:
            record = self._record()  # read inside the lock: another thread may have refreshed
            if force and record.get("access_token") and record["access_token"] != observed:
                return record["access_token"]
            if not force and time.time() < float(record.get("expires_at", 0)) - REFRESH_MARGIN:
                return record["access_token"]
            earliest = record.get("earliest_refresh_at")
            still_valid = time.time() < float(record.get("expires_at", 0))
            if isinstance(earliest, (int, float)) and earliest > time.time() and still_valid:
                return record["access_token"]  # not allowed yet, and still valid
            if not record.get("refresh_token"):
                raise SignInNeeded("Your ChatGPT sign-in expired. Sign in again.")
            try:
                response = httpx.post(
                    self._token_endpoint(),
                    data={
                        "grant_type": "refresh_token",
                        "client_id": record["client_id"],
                        "refresh_token": record["refresh_token"],
                        "resource": RESOURCE,
                    },
                    headers={"Accept": "application/json"},
                    timeout=60,
                )
            except httpx.HTTPError as error:  # keep the tokens; try again later
                raise SignInFailed(
                    "Could not reach OpenAI to renew the sign-in. Check the "
                    "connection and try again."
                ) from error
            tokens = self._json(response)
            code = _error_code(tokens)
            if response.status_code != 200 or "access_token" not in tokens:
                if code in TERMINAL:
                    for key in ("access_token", "refresh_token", "expires_at"):
                        record.pop(key, None)
                    write_private(self.path, record)
                    raise SignInNeeded("Your ChatGPT sign-in is no longer valid. Sign in again.")
                raise SignInFailed(
                    f"Renewing the sign-in failed (HTTP {response.status_code}"
                    f" {code}). Try again later."
                )
            record.update(
                {
                    "access_token": tokens["access_token"],
                    "refresh_token": tokens.get("refresh_token") or record["refresh_token"],
                    "expires_at": time.time() + float(tokens.get("expires_in") or 3600),
                    "earliest_refresh_at": tokens.get("earliest_refresh_at"),
                }
            )
            if tokens.get("scope"):
                record["scopes"] = sorted(str(tokens["scope"]).split())
            if tokens.get("id_token"):
                record["id_token"] = tokens["id_token"]
            write_private(self.path, record)
            return record["access_token"]

    def sign_out(self) -> bool:
        """Revoke and forget the tokens. True when OpenAI confirmed the revocation."""
        with self._lock, self._file_lock:
            record = self._record()
            confirmed = False
            token = record.get("refresh_token")
            if token:
                try:
                    endpoint = self.discovery().get("revocation_endpoint")
                    if endpoint:
                        response = httpx.post(
                            endpoint,
                            data={
                                "token": token,
                                "token_type_hint": "refresh_token",
                                "client_id": record["client_id"],
                            },
                            timeout=30,
                        )
                        confirmed = response.status_code == 200
                except httpx.HTTPError:
                    confirmed = False
            # The registration and host id stay for the next sign-in.
            kept = {
                key: record[key]
                for key in ("client_id", "ext_agent_host_id", "subject", "email", "id_token")
                if key in record
            }
            write_private(self.path, kept)
            return confirmed

    def forget(self) -> None:
        """Sign out and drop the registration, so the next sign-in can pick another account."""
        self.sign_out()
        with self._lock, self._file_lock:
            host = self._record().get("ext_agent_host_id")
            write_private(self.path, {"ext_agent_host_id": host} if host else {})

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            value = response.json()
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
