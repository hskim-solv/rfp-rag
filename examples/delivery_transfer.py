"""Score fixed pairs of scripted claims on separately authored documents."""

from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.agent_citation_scope import run, synthetic_agent
from rfp_rag.chunking import Chunk
from rfp_rag.providers import LLMAnswer

DATA = Path(__file__).resolve().parents[1] / "docs" / "delivery-check"


def probe(folder, documents, question, response):
    chunks = [
        Chunk(cid, f"doc-{n}", str(n), text, {"project_name": "합성 문서"})
        for n, (cid, text) in enumerate(documents.items())
    ]
    with synthetic_agent(folder, chunks=chunks) as (runtime, invoke):
        text, cited = response
        invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=[cited])
        out = run(runtime, question)
        sources = [s["chunk_id"] for s in out["answer"]["sources"]]
        if out["outcome"] == "answered":
            assert sources == [cited] and out["answer"]["answer"] == text
        else:
            assert out["outcome"] == "abstained" and not sources
            assert text not in out["answer"]["answer"]
        return {
            "actual": out["outcome"],
            "retrieved": [r["chunk_id"] for r in out["results"]],
            "issue": out.get("verify_issue"),
            "calls": invoke.call_count,
            "output": out["answer"]["answer"],
            "sources": sources,
        }


def evaluate(folder, dataset):
    raw = (DATA / f"{dataset}.json").read_bytes()
    rows = []
    for row in json.loads(raw):
        for column in ("supported", "unsupported"):
            observed = probe(folder, row["documents"], row["question"], row[column])
            expected = "answered" if column == "supported" else "abstained"
            rows.append(
                {
                    "id": row["id"],
                    "group": row["group"],
                    "claim": column,
                    "expected": expected,
                    "both_retrieved": set(observed["retrieved"])
                    == set(row["documents"]),
                    **observed,
                }
            )
    summary = {}
    for group in sorted({row["group"] for row in rows}):
        part = [row for row in rows if row["group"] == group]
        valid = [r for r in part if r["claim"] == "supported"]
        invalid = [r for r in part if r["claim"] == "unsupported"]
        summary[group] = {
            "both_retrieved": sum(r["both_retrieved"] for r in part),
            "total": len(part),
            "valid": len(valid),
            "over_refused": sum(r["actual"] != r["expected"] for r in valid),
            "invalid": len(invalid),
            "false_accepted": sum(r["actual"] != r["expected"] for r in invalid),
        }
    return {
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "summary": summary,
        "cases": rows,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("transfer", "unseen"), default="unseen")
    parser.add_argument("--summary", action="store_true", help="Omit individual rows")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        report = evaluate(Path(folder), args.dataset)
    if args.summary:
        del report["cases"]
    print(json.dumps(report, ensure_ascii=False, indent=2))
