"""The assistant's conversation: one per mapping direction, kept in the project folder.

Requests are stateless (store=false), so every turn sends the conversation again,
including the encrypted reasoning items the model needs between tool calls.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from schematerial.agent import tools
from schematerial.agent.chatgpt import SignInFailed, SignInNeeded
from schematerial.agent.providers import Provider, ProviderError
from schematerial.project import Project
from schematerial.sources import PAIRS

MAX_ROUNDS = 12  # tool rounds per message
MAX_ITEMS = 160  # conversation items sent back; older turns are dropped first

INSTRUCTIONS = """You are the mapping assistant in schematerial. You help one person map
{source} to {target}: types to types{fields}.

How to work:
- Look before you suggest. Use get_type, list_types and matcher_candidates to read
  the actual definitions; never invent ids. Use check_mapping on a pair before you
  suggest it.
- Add mappings only with suggest_mapping. They are suggestions: the person accepts or
  rejects them in the review table. Never say a mapping is accepted unless
  list_mappings shows it.
- Pick the SKOS predicate carefully. exactMatch only when both mean the same thing
  and can be used interchangeably. closeMatch when they are similar enough for most
  uses. broadMatch when the target is more general than the source, narrowMatch when
  it is more specific. relatedMatch for a looser link.
- Say plainly when nothing fits. A wrong mapping costs more than a missing one.
- Rejected mappings were rejected by the person for a reason: do not suggest them
  again unless you are asked to.
- Answer in plain language and keep it short. Write ids exactly as the tools give
  them, in backticks.

