"""Where the assistant's model runs. Every provider speaks the OpenAI Responses API.

- ChatGPT: the user's ChatGPT plan, through Sign in with ChatGPT.
- API key: OPENAI_API_KEY from the environment, billed to that key. Point
  OPENAI_BASE_URL at another server that offers the Responses API (for example a
  local model server) to use that instead.

A new provider only has to implement `models()` and `stream()`.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from typing import Any, Protocol

import httpx

from schematerial.agent.chatgpt import ChatGPTAccount, SignInNeeded

API = os.environ.get("SCHEMATERIAL_OPENAI_API", "https://api.openai.com/v1").rstrip("/")


class ProviderError(Exception):
    def __init__(self, status: int, code: str = "", message: str = "", param: str | None = None):
        super().__init__(message or code or f"HTTP {status}")
        self.status, self.code, self.message, self.param = status, code, message, param


class Provider(Protocol):
    key: str
    label: str
    uses_plan: bool  # shows "Using ChatGPT plan" in the interface

    def available(self) -> bool: ...
    def models(self) -> list[dict[str, str]]: ...
    def stream(self, body: dict[str, Any]) -> Iterator[dict[str, Any]]: ...


def _error(response: httpx.Response) -> ProviderError:
    try:
        response.read()
        payload = response.json()
    except (ValueError, httpx.HTTPError):
        payload = {}
    inner = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(inner, dict):
        return ProviderError(
            response.status_code,
            str(inner.get("code") or ""),
            str(inner.get("message") or ""),
            inner.get("param"),
        )
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return ProviderError(response.status_code, "", str(detail or inner or "")[:300])


class ResponsesProvider:
    """Any endpoint that serves POST /responses and GET /models with a bearer token."""

    def __init__(
        self,
        key: str,
        label: str,
        base: str,
        token: Callable[[], str],
        uses_plan: bool,
        retry_auth: Callable[[str], str] | None = None,
    ):
        self.key, self.label, self.base = key, label, base.rstrip("/")
        self._token, self._retry_auth = token, retry_auth
        self.uses_plan = uses_plan

    def available(self) -> bool:
        try:
            return bool(self._token())
        except (SignInNeeded, KeyError):
            return False

    def _headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def models(self) -> list[dict[str, str]]:
        token = self._token()
        response = httpx.get(
            f"{self.base}/models", headers=self._headers(token), timeout=30
        )
        if response.status_code == 401 and self._retry_auth:
            response = httpx.get(
                f"{self.base}/models", headers=self._headers(self._retry_auth(token)), timeout=30
            )
        if response.status_code != 200:
            raise _error(response)
        body = response.json()
        if isinstance(body.get("models"), list):  # the ChatGPT plan catalogue
            return [
                {"slug": entry["slug"], "name": entry.get("display_name") or entry["slug"]}
                for entry in body["models"]
                if entry.get("visibility") == "list" and entry.get("slug")
            ]
        found = [entry["id"] for entry in body.get("data", []) if entry.get("id")]
        chat = [name for name in found if name.startswith(("gpt-", "o"))] or found
        return [{"slug": name, "name": name} for name in sorted(chat, reverse=True)]

    def stream(self, body: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Server-sent events of one response. Retries a few times while nothing was sent."""
        payload = {**body, "store": False, "stream": True}
        token = self._token()
        for attempt in range(3):
            with (
                httpx.Client(timeout=httpx.Timeout(30, read=600)) as client,
                client.stream(
                    "POST",
                    f"{self.base}/responses",
                    headers=self._headers(token),
                    content=json.dumps(payload),
                ) as response,
            ):
                if response.status_code == 401 and self._retry_auth and attempt == 0:
                    token = self._retry_auth(token)
                    continue
                if response.status_code in (502, 503) and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                if response.status_code != 200:
                    raise _error(response)
                data: list[str] = []
                for line in response.iter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].strip())
                        continue
                    if line or not data:
                        continue
                    chunk, data = "\n".join(data), []
                    if chunk == "[DONE]":
                        return
                    yield json.loads(chunk)
                if data and data != ["[DONE]"]:
                    yield json.loads("\n".join(data))
                return


def chatgpt(account: ChatGPTAccount) -> ResponsesProvider:
    return ResponsesProvider(
        "chatgpt",
        "ChatGPT plan",
        API,
        account.access_token,
        uses_plan=True,
        retry_auth=lambda token: account.refresh(force=True, rejected_token=token),
    )


def api_key() -> ResponsesProvider:
    def token() -> str:
        value = os.environ.get("OPENAI_API_KEY", "")
        if not value:
            raise KeyError("OPENAI_API_KEY is not set")
        return value

    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    label = "API key" if "api.openai.com" in base else f"API at {base}"
    return ResponsesProvider("api-key", label, base, token, uses_plan=False)
