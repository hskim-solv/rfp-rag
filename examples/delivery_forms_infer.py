"""Read only unlabelled requests. One real retrieval/graph run per policy."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from examples.agent_citation_scope import run, synthetic_agent
from rfp_rag.agent.delivery_forms import DeliveryFormRuntime
from rfp_rag.chunking import Chunk
from rfp_rag.providers import LLMAnswer


def predict(request: dict, folder: Path) -> dict:
    if set(request) != {"question", "documents", "text", "citation", "k"}:
        raise ValueError("unexpected input fields")
    docs = request["documents"]
    if len(docs) != 2 or request["k"] not in (1, 2):
        raise ValueError("expected two documents and k=1 or k=2")
    chunks = [
        Chunk(key, f"doc-{i}", str(i), body, {"project_name": "합성 문서"})
        for i, (key, body) in enumerate(docs.items())
    ]
    pair = {}
    with synthetic_agent(folder, chunks=chunks) as (baseline, invoke):
        baseline.top_k = request["k"]
        for policy, runtime in [
            ("base", baseline),
            ("forms", DeliveryFormRuntime(**vars(baseline))),
        ]:
            invoke.reset_mock()
            invoke.return_value = LLMAnswer(
                answer=request["text"], cited_chunk_ids=[request["citation"]]
            )
            state = run(runtime, request["question"])
            if state.get("__interrupt__") or runtime.reports_dir.exists():
                raise RuntimeError("unexpected report action")
            answer = state["answer"]
            sources = [s["chunk_id"] for s in answer["sources"]]
            received = state["outcome"] == "answered"
            if received:
                if answer["answer"] != request["text"] or sources != [
                    request["citation"]
                ]:
                    raise RuntimeError("returned text or citation changed")
            elif (
                state["outcome"] != "abstained"
                or sources
                or request["text"] in answer["answer"]
            ):
                raise RuntimeError("unsafe refusal or unexpected outcome")
            pair[policy] = {
                "ranking": [r["chunk_id"] for r in state["results"]],
                "answered": received,
                "sources": sources,
                "issue": state.get("verify_issue"),
                "calls": invoke.call_count,
            }
    if pair["base"]["ranking"] != pair["forms"]["ranking"]:
        raise RuntimeError("ranking mismatch")
    return pair


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        json.dump([predict(r, Path(tmp)) for r in json.load(sys.stdin)], sys.stdout)
