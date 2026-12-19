"""P1 반례 탐침: 같은 입력으로 수정 전후 평가 코드를 비교한다.

사용: (rfp-rag 저장소 루트에서) PYTHONPATH=. uv run python scripts/stage3_counterexample_probe.py OUT.json
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from rfp_rag import stage3_eval, stage3_holdout

ABSTAIN = {
    "answer": "검색된 제안요청서 근거만으로는 답할 수 없는 정보입니다. 없는 정보",
    "warnings": ["insufficient_context"],
    "confidence": "low",
}


def _pred(idx: int, gold_abstain: bool, model_abstains: bool) -> dict[str, Any]:
    doc = f"doc:{idx:03d}"
    record = {
        "id": f"q{idx}",
        "query": f"질문 {idx}",
        "query_type": "abstention" if gold_abstain else "project_budget",
        "expected_doc_ids": [] if gold_abstain else [doc],
        "required_phrase": "없는 정보",
        "required_warning": "insufficient_context",
        "label_source": "manual_blind_label",
    }
    if model_abstains:
        response = dict(
            ABSTAIN,
            sources=[],
            retrieved_doc_ids=[doc],
            retrieved_chunk_ids=[f"{doc}:c0"],
            scores=[0.5],
        )
    else:
        response = {
            "answer": "예산은 1억 원입니다.",
            "warnings": [],
            "confidence": "high",
            "sources": [{"doc_id": doc, "chunk_id": f"{doc}:c0"}],
            "retrieved_doc_ids": [doc],
            "retrieved_chunk_ids": [f"{doc}:c0"],
            "scores": [0.9],
        }
    pass_fail = stage3_eval._score_prediction(record, response, top_k=5)
    return {
        "query_id": record["id"],
        "query_type": record["query_type"],
        "expected_doc_ids": record["expected_doc_ids"],
        "answer": response["answer"],
        "warnings": response["warnings"],
        "confidence": response["confidence"],
        "sources": response["sources"],
        "pass_fail": pass_fail,
    }


def _scenario(
    model_abstain_flags: list[bool], gold_flags: list[bool]
) -> list[dict[str, Any]]:
    return [
        _pred(i, g, m) for i, (g, m) in enumerate(zip(gold_flags, model_abstain_flags))
    ]


def _abstention_view(preds: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "abstention_precision": stage3_eval._abstention_precision(preds)
    }
    metrics_fn = getattr(stage3_eval, "_abstention_metrics", None)
    if metrics_fn is not None:
        out.update(metrics_fn(preds))
    return out


def abstention_cases() -> dict[str, Any]:
    gold = [True, True] + [False] * 8  # 10문항 중 2문항만 보류가 정답
    return {
        "all_abstain(10/10)": _abstention_view(_scenario([True] * 10, gold)),
        "never_abstain(0/10)": _abstention_view(_scenario([False] * 10, gold)),
        "exact_abstain(2/10)": _abstention_view(
            _scenario([True, True] + [False] * 8, gold)
        ),
        "no_gold_abstention_cases": _abstention_view(
            _scenario([False] * 10, [False] * 10)
        ),
    }


def visual_cases(root: Path) -> dict[str, Any]:
    gold = [True, True] + [False] * 8
    preds = _scenario([True, True] + [False] * 8, gold)
    real_rows = [
        json.loads(line)
        for line in (root / "eval_sets/stage3_holdout/cases.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    real_visual = sum(
        1
        for r in real_rows
        if r.get("query_type") == "visual_table" or r.get("expected_visual_record_ids")
    )
    return {
        "zero_visual_predictions_rate": stage3_eval._unsupported_visual_claim_rate(
            preds
        ),
        "real_holdout_visual_case_count": real_visual,
        "real_holdout_query_count": len(real_rows),
    }


def finalize_gate(root: Path, aggregate_overrides: dict[str, Any]) -> dict[str, Any]:
    """실제 cases.jsonl과 같은 eval_set_hash를 가진 원시 지표로 최종 게이트를 돌린다."""
    audit = stage3_holdout.audit_stage3_cases(root=root)
    aggregate = {
        "recall@5": 1.0,
        "mrr": 1.0,
        "citation_validity": 1.0,
        "faithfulness": 0.99,
        "answer_relevancy": 0.88,
    }
    aggregate.update(aggregate_overrides)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        raw = tmp_root / "raw.json"
        raw.write_text(
            json.dumps(
                {"eval_set_hash": audit["eval_set_hash"], "aggregate": aggregate}
            ),
            encoding="utf-8",
        )
        # 지원 문서 쓰기를 tmp로 돌리기 위해 cases 복사
        cases_dst = tmp_root / "eval_sets/stage3_holdout/cases.jsonl"
        cases_dst.parent.mkdir(parents=True)
        cases_dst.write_text(
            (root / "eval_sets/stage3_holdout/cases.jsonl").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        summary = stage3_holdout.finalize_stage3_holdout(
            root=tmp_root, raw_metrics_path=raw, out=tmp_root / "out.json"
        )
    return {
        "complete": summary["stage3_holdout_quality_complete"],
        "failed": summary["failed"],
        "unsupported_visual_claim_rate": summary["metrics"].get(
            "unsupported_visual_claim_rate"
        ),
        "abstention_precision": summary["metrics"].get("abstention_precision"),
    }


def answer_dependency() -> dict[str, Any]:
    """같은 질문·같은 생성기 출력에서 정답 라벨만 바꿨을 때 추론 입력·채점이 달라지는가."""
    seen_kwargs: list[dict[str, Any]] = []

    def fake_answer_with_store(store, generator, query, **kwargs):  # noqa: ANN001
        seen_kwargs.append(
            {
                k: v
                for k, v in kwargs.items()
                if k == "preserve_generator_abstention_sources"
            }
        )
        preserve = bool(kwargs.get("preserve_generator_abstention_sources", False))
        doc = "doc:001"
        # rag_chain.abstention_response와 같은 규칙: preserve일 때만 sources를 남긴다
        return dict(
            ABSTAIN,
            sources=[{"doc_id": doc, "chunk_id": f"{doc}:c0"}] if preserve else [],
            retrieved_doc_ids=[doc],
            retrieved_chunk_ids=[f"{doc}:c0"],
            scores=[0.6],
            reranker="none",
        )

    # 평가 루프의 호출부만 떼어 재현: stage3_eval.evaluate_stage3_cases 안의 인자 구성을 그대로 따른다
    import inspect

    src = inspect.getsource(stage3_eval.evaluate_stage3_cases)
    gold_dependent = (
        'record.get("expected_doc_ids")'
        in src.split("preserve_generator_abstention_sources")[1][:80]
        if "preserve_generator_abstention_sources" in src
        else False
    )

    results = {}
    for label, expected in (("gold_has_docs", ["doc:001"]), ("gold_no_docs", [])):
        record = {
            "id": "q",
            "query": "예산 알려줘",
            "query_type": "project_budget",
            "expected_doc_ids": expected,
            "label_source": "manual_blind_label",
        }
        kwargs = {}
        if gold_dependent:
            kwargs["preserve_generator_abstention_sources"] = bool(
                record.get("expected_doc_ids")
            )
        resp = fake_answer_with_store(None, None, record["query"], **kwargs)
        score_record = dict(
            record, expected_doc_ids=["doc:001"]
        )  # 채점은 같은 정답으로
        pf = stage3_eval._score_prediction(score_record, resp, top_k=5)
        results[label] = {
            "preserve_flag_passed": kwargs.get(
                "preserve_generator_abstention_sources", "not_passed"
            ),
            "sources_count": len(resp["sources"]),
            "citation_validity_on_false_abstention": pf.get("citation_validity"),
        }
    return {"eval_call_reads_gold_label": gold_dependent, "runs": results}


def main() -> None:
    root = Path(".").resolve()
    report = {
        "abstention": abstention_cases(),
        "visual": visual_cases(root),
        "finalize_gate_real_cases": {
            "all_abstain_metrics(precision_as_reported)": finalize_gate(
                root,
                {
                    "unsupported_visual_claim_rate": stage3_eval._unsupported_visual_claim_rate(
                        []
                    ),
                    "abstention_precision": stage3_eval._abstention_precision(
                        _scenario([True] * 10, [True, True] + [False] * 8)
                    ),
                },
            ),
        },
        "answer_dependency": answer_dependency(),
    }
    out = Path(sys.argv[1])
    out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
