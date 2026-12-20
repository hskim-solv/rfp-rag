"""Offline budget decisions for a fixed set of synthetic, already authorized documents."""

from __future__ import annotations

import re
from collections.abc import Iterable
from time import perf_counter_ns
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from rfp_rag.chunking import Chunk
from rfp_rag.index_store import SearchResult
from rfp_rag.service.session import OfflineDocuments
from rfp_rag.vector_index import search

QUESTION = "사업 예산은 얼마인가요?"
_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]*)"
_MAX_FIELD_LENGTH = 24
_LINE = re.compile(rf"사업\s*예산\s*[:：]\s*({_NUMBER})\s*원[.]?")
Status = Literal["supported", "missing", "unresolved", "conflict", "incomplete"]


class BudgetQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str = Field(min_length=1, max_length=80)
    question: Literal["사업 예산은 얼마인가요?"]


class Decision(BaseModel):
    status: Status
    amount_krw: int | None = None
    answer: str | None = None
    sources: list[str] = Field(default_factory=list)


def decide(hits: list[SearchResult], expected: frozenset[str]) -> Decision:
    if len(hits) != len(expected) or {h.chunk_id for h in hits} != expected:
        return Decision(status="incomplete")
    values: dict[int, list[str]] = {}
    for hit in hits:
        metadata = hit.metadata
        amount = metadata.get("budget_krw_int")
        raw = metadata.get("budget_raw")
        if raw is not None and raw != "":
            if not isinstance(raw, str):
                return Decision(status="unresolved")
            raw = raw.strip()
            if (
                len(raw) > _MAX_FIELD_LENGTH
                or not re.fullmatch(_NUMBER, raw)
                or int(raw.replace(",", "")) != amount
            ):
                return Decision(status="unresolved")
        if amount is not None:
            if type(amount) is not int or not 0 < amount < 10**_MAX_FIELD_LENGTH:
                return Decision(status="unresolved")
            values.setdefault(amount, []).append(hit.chunk_id + "#registration")
        for n, line in enumerate(hit.text.splitlines(), 1):
            if not re.search(r"사업\s*예산", line):
                continue
            matched = _LINE.fullmatch(line.strip())
            if not matched or len(matched[1]) > _MAX_FIELD_LENGTH:
                return Decision(status="unresolved")
            value = int(matched[1].replace(",", ""))
            values.setdefault(value, []).append(f"{hit.chunk_id}#line{n}")
    if not values:
        return Decision(status="missing")
    if len(values) > 1:
        return Decision(status="conflict")
    amount, sources = next(iter(values.items()))
    return Decision(
        status="supported",
        amount_krw=amount,
        answer=f"사업 예산은 {amount:,}원입니다.",
        sources=sources,
    )


class BudgetIndex:
    """Document-scoped Qdrant stores. A bounded search cannot certify unseen sections."""

    def __init__(self, chunks: Iterable[Chunk], *, limit: int = 20):
        items = list(chunks)
        if len({c.chunk_id for c in items}) != len(items) or limit < 1:
            raise ValueError("unique chunks and a positive limit required")
        self.limit = limit
        self.documents = OfflineDocuments(items)
        self.expected = {
            doc: frozenset(c.chunk_id for c in items if c.doc_id == doc)
            for doc in self.documents.stores
        }

    def lookup(self, query: BudgetQuery) -> list[SearchResult]:
        store = self.documents.stores.get(query.doc_id)
        if store is None:
            return []
        return search(store, query.question, top_k=self.limit)

    def close(self):
        self.documents.close()


def create_budget_app(index: BudgetIndex) -> FastAPI:
    app = FastAPI()

    @app.post("/v1/budget")
    async def answer(
        query: BudgetQuery,
        response: Response,
        x_request_id: Annotated[str, Header(pattern=r"^[A-Za-z0-9_-]{1,64}$")],
    ):
        response.headers["X-Request-ID"] = x_request_id
        response.headers["Cache-Control"] = "no-store"
        started = perf_counter_ns()
        try:
            hits = await run_in_threadpool(index.lookup, query)
            retrieved = perf_counter_ns()
            if any(h.doc_id != query.doc_id for h in hits):
                raise ValueError("scope mismatch")
            result = decide(hits, index.expected.get(query.doc_id, frozenset()))
        except Exception:
            response.status_code = 503
            return {
                "request_id": x_request_id,
                "status": "unavailable",
                "answer": None,
                "elapsed_us": (perf_counter_ns() - started) // 1000,
            }
        return {
            "request_id": x_request_id,
            **result.model_dump(),
            "retrieved": [h.chunk_id for h in hits],
            "retrieval_us": (retrieved - started) // 1000,
            "decision_us": (perf_counter_ns() - retrieved) // 1000,
        }

    return app
