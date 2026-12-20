"""One command to compare an offline answer with a source-checked decision."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys
from time import perf_counter_ns

import httpx

from rfp_rag.chunking import Chunk
from rfp_rag.providers import TemplateAnswerGenerator
from rfp_rag.rag_chain import answer_with_store
from rfp_rag.service.budget import BudgetIndex, BudgetQuery, QUESTION, create_budget_app

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "eval_sets/reliability"


def load_index(limit=20):
    notices = json.loads((DATA / "notices.json").read_text())
    return BudgetIndex(
        [
            Chunk(
                f"{name}-{i}",
                name,
                name,
                text,
                {"project_name": name, "budget_krw_int": amount},
            )
            for name, sections in notices.items()
            for i, (text, amount) in enumerate(sections, 1)
        ],
        limit=limit,
    )


async def collect(index):
    traces = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_budget_app(index)),
        base_url="http://local",
    ) as client:
        for name, store in index.documents.stores.items():
            baseline = answer_with_store(
                store,
                TemplateAnswerGenerator(),
                QUESTION,
                top_k=index.limit,
                min_score=0,
            )
            default = answer_with_store(
                store, TemplateAnswerGenerator(), QUESTION, top_k=index.limit
            )
            rid = "rfp-" + name
            body = {"doc_id": name, "question": QUESTION}
            response = await client.post(
                "/v1/budget", json=body, headers={"X-Request-ID": rid}
            )
            response.raise_for_status()
            result = response.json()
            if response.headers["X-Request-ID"] != rid or result["request_id"] != rid:
                raise RuntimeError("request id mismatch")
            if sorted(baseline["retrieved_chunk_ids"]) != sorted(result["retrieved"]):
                raise RuntimeError("candidate mismatch")
            snapshot = {
                hit.chunk_id: {
                    "lines": hit.text.splitlines(),
                    "registration": hit.metadata.get("budget_krw_int"),
                }
                for hit in index.lookup(BudgetQuery(**body))
            }
            if sorted(snapshot) != sorted(result["retrieved"]):
                raise RuntimeError("evidence snapshot changed")
            traces.append(
                {
                    "request": body,
                    "evidence": snapshot,
                    "baseline_context": dict(
                        zip(
                            baseline["retrieved_chunk_ids"],
                            baseline["source_texts"],
                            strict=True,
                        )
                    ),
                    "default_answer": default["answer"],
                    "baseline": baseline["answer"],
                    "baseline_sources": baseline["sources"],
                    "decision": result,
                }
            )
    return traces


def score(traces):
    expected = json.loads((DATA / "expected.json").read_bytes())
    if len(traces) != len(expected) or {t["request"]["doc_id"] for t in traces} != set(
        expected
    ):
        raise ValueError("missing or duplicate notice")
    notices = json.loads((DATA / "notices.json").read_bytes())
    for trace in traces:
        key = trace["request"]["doc_id"]
        status, value = expected[key]
        result = trace["decision"]
        correct = result["status"] == status and result["amount_krw"] == value
        if value is not None:
            matches = re.findall(r"[0-9]+원", trace["baseline"].replace(",", ""))
            old = matches == [f"{value}원"] and bool(trace["baseline_sources"])
            # Resolve citations against raw fixture sections, independently of the decision parser.
            acceptable = set()
            for pos, (text, registered) in enumerate(notices[key], 1):
                if registered == value:
                    acceptable.add(f"{key}-{pos}#registration")
                if text.replace(",", "") == f"사업 예산: {value}원":
                    acceptable.add(f"{key}-{pos}#line3")
            for ref in result["sources"]:
                chunk, sep, part = ref.partition("#")
                evidence = trace["evidence"].get(chunk)
                if not sep or not evidence:
                    correct = False
                    continue
                if part == "registration":
                    correct = correct and evidence["registration"] == value
                elif re.fullmatch(r"line[1-9][0-9]*", part):
                    n = int(part[4:])
                    correct = (
                        correct
                        and n <= len(evidence["lines"])
                        and evidence["lines"][n - 1].replace(",", "")
                        == f"사업 예산: {value}원"
                    )
                else:
                    correct = False
            correct = (
                correct
                and len(result["sources"]) == len(acceptable)
                and set(result["sources"]) == acceptable
                and result["answer"] == f"사업 예산은 {value:,}원입니다."
                and bool(result["sources"])
            )
        else:
            old = "없는 정보" in trace["baseline"]
            correct = correct and not result["sources"] and result["answer"] is None
        actual = trace["default_answer"]
        default_ok = (
            "없는 정보" in actual
            if value is None
            else re.findall(r"[0-9]+원", actual.replace(",", "")) == [f"{value}원"]
        )
        trace.update(
            default_ok=default_ok,
            expected=status,
            expected_amount=value,
            baseline_ok=old,
            decision_ok=correct,
        )


async def serving_probe(trace, proxy, mode):
    """Optional loopback-only correlation probe. Never use fake tokens as the RAG answer."""
    rid = trace["decision"]["request_id"]
    headers = {"X-Request-ID": rid}
    started = perf_counter_ns()
    first = asyncio.Event()
    observed = {}

    async def tap(scope, receive, send):
        async def inspect(event):
            if event["type"] == "http.response.start":
                observed["request_id"] = dict(event["headers"])[
                    b"x-request-id"
                ].decode()
                observed["http_status"] = event["status"]
            await send(event)
            if not first.is_set() and event.get("body", b"").startswith(b"data:"):
                observed["first_sse_us"] = (perf_counter_ns() - started) // 1000
                first.set()
                if mode == "cancel":
                    # Pause precisely at the first data handoff, then cancel from the client.
                    await asyncio.Event().wait()

        await proxy(scope, receive, inspect)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=tap), base_url="http://local"
    ) as client:
        body = {
            "prompt": trace["request"]["question"] + "\n" + trace["decision"]["answer"],
            "stream": True,
            "max_tokens": 2,
        }
        url = "/v1/completions" if mode != "error" else "/missing"
        task = asyncio.create_task(client.post(url, json=body, headers=headers))
        if mode == "cancel":
            try:
                await asyncio.wait_for(first.wait(), 3)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if not task.cancelled():
                raise RuntimeError("client cancellation not observed")
            state = "client_cancelled"
        else:
            response = await asyncio.wait_for(task, timeout=3)
            if mode == "success" and (
                response.status_code != 200
                or b"[DONE]" not in response.content
                or not first.is_set()
            ):
                raise RuntimeError("unexpected stream")
            if mode == "error" and response.status_code != 404:
                raise RuntimeError("expected missing endpoint")
            state = "done" if response.status_code == 200 else "not_found"
    return {
        **observed,
        "mode": mode,
        "status": state,
        "client_us": (perf_counter_ns() - started) // 1000,
    }


async def collect_bridge(index, evidence, proxy):
    """Run the same correlation checks with a supplied local ASGI app."""
    result = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_budget_app(index)),
        base_url="http://local",
    ) as local:
        for mode in ("cancel", "error", "success"):
            rid = "rfp-lake-" + mode
            request = {"question": QUESTION, "doc_id": "lake"}
            decision = (
                await local.post(
                    "/v1/budget", json=request, headers={"X-Request-ID": rid}
                )
            ).json()
            trace = {"request": request, "decision": decision, "evidence": evidence}
            trace["transport"] = await serving_probe(trace, proxy, mode)
            if decision["request_id"] != trace["transport"]["request_id"]:
                raise RuntimeError("join failed")
            result.append(trace)
    return result


async def bridge(index, evidence):
    """Import existing sibling mock scripts read-only. No external endpoints."""
    lab = ROOT.parent / "vllm-serving-lab/scripts"
    if not (lab / "pii_proxy.py").is_file():
        raise FileNotFoundError(
            "sibling vllm-serving-lab checkout required for --bridge"
        )
    sys.path.insert(0, str(lab))
    try:
        import mock_server
        import pii_proxy
    finally:
        sys.path.pop(0)
    server = mock_server.serve(0, ttft_ms=5, itl_ms=2)
    proxy = pii_proxy.create_app(
        f"http://127.0.0.1:{server.server_port}", transport=httpx.AsyncHTTPTransport()
    )
    try:
        return await collect_bridge(index, evidence, proxy)
    finally:
        server.shutdown()
        server.server_close()


async def run(with_bridge=False):
    for line in (DATA / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((DATA / name).read_bytes()).hexdigest() != digest:
            raise ValueError(name)
    index = load_index()
    try:
        traces = await collect(index)
        score(traces)
        return {
            "cases": traces,
            "bridge": await bridge(
                index,
                next(t["evidence"] for t in traces if t["request"]["doc_id"] == "lake"),
            )
            if with_bridge
            else [],
        }
    finally:
        index.close()


if __name__ == "__main__":
    output = asyncio.run(run("--bridge" in sys.argv))
    if "--summary" in sys.argv:
        cases = output["cases"]
        for row in cases:
            d = row["decision"]
            print(d["request_id"], d["status"], d["answer"], d["retrieved"])
        for key in ("default_ok", "baseline_ok", "decision_ok"):
            print(key, sum(c[key] for c in cases), "/", len(cases))
        for r in output["bridge"]:
            print(r["transport"])
    else:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    if not all(t["decision_ok"] for t in output["cases"]):
        raise SystemExit("decision mismatch")
