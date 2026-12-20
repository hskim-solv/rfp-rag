"""Opt-in, single-event-loop document sessions. Authentication is injected by the host."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import Receive, Scope, Send

from rfp_rag.chunking import Chunk
from rfp_rag.guardrails import check_question_guardrails
from rfp_rag.providers import LexicalHashEmbeddings, TemplateAnswerGenerator
from rfp_rag.rag_chain import answer_with_store
from rfp_rag.vector_index import build_vector_store

from .app import Source, _sse_event


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=1000)


class Answer(BaseModel):
    answer: str
    sources: list[Source]
    retrieved_doc_ids: list[str]
    retrieved_chunk_ids: list[str]


class OfflineDocuments:
    """Use one immutable in-memory index per document, selected before retrieval."""

    def __init__(self, chunks: Iterable[Chunk]):
        groups: dict[str, list[Chunk]] = {}
        for chunk in chunks:
            groups.setdefault(chunk.doc_id, []).append(chunk)
        self.stores = {
            key: build_vector_store(group, LexicalHashEmbeddings(), None, "offline")
            for key, group in groups.items()
        }

    def __call__(self, doc_id: str, question: str) -> Answer:
        raw = answer_with_store(
            self.stores[doc_id], TemplateAnswerGenerator(), question
        )
        return Answer.model_validate(raw)

    def close(self) -> None:
        for store in self.stores.values():
            store.client.close()


@dataclass
class _Grant:
    # A fresh object for every grant prevents reuse after revoke + regrant.
    last: tuple[str, Answer] | None = None


class SessionService:
    """All grant changes, lookups and commits run on the serving loop."""

    def __init__(self, generate: Callable[[str, str], Answer]):
        self.generate = generate
        self._grants: dict[tuple[str, str], _Grant] = {}

    def grant(self, session: str, doc_id: str) -> None:
        self._grants.setdefault((session, doc_id), _Grant())

    def revoke(self, session: str, doc_id: str) -> None:
        old = self._grants.pop((session, doc_id), None)
        if old is not None:
            old.last = None

    def current(self, session: str, doc_id: str) -> _Grant | None:
        return self._grants.get((session, doc_id))


class _Delivery(Response):
    """Recheck even after ASGI response.start or the SSE status has yielded."""

    def __init__(
        self,
        service: SessionService,
        session: str,
        doc_id: str,
        grant: _Grant,
        question: str | None,
        stream: bool,
    ):
        super().__init__(
            media_type="text/event-stream" if stream else "application/json",
            headers={"Cache-Control": "private, no-store"},
        )
        del self.headers["content-length"]
        self.service, self.session, self.doc_id = service, session, doc_id
        self.grant, self.question, self.stream = grant, question, stream

    def valid(self) -> bool:
        return self.service.current(self.session, self.doc_id) is self.grant

    async def resolve(self) -> tuple[str, dict]:
        if not self.valid():
            return "revoked", {}
        last = self.grant.last
        if self.question is None:
            return (
                ("previous", last[1].model_dump(mode="json")) if last else ("empty", {})
            )
        if last and last[0] == self.question:
            return "cached", last[1].model_dump(mode="json")
        try:
            answer = await run_in_threadpool(
                self.service.generate, self.doc_id, self.question
            )
            if any(doc != self.doc_id for doc in answer.retrieved_doc_ids) or any(
                s.doc_id != self.doc_id for s in answer.sources
            ):
                return "unavailable", {}
            if not self.valid():
                return "revoked", {}
            self.grant.last = (self.question, answer)
            return "generated", answer.model_dump(mode="json")
        except Exception:
            # Upstream exceptions can contain source text.
            return "unavailable", {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def start(status: int) -> None:
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": self.raw_headers,
                }
            )

        if self.stream:
            await start(200)
            await send(
                {
                    "type": "http.response.body",
                    "body": _sse_event("status", {"status": "started"}).encode(),
                    "more_body": True,
                }
            )
        state, payload = await self.resolve()
        if not self.stream:
            await start(
                {"revoked": 403, "empty": 404, "unavailable": 503}.get(state, 200)
            )
        # No suspension between the last authorization decision and handing
        # bytes to ASGI. Already handed-off bytes cannot be recalled.
        if not self.valid():
            state, payload = "revoked", {}
        data = {"state": state, **payload}
        if self.stream:
            body = _sse_event("final" if payload else "error", data).encode()
        else:
            body = JSONResponse(data).body
        await send({"type": "http.response.body", "body": body, "more_body": False})


def create_session_app(
    service: SessionService, identity: Callable[[Request], str | None]
) -> FastAPI:
    """A separate app: never mount the unscoped demo routes alongside these routes."""
    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse(
            {"state": "invalid"}, status_code=422, headers={"Cache-Control": "no-store"}
        )

    def delivery(
        request: Request, doc_id: str, question: str | None, stream: bool = False
    ):
        session = identity(request)
        grant = service.current(session, doc_id) if session else None
        if not session or grant is None:
            raise HTTPException(403, "denied", headers={"Cache-Control": "no-store"})
        if question is not None and not check_question_guardrails(question).allowed:
            raise HTTPException(400, "blocked", headers={"Cache-Control": "no-store"})
        return _Delivery(service, session, doc_id, grant, question, stream)

    @app.post("/v1/answer")
    async def answer(request: Request, body: Question):
        return delivery(request, body.doc_id, body.question)

    @app.post("/v1/answer/stream")
    async def stream(request: Request, body: Question):
        return delivery(request, body.doc_id, body.question, True)

    @app.get("/v1/previous/{doc_id}")
    async def previous(request: Request, doc_id: str):
        return delivery(request, doc_id, None)

    return app
