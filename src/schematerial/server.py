"""The local web server behind the schematerial interface.

It listens on 127.0.0.1 only, refuses requests addressed to any other host name
(DNS rebinding) and state changes from other origins. Tokens never reach the
browser.
"""

from __future__ import annotations

import html
import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from schematerial import __version__
from schematerial.agent import providers
from schematerial.agent.chat import Conversation
from schematerial.agent.chatgpt import ChatGPTAccount, SignInFailed
from schematerial.crosswalk import COLUMNS, MANUAL, MATCHER_AUTHOR, PREDICATES, Refused
from schematerial.model import Type
from schematerial.project import Project
from schematerial.sources import PAIRS


def create_app(
    project: Project,
    account: ChatGPTAccount | None = None,
    port: int | None = None,
    backends: dict[str, providers.Provider] | None = None,
) -> FastAPI:
    app = FastAPI(title="schematerial", version=__version__, docs_url=None, redoc_url=None)
    account = account or ChatGPTAccount()
    backends = backends or {"chatgpt": providers.chatgpt(account), "api-key": providers.api_key()}
    conversations: dict[str, Conversation] = {}
    app.state.port = port

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "testserver"):
            return PlainTextResponse("schematerial only answers on 127.0.0.1", status_code=421)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1].split(":")[0] not in (
                "127.0.0.1",
                "localhost",
                "testserver",
            ):
                return PlainTextResponse("cross-origin request refused", status_code=403)
            if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
                return PlainTextResponse("cross-site request refused", status_code=403)
        return await call_next(request)

    def pair_or_404(key: str):
        if key not in PAIRS:
            raise HTTPException(404, f"unknown mapping direction {key}")
        return PAIRS[key]

    def conversation(key: str) -> Conversation:
        if key not in conversations:
            conversations[key] = Conversation(project, key)
        return conversations[key]

    # --- state and settings ---------------------------------------------------------

    @app.get("/api/state")
    def state() -> dict[str, Any]:
        return {
            "version": __version__,
            "folder": str(project.folder),
            "pairs": [
                {
                    "key": pair.key,
                    "title": pair.title,
                    "source": pair.source,
                    "target": pair.target,
                    "counts": project.crosswalk(pair.key).counts(),
                    "file": str(Path("mappings") / pair.filename),
                }
                for pair in PAIRS.values()
            ],
            "settings": project.settings.read(),
            "account": account.status(),
            "providers": [
                {
                    "key": key,
                    "label": backend.label,
                    "uses_plan": backend.uses_plan,
                    "available": account.status()["plan_usage"]
                    if key == "chatgpt"
                    else backend.available(),
                }
                for key, backend in backends.items()
            ],
            "predicates": list(PREDICATES),
        }

    @app.put("/api/settings")
    def settings(changes: dict[str, Any] = Body(...)) -> dict[str, Any]:
        reviewer = str(changes.get("reviewer_id") or "").strip()
        if reviewer and not reviewer.startswith(
            ("https://orcid.org/", "http://", "https://", "urn:")
        ):
            if len(reviewer) == 19 and reviewer[4] == "-":  # a bare ORCID
                changes["reviewer_id"] = "https://orcid.org/" + reviewer
            else:
                raise HTTPException(400, "Use your ORCID (0000-0000-0000-0000) or a URL.")
        updated = project.settings.update(changes)
        for key in PAIRS:
            project.crosswalk(key).license = updated["license"]
        return updated

    # --- browsing and matching -------------------------------------------------------

    @app.get("/api/pairs/{key}/types")
    def types(key: str) -> dict[str, Any]:
        pair_or_404(key)
        matcher, crosswalk = project.matcher(key), project.crosswalk(key)
        rows = crosswalk.rows()
        status: dict[str, dict[str, int]] = {}
        for row in rows:
            owner = row["subject_id"].split("/", 1)[0]
            bucket = status.setdefault(
                owner, {"accepted": 0, "suggested": 0, "rejected": 0, "type_accepted": 0}
            )
            bucket[row["status"]] += 1
            if row["subject_id"] == owner and row["status"] == "accepted":
                bucket["type_accepted"] += 1
        return {
            "source": matcher.source.title,
            "target": matcher.target.title,
            "to_ontology": matcher.to_ontology,
            "types": [
                {
                    "id": item.id,
                    "code": item.code,
                    "label": item.label,
                    "parents": list(item.parents),
                    "fields": len(item.fields),
                    "status": status.get(item.id, {}),
                }
                for item in matcher.source.types
            ],
        }

    @app.get("/api/pairs/{key}/best")
    def best(key: str) -> dict[str, Any]:
        """The matcher's first choice for every source type (a few seconds the first time)."""
        pair_or_404(key)
        matcher, crosswalk = project.matcher(key), project.crosswalk(key)
        return {item.code: matcher.best(item.code, crosswalk) for item in matcher.source.types}

    @app.get("/api/pairs/{key}/types/{code:path}")
    def type_detail(key: str, code: str) -> dict[str, Any]:
        pair_or_404(key)
        matcher, crosswalk = project.matcher(key), project.crosswalk(key)
        item = matcher.source.type(code)
        if item is None:
            raise HTTPException(404, f"{code} is not a type in {matcher.source.title}")
        return {
            "type": _type_payload(item),
            "candidates": [c.payload() for c in matcher.type_candidates(code, crosswalk)],
            "mappings": crosswalk.rows(item.id),
        }

    @app.get("/api/pairs/{key}/fields")
    def field_rows(key: str, source: str, target: str | None = None) -> dict[str, Any]:
        pair_or_404(key)
        matcher, crosswalk = project.matcher(key), project.crosswalk(key)
        try:
            rows = matcher.field_rows(source, crosswalk, target)
        except (KeyError, ValueError) as error:
            raise HTTPException(400, str(error)) from error
        target_type = matcher.target.type(target) if target else None
        return {
            "target_fields": [
                {
                    "id": entry.id,
                    "code": entry.code,
                    "label": entry.label,
                    "data_type": entry.data_type,
                    "units": entry.units,
                }
                for entry in (target_type.fields if target_type else ())
            ],
            "rows": [
                {
                    "field": _field_payload(row["source"]),
                    "candidates": [c.payload() for c in row["candidates"]],
                    "ruled": [r.payload() for r in row["ruled"]],
                    "mappings": [
                        m
                        for m in crosswalk.rows(row["source"].id)
                        if m["subject_id"] == row["source"].id
                    ],
                }
                for row in rows
            ],
        }

    @app.get("/api/pairs/{key}/search")
    def search(key: str, q: str = "", limit: int = 20) -> dict[str, Any]:
        """Find target types (for picking a mapping by hand)."""
        pair_or_404(key)
        from schematerial.agent.tools import list_types

        context = _context(project, key)
        return list_types(context, "target", q, max(1, min(limit, 50)))

    @app.get("/api/pairs/{key}/check")
    def check(key: str, subject: str, object: str) -> dict[str, Any]:
        pair_or_404(key)
        return project.matcher(key).check(subject, object, project.crosswalk(key))

    # --- decisions -------------------------------------------------------------------

    @app.post("/api/pairs/{key}/decisions")
    def decide(key: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        pair_or_404(key)
        matcher, crosswalk = project.matcher(key), project.crosswalk(key)
        decision = body.get("decision")
        subject_id, object_id = str(body.get("subject_id", "")), str(body.get("object_id", ""))
        subject, target = matcher.source.element(subject_id), matcher.target.element(object_id)
        if subject is None or target is None:
            raise HTTPException(400, "unknown subject or object")
        try:
            if decision == "remove":
                crosswalk.remove(subject_id, object_id)
                project.changed(key)
                return {"removed": True}
            predicate = str(body.get("predicate") or "skos:exactMatch")
            origin = body.get("origin")
            reviewer = project.settings.reviewer()
            existing = crosswalk.get(subject_id, object_id)
            if origin == "row" and existing:
                comment = existing["comment"]
                if predicate != existing["predicate_id"]:
                    comment = (
                        f"{comment} Reviewer changed the predicate from {existing['predicate_id']}."
                    ).strip()
                confidence = float(existing["confidence"]) if existing["confidence"] else None
                row = crosswalk.decide(
                    decision=decision,
                    reviewer=reviewer,
                    subject_id=subject_id,
                    subject_label=subject.label,
                    predicate=predicate,
                    object_id=object_id,
                    object_label=target.label,
                    justification=existing["mapping_justification"],
                    author_id=existing["author_id"],
                    author_label=existing["author_label"],
                    comment=comment,
                    confidence=confidence,
                )
            elif origin == "matcher":
                found = matcher.check(subject_id, object_id, crosswalk)
                if "error" in found:
                    raise HTTPException(400, found["error"])
                comment = "; ".join(found.get("evidence", []))
                if found.get("review"):
                    comment += ". To check: " + "; ".join(found["review"])
                if found.get("conversion"):
                    conversion = found["conversion"]
                    comment += f". Unit conversion: {conversion['from']} → {conversion['to']}"
                row = crosswalk.decide(
                    decision=decision,
                    reviewer=reviewer,
                    subject_id=subject_id,
                    subject_label=subject.label,
                    predicate=predicate,
                    object_id=object_id,
                    object_label=target.label,
                    justification=found.get("justification") or MANUAL,
                    author_id=MATCHER_AUTHOR,
                    author_label="schematerial matcher",
                    comment=comment,
                )
            else:
                row = crosswalk.decide(
                    decision=decision,
                    reviewer=reviewer,
                    subject_id=subject_id,
                    subject_label=subject.label,
                    predicate=predicate,
                    object_id=object_id,
                    object_label=target.label,
                    justification=MANUAL,
                    author_id=reviewer.curie,
                    author_label=reviewer.label,
                    comment=str(body.get("comment") or ""),
                )
        except Refused as error:
            raise HTTPException(400, str(error)) from error
        project.changed(key)
        return row

    @app.get("/api/pairs/{key}/download")
    def download(key: str) -> PlainTextResponse:
        pair = pair_or_404(key)
        return PlainTextResponse(
            project.crosswalk(key).text(),
            media_type="text/tab-separated-values; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{pair.filename}"'},
        )

    # --- ChatGPT sign-in -------------------------------------------------------------

    @app.post("/api/chatgpt/start")
    def chatgpt_start(request: Request) -> dict[str, str]:
        port = app.state.port or request.url.port
        if not port:
            raise HTTPException(500, "the server port is unknown")
        return {"url": account.begin(int(port))}

    @app.get("/auth/callback")
    def chatgpt_callback(request: Request):
        try:
            account.complete(dict(request.query_params))
        except SignInFailed as error:
            return HTMLResponse(_page("Sign-in did not complete", str(error)), status_code=400)
        except Exception as error:  # network trouble; keep the details out of the page
            return HTMLResponse(
                _page(
                    "Sign-in did not complete",
                    f"Something went wrong ({type(error).__name__}). Try again.",
                ),
                status_code=502,
            )
        return RedirectResponse("/?signed_in=1", status_code=303)

    @app.post("/api/chatgpt/sign-out")
    def chatgpt_sign_out() -> dict[str, Any]:
        return {"revoked": account.sign_out(), "account": account.status()}

    @app.post("/api/chatgpt/forget")
    def chatgpt_forget() -> dict[str, Any]:
        account.forget()
        return {"account": account.status()}

    @app.post("/api/chatgpt/disclosure-seen")
    def chatgpt_disclosure() -> dict[str, Any]:
        account.mark_disclosure_seen()
        return {"account": account.status()}

    @app.get("/api/models")
    def models(provider: str = "chatgpt") -> dict[str, Any]:
        backend = backends.get(provider)
        if backend is None:
            raise HTTPException(404, "unknown provider")
        try:
            return {"models": backend.models()}
        except providers.ProviderError as error:
            from schematerial.agent.chat import problem

            return JSONResponse(problem(error), status_code=502)
        except Exception as error:
            return JSONResponse({"type": "error", "message": str(error)}, status_code=502)

    # --- the assistant ---------------------------------------------------------------

    @app.get("/api/pairs/{key}/chat")
    def chat_history(key: str) -> dict[str, Any]:
        pair_or_404(key)
        return {"messages": conversation(key).display}

    @app.delete("/api/pairs/{key}/chat")
    def chat_clear(key: str) -> dict[str, Any]:
        pair_or_404(key)
        conversation(key).clear()
        return {"messages": []}

    @app.post("/api/pairs/{key}/chat")
    def chat(key: str, body: dict[str, Any] = Body(...)) -> StreamingResponse:
        pair_or_404(key)
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "empty message")
        backend = backends.get(str(body.get("provider") or "chatgpt"))
        model = str(body.get("model") or "")
        if backend is None or not model:
            raise HTTPException(400, "choose a provider and a model")
        focus = body.get("focus") if isinstance(body.get("focus"), dict) else None

        def events():
            for event in conversation(key).send(text, backend, model, focus):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

    # --- the interface ---------------------------------------------------------------

    static = files("schematerial").joinpath("static")
    app.mount("/", StaticFiles(directory=str(static), html=True), name="interface")
    return app


def _context(project: Project, key: str):
    from schematerial.agent.tools import Context

    return Context(project, key, author_id="", author_label="")


def _type_payload(item: Type) -> dict[str, Any]:
    return {
        "id": item.id,
        "code": item.code,
        "label": item.label,
        "description": item.description,
        "parents": list(item.parents),
        "iris": list(item.iris),
        "previous": list(item.previous),
        "fields": [_field_payload(entry) for entry in item.fields],
    }


def _field_payload(entry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "code": entry.code,
        "label": entry.label,
        "description": entry.description,
        "data_type": entry.data_type,
        "units": entry.units,
        "multivalued": entry.multivalued,
        "mandatory": entry.mandatory,
        "object_code": entry.object_code,
        "iris": list(entry.iris),
        "previous": list(entry.previous),
    }


def _page(title: str, message: str) -> str:
    return (
        f"<!doctype html><meta charset=utf-8><title>schematerial</title>"
        f"<body style='font-family:system-ui;max-width:40rem;margin:4rem auto'>"
        f"<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>"
        f"<p><a href='/'>Back to schematerial</a></p>"
    )


__all__ = ["COLUMNS", "create_app"]
