"""Synthetic product/deadline checks through the agent graph, no remote model."""

from argparse import ArgumentParser
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.agent_citation_scope import run, synthetic_agent
from rfp_rag.chunking import Chunk
from rfp_rag.providers import LLMAnswer


def documents(facts):
    return [
        Chunk(
            chunk_id=source,
            doc_id=f"bundle-{seq}",
            csv_row_id=str(seq),
            text=f"제품 {sku}의 납품 기한은 {days}일",
            metadata={"project_name": "납기 실습"},
        )
        for seq, (sku, days, source) in enumerate(facts)
    ]


def evaluate(tmp_path):
    rows = []
    for second in (13, 28):
        # Opaque source handles and repeated days prevent label guessing.
        facts = [("A", 13, "card-91"), ("B", second, "card-07")]
        with synthetic_agent(tmp_path, chunks=documents(facts)) as (runtime, invoke):
            for query_i, claim_i, numeric_error, source_i in product(
                range(2), repeat=4
            ):
                ask, correct_days, _ = facts[query_i]
                claim = facts[claim_i][0]
                cited = facts[source_i][2]
                days = (
                    (28 if correct_days == 13 else 13)
                    if numeric_error
                    else correct_days
                )
                proposed = f"제품 {claim}의 납품 기한은 {days}일 [{cited}]"
                question = f"제품 {ask}의 납품 기한은?"
                invoke.reset_mock()
                invoke.return_value = LLMAnswer(
                    answer=proposed, cited_chunk_ids=[cited]
                )
                result = run(runtime, question)
                # Independent intent table. No expected result is fed to retrieval or generation.
                if query_i != claim_i:
                    expected_issue = "answer_subject"
                elif query_i != source_i:
                    expected_issue = "source_subject"
                elif numeric_error:
                    expected_issue = "delivery_days"
                else:
                    expected_issue = None
                rows.append(
                    {
                        "scenario": "same" if second == 13 else "different",
                        "question": question,
                        "input": {
                            chunk.chunk_id: chunk.text for chunk in documents(facts)
                        },
                        "proposed": proposed,
                        "cited": cited,
                        "retrieved": [r["chunk_id"] for r in result["results"]],
                        "expected_issue": expected_issue,
                        "expected": "answered"
                        if expected_issue is None
                        else "abstained",
                        "actual": result["outcome"],
                        "issue": result.get("verify_issue"),
                        "calls": invoke.call_count,
                        "output": result["answer"]["answer"],
                        "output_sources": [
                            s["chunk_id"] for s in result["answer"]["sources"]
                        ],
                    }
                )
    return rows


def summarize(rows):
    groups = {}
    for issue in (None, "answer_subject", "source_subject", "delivery_days"):
        part = [row for row in rows if row["expected_issue"] == issue]
        groups[issue or "valid"] = {
            "passed": sum(row["expected"] == row["actual"] for row in part),
            "total": len(part),
        }
    return groups


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="Omit individual rows")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        rows = evaluate(Path(folder))
    report = {"summary": summarize(rows)}
    if not args.summary:
        report["cases"] = rows
    print(json.dumps(report, ensure_ascii=False, indent=2))
