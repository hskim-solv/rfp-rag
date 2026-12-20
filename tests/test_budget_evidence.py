import asyncio
from copy import deepcopy

import httpx
import pytest

from rfp_rag.reliability_demo import load_index, run, score
from rfp_rag.service.budget import QUESTION, BudgetQuery, create_budget_app, decide
from rfp_rag.index_store import SearchResult


def test_locked_oracle_and_bad_source():
    rows = asyncio.run(run())["cases"]
    assert len(rows) == 12
    assert all(row["decision_ok"] for row in rows)
    assert sum(row["baseline_ok"] for row in rows) == 4
    altered = deepcopy(rows)
    altered[0]["decision"]["sources"] = ["absent#line3"]
    score(altered)
    assert not altered[0]["decision_ok"]
    repeated = deepcopy(rows)
    sources = repeated[0]["decision"]["sources"]
    sources.append(sources[0])
    score(repeated)
    assert not repeated[0]["decision_ok"]


@pytest.mark.parametrize(
    "raw", [False, 0, [], pytest.param("9" * 4600, id="oversized"), "123.0", "  "]
)
def test_invalid_registration_cannot_confirm_a_matching_body(raw):
    hit = SearchResult(
        "x",
        "D",
        "r",
        1.0,
        "사업 예산: 123원",
        {"budget_krw_int": 123, "budget_raw": raw},
    )
    result = decide([hit], frozenset({"x"}))
    assert result.status == "unresolved"
    assert result.answer is None and not result.sources


@pytest.mark.parametrize("raw", ["123,000", " 123000 ", "", None])
def test_registration_string_or_missing_raw_field(raw):
    hit = SearchResult(
        "x", "D", "r", 1.0, "", {"budget_krw_int": 123000, "budget_raw": raw}
    )
    result = decide([hit], frozenset({"x"}))
    assert result.status == "supported"
    assert result.sources == ["x#registration"]


@pytest.mark.parametrize(
    ("text", "registered", "status"),
    [
        ("사업 예산: 300원", 301, "conflict"),
        ("사업 예산: 300원", 300, "supported"),
        ("사업 예산: 300원\n사업 예산: 200원", None, "conflict"),
        ("사업 예산: 1,20원", 120, "unresolved"),
        ("사업 예산: 300원\n사업 예산: 미정", 300, "unresolved"),
        ("입찰 보증금: 300원", None, "missing"),
        ("사업 예산: 300원", True, "unresolved"),
        ("", 10**24, "unresolved"),
    ],
)
def test_exact_field(text, registered, status):
    hit = SearchResult("x", "D", "r", 1.0, text, {"budget_krw_int": registered})
    result = decide([hit], frozenset({"x"}))
    assert result.status == status
    assert (result.answer is not None) == (status == "supported")


def test_incomplete_even_if_top_hit_looks_valid():
    idx = load_index(limit=1)
    try:
        hits = idx.lookup(BudgetQuery(doc_id="tower", question=QUESTION))
        assert len(hits) == 1
        assert decide(hits, idx.expected["tower"]).status == "incomplete"
        assert decide(hits, idx.expected["tower"]).answer is None
    finally:
        idx.close()


def test_error_and_request_id(monkeypatch):
    async def exercise(index):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_budget_app(index)),
            base_url="http://local",
        ) as c:
            body = {"doc_id": "lake", "question": QUESTION}
            assert (await c.post("/v1/budget", json=body)).status_code == 422

            def fail(query):
                raise RuntimeError("private text")

            monkeypatch.setattr(index, "lookup", fail)
            res = await c.post(
                "/v1/budget", json=body, headers={"X-Request-ID": "req-123"}
            )
            assert res.status_code == 503 and "private text" not in res.text
            assert res.json()["request_id"] == res.headers["X-Request-ID"] == "req-123"

    index = load_index()
    try:
        asyncio.run(exercise(index))
    finally:
        index.close()


def test_correlated_requests_survive_cancel_and_error():
    from rfp_rag.reliability_demo import collect, collect_bridge

    async def local_proxy(scope, receive, send):
        # Only the transport is stubbed. Never depend on saved traces or another checkout.
        rid = dict(scope["headers"])[b"x-request-id"]
        missing = scope["path"] == "/missing"
        await send(
            {
                "type": "http.response.start",
                "status": 404 if missing else 200,
                "headers": [(b"x-request-id", rid)],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": b"" if missing else b"data: [DONE]\n\n",
            }
        )

    async def exercise():
        index = load_index()
        try:
            rows = await collect(index)
            score(rows)
            assert all(row["decision_ok"] for row in rows)
            evidence = next(
                t["evidence"] for t in rows if t["request"]["doc_id"] == "lake"
            )
            return await collect_bridge(index, evidence, local_proxy)
        finally:
            index.close()

    states = []
    ids = set()
    for row in asyncio.run(exercise()):
        d = row["decision"]
        t = row["transport"]
        assert d["request_id"] == t["request_id"] and t["request_id"] not in ids
        ids.add(t["request_id"])
        assert row["evidence"]["lake-1"]["lines"][2] == "사업 예산: 512,000원"
        assert "lake-1#line3" in d["sources"] and "512,000원" in d["answer"]
        assert t["client_us"] >= t.get("first_sse_us", 0) >= 0
        states.append(t["status"])
    assert states == ["client_cancelled", "not_found", "done"]