Current state: {counts}. The person is looking at: {focus}."""


def _instructions(project: Project, pair_key: str, focus: dict[str, str] | None) -> str:
    pair = PAIRS[pair_key]
    matcher = project.matcher(pair_key)
    counts = project.crosswalk(pair_key).counts()
    focus_text = "nothing in particular"
    if focus and focus.get("source_type"):
        focus_text = f"source type `{focus['source_type']}`"
        if focus.get("target_type"):
            focus_text += f" compared with target type `{focus['target_type']}`"
    fields = ", and fields to ontology classes" if matcher.to_ontology else ", and fields to fields"
    return INSTRUCTIONS.format(
        source=f"{matcher.source.title} (source, ids `{matcher.source.prefix}:...`)",
        target=f"{matcher.target.title} (target)",
        fields=fields,
        counts=", ".join(f"{value} {key}" for key, value in counts.items()) + " mappings",
        focus=focus_text,
    ) + (f"\nDirection: {pair.title}.")


class Conversation:
    def __init__(self, project: Project, pair_key: str):
        self.project, self.pair_key = project, pair_key
        self.path: Path = project.workdir / "chats" / f"{pair_key}.json"
        self._lock = threading.Lock()
        self.items: list[dict[str, Any]] = []  # what the model sees
        self.display: list[dict[str, Any]] = []  # what the person sees
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            self.items, self.display = stored.get("items", []), stored.get("display", [])
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"items": self.items, "display": self.display}), encoding="utf-8"
        )
        temporary.replace(self.path)

    def clear(self) -> None:
        with self._lock:
            self.items, self.display = [], []
            self.save()

    def _window(self) -> list[dict[str, Any]]:
        """The newest items, cut at the start of a user message so tool calls stay whole."""
        if len(self.items) <= MAX_ITEMS:
            return self.items
        starts = [
            index
            for index, item in enumerate(self.items)
            if item.get("role") == "user" and index >= len(self.items) - MAX_ITEMS
        ]
        return self.items[starts[0] :] if starts else self.items[-MAX_ITEMS:]

    def send(
        self, text: str, provider: Provider, model: str, focus: dict[str, str] | None = None
    ) -> Iterator[dict[str, Any]]:
        """Run one message through the model and its tool calls; yield interface events."""
        if not self._lock.acquire(blocking=False):
            yield {"type": "error", "message": "The assistant is still answering."}
            return
        try:
            yield from self._send(text, provider, model, focus)
        finally:
            self._lock.release()

    def _send(
        self, text: str, provider: Provider, model: str, focus: dict[str, str] | None
    ) -> Iterator[dict[str, Any]]:
        context = tools.Context(
            self.project,
            self.pair_key,
            author_id=f"urn:schematerial:assistant:{model}",
            author_label=f"schematerial assistant ({model})",
        )
        self.items.append({"role": "user", "content": [{"type": "input_text", "text": text}]})
        self.display.append({"role": "user", "text": text, "time": time.time()})
        self.save()
        include_reasoning = True
        for _ in range(MAX_ROUNDS):
            body: dict[str, Any] = {
                "model": model,
                "instructions": _instructions(self.project, self.pair_key, focus),
                "input": self._window(),
                "tools": tools.TOOLS,
            }
            if include_reasoning:
                body["include"] = ["reasoning.encrypted_content"]
            output: list[dict[str, Any]] = []
            answer: list[str] = []
            ending = None
            try:
                for event in provider.stream(body):
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        answer.append(event.get("delta", ""))
                        yield {"type": "text", "delta": event.get("delta", "")}
                    elif kind == "response.output_item.done":
                        output.append(event["item"])
                    elif kind in (
                        "response.completed",
                        "response.failed",
                        "response.incomplete",
                        "error",
                    ):
                        ending = event
                        break
            except ProviderError as error:
                if error.status == 400 and error.param == "include" and include_reasoning:
                    include_reasoning = False  # this backend does not return encrypted reasoning
                    continue
                yield problem(error)
                return
            except (SignInNeeded, SignInFailed) as error:
                yield {"type": "error", "kind": "sign_in", "message": str(error)}
                return
            except Exception as error:  # network trouble mid-stream
                yield {"type": "error", "message": f"The connection broke: {error}"}
                return
            if ending is None or ending.get("type") != "response.completed":
                yield failed(ending)
                return
            for item in output:
                if item.get("type") == "message":  # keep the text, not the server id
                    parts = [
                        {"type": "output_text", "text": part.get("text", "")}
                        for part in item.get("content", [])
                        if part.get("type") == "output_text"
                    ]
                    self.items.append({"role": "assistant", "content": parts})
                else:
                    self.items.append(item)
            if answer:
                self.display.append(
                    {"role": "assistant", "text": "".join(answer), "time": time.time()}
                )
            calls = [item for item in output if item.get("type") == "function_call"]
            if not calls:
                self.save()
                yield {"type": "done"}
                return
            for call in calls:
                yield {
                    "type": "tool",
                    "name": call.get("name"),
                    "arguments": call.get("arguments", ""),
                }
                result = tools.run(context, call.get("name", ""), call.get("arguments", ""))
                self.items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call["call_id"],
                        "output": json.dumps(result, ensure_ascii=False),
                    }
                )
                entry = {
                    "role": "tool",
                    "name": call.get("name"),
                    "arguments": call.get("arguments", ""),
                    "ok": "error" not in result,
                    "time": time.time(),
                }
                if call.get("name") == "suggest_mapping":
                    entry["summary"] = result.get("error") or "suggestion added"
                    if result.get("saved"):
                        yield {"type": "suggested"}
                self.display.append(entry)
                yield {
                    "type": "tool_done",
                    "name": call.get("name"),
                    "ok": "error" not in result,
                    "summary": entry.get("summary"),
                }
            self.save()
        self.save()
        yield {
            "type": "error",
            "message": f"Stopped after {MAX_ROUNDS} tool rounds. Ask again to continue.",
        }


USAGE_LINK = "https://chatgpt.com/settings/usage"


def problem(error: ProviderError) -> dict[str, Any]:
    """Turn an API error into what the person should see, following OpenAI's guidance."""
    code = error.code
    if code == "subscription_sharing_usage_limit_exceeded":
        return {
            "type": "error",
            "kind": "usage_limit",
            "title": "Usage limit reached",
            "message": "Review your plan or this app's limit in ChatGPT settings.",
            "link": USAGE_LINK,
        }
    if code == "subscription_sharing_user_not_eligible":
        return {
            "type": "error",
            "kind": "not_eligible",
            "message": "ChatGPT plan usage is not available for this account or workspace."
            " A workspace admin may have turned it off. Use another account or "
            "an API key.",
        }
    if code in (
        "subscription_sharing_usage_unavailable",
        "subscription_sharing_user_unavailable",
    ) or error.status in (502, 503):
        return {
            "type": "error",
            "message": "ChatGPT plan usage is unavailable right now. Try again in a few minutes.",
        }
    if code == "subscription_sharing_unsupported_capability":
        return {
            "type": "error",
            "message": f"The model does not support part of this request "
            f"({error.param or 'unknown'}). Try another model.",
        }
    if error.status == 401:
        return {
            "type": "error",
            "kind": "sign_in",
            "message": "The sign-in was not accepted. Sign in with ChatGPT again.",
        }
    if error.status == 404 or code == "model_not_found":
        return {"type": "error", "message": "That model is not available. Pick another one."}
    detail = error.message or code or "no details"
    return {
        "type": "error",
        "message": f"The model request failed (HTTP {error.status}): {detail[:300]}",
    }


def failed(ending: dict[str, Any] | None) -> dict[str, Any]:
    if ending is None:
        return {"type": "error", "message": "The answer stopped before it was complete."}
    response = ending.get("response") or {}
    inner = response.get("error") or ending.get("error") or {}
    code = inner.get("code", "") if isinstance(inner, dict) else ""
    if code:
        return problem(ProviderError(0, code, inner.get("message", "")))
    if ending.get("type") == "response.incomplete":
        reason = (response.get("incomplete_details") or {}).get("reason", "unknown")
        return {"type": "error", "message": f"The answer was cut off ({reason})."}
    return {"type": "error", "message": "The model could not finish the answer."}
