"""Observe missing evidence, wrong citations and incorrect values independently."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.agent_citation_scope import run, synthetic_agent
from rfp_rag.chunking import Chunk
from rfp_rag.providers import LLMAnswer

QUESTION = "제품 K-80의 납품 기한은?"
CANDIDATES = [(29, "f2"), (29, "f9"), (92, "f2"), (29, "z0")]


def observe(folder: Path, top_k: int, days: int, cite: str) -> dict:
    metadata = {"project_name": "제어반 교체 사업"}
    chunks = [
        Chunk("f9", "doc-17", "17", "제품 K-81의 납품 기한은 29일", metadata.copy()),
        Chunk("f2", "doc-62", "62", "제품 K-80의 납기는 29일", metadata.copy()),
    ]
    with synthetic_agent(folder, chunks=chunks) as (runtime, invoke):
        runtime.top_k = top_k
        text = f"제품 K-80의 납기는 {days}일 [{cite}]"
        invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=[cite])
        state = run(runtime, QUESTION)
        return {
            "top_k": top_k,
            "proposed": text,
            "retrieved": [item["chunk_id"] for item in state["results"]],
            "scores": [round(item["score"], 5) for item in state["results"]],
            "grade": state["grade"],
            "calls": invoke.call_count,
            "outcome": state["outcome"],
            "issue": state.get("verify_issue"),
            "returned": state["answer"]["answer"],
            "sources": [s["chunk_id"] for s in state["answer"]["sources"]],
        }


def inspect_trials(folder: Path, *, reverse: bool = False) -> list[dict]:
    trials = [(k, d, cid) for k in (1, 2) for d, cid in CANDIDATES]
    if reverse:
        trials.reverse()
    output = []
    for top_k, days, cite in trials:
        row = observe(folder, top_k, days, cite)
        # The gold source is known only to this offline diagnostic. One response
        # may simultaneously miss retrieval, cite the wrong ID and give bad days.
        row["diagnostic"] = {
            "gold_retrieved": "f2" in row["retrieved"],
            "cited_retrieved": cite in row["retrieved"],
            "gold_cited": cite == "f2",
            "correct_days": days == 29,
        }
        output.append(row)
    return output


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        print(
            json.dumps(
                {"question": QUESTION, "trials": inspect_trials(Path(tmp))},
                ensure_ascii=False,
                indent=2,
            )
        )
