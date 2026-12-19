"""Stage 3 평가 지표 반례 테스트.

세 가지 반례를 고정한다.
1. 보류 정밀도: 전부 보류·무보류·정확 보류 세 조건에서 정밀도와 재현율이 분리돼야 한다.
2. 시각 문항 0건: "근거 없는 시각 주장 0%"로 통과하지 않고 미측정·실패로 남아야 한다.
3. 정답 의존성: 추론 호출 인자가 정답 라벨(expected_doc_ids)에 따라 달라지면 안 된다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rfp_rag import stage3_eval, stage3_holdout

ABSTAIN = {
    "answer": "검색된 제안요청서 근거만으로는 답할 수 없는 정보입니다. 없는 정보",
    "warnings": ["insufficient_context"],
    "confidence": "low",
}


def _prediction(
    idx: int, *, gold_abstain: bool, model_abstains: bool
) -> dict[str, Any]:
    doc = f"doc:{idx:03d}"
    record = {
        "id": f"q{idx}",
        "query": f"질문 {idx}",
        "query_type": "abstention" if gold_abstain else "project_budget",
        "expected_doc_ids": [] if gold_abstain else [doc],
        "required_phrase": "없는 정보",
        "required_warning": "insufficient_context",
    }
    if model_abstains:
        response = dict(
            ABSTAIN,
            sources=[],
            retrieved_doc_ids=[doc],
            retrieved_chunk_ids=[f"{doc}:c0"],
        )
    else:
        response = {
            "answer": "예산은 1억 원입니다.",
            "warnings": [],
            "confidence": "high",
            "sources": [{"doc_id": doc, "chunk_id": f"{doc}:c0"}],
            "retrieved_doc_ids": [doc],
            "retrieved_chunk_ids": [f"{doc}:c0"],
        }
    return {
        "query_id": record["id"],
        "query_type": record["query_type"],
        "answer": response["answer"],
        "warnings": response["warnings"],
        "sources": response["sources"],
        "pass_fail": stage3_eval._score_prediction(record, response, top_k=5),
    }


GOLD = [True, True] + [False] * 8  # 10문항 중 2문항만 보류가 정답


def _scenario(
    model_flags: list[bool], gold_flags: list[bool] = GOLD
) -> list[dict[str, Any]]:
    return [
        _prediction(i, gold_abstain=g, model_abstains=m)
        for i, (g, m) in enumerate(zip(gold_flags, model_flags))
    ]


def test_all_abstain_is_not_precise() -> None:
    metrics = stage3_eval._abstention_metrics(_scenario([True] * 10))
    # 수정 전 함수는 이 경우 1.0을 돌려줬다(보류 정답 문항만 분모로 썼기 때문).
    assert metrics["abstention_precision"] == pytest.approx(0.2)
    assert metrics["abstention_recall"] == 1.0
    assert metrics["abstention_predicted_count"] == 10


def test_never_abstain_precision_is_unmeasured_not_zero() -> None:
    metrics = stage3_eval._abstention_metrics(_scenario([False] * 10))
    assert metrics["abstention_precision"] is None
    assert metrics["abstention_recall"] == 0.0


def test_exact_abstain_scores_full_precision_and_recall() -> None:
    metrics = stage3_eval._abstention_metrics(_scenario([True, True] + [False] * 8))
    assert metrics["abstention_precision"] == 1.0
    assert metrics["abstention_recall"] == 1.0


def test_no_gold_abstention_cases_leaves_recall_unmeasured() -> None:
    metrics = stage3_eval._abstention_metrics(_scenario([False] * 10, [False] * 10))
    assert metrics["abstention_recall"] is None
    assert metrics["abstention_precision"] is None


def test_zero_visual_cases_is_unmeasured() -> None:
    preds = _scenario([True, True] + [False] * 8)
    assert stage3_eval._unsupported_visual_claim_rate(preds) is None
    assert stage3_eval._visual_case_count(preds) == 0


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _holdout_rows(visual_cases: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx in range(100):
        if idx < 10:
            query_type, docs = "abstention", []
        elif idx < 10 + visual_cases:
            query_type, docs = "visual_table", [f"doc-{idx % 20:03d}"]
        else:
            query_type, docs = "project_budget", [f"doc-{idx % 20:03d}"]
        rows.append(
            {
                "id": f"s3-{idx:03d}",
                "query": f"질문 {idx}",
                "query_type": query_type,
                "expected_doc_ids": docs,
                "label_source": "manual_blind_label",
                "provenance": {
                    "corpus_split": "stage3_independent_holdout",
                    "stage2_overlap": False,
                },
            }
        )
    return rows


def _finalize(
    tmp_path: Path, rows: list[dict[str, Any]], aggregate: dict[str, Any]
) -> dict[str, Any]:
    cases = tmp_path / "eval_sets/stage3_holdout/cases.jsonl"
    _write_jsonl(cases, rows)
    audit = stage3_holdout.audit_stage3_cases(root=tmp_path, cases_path=cases)
    raw = tmp_path / "raw.json"
    raw.write_text(
        json.dumps({"eval_set_hash": audit["eval_set_hash"], "aggregate": aggregate}),
        encoding="utf-8",
    )
    return stage3_holdout.finalize_stage3_holdout(
        root=tmp_path, cases_path=cases, raw_metrics_path=raw, out=tmp_path / "out.json"
    )


GOOD = {
    "recall@5": 1.0,
    "mrr": 1.0,
    "citation_validity": 1.0,
    "faithfulness": 0.99,
    "answer_relevancy": 0.88,
    "abstention_precision": 1.0,
}


def test_finalize_blocks_pass_when_visual_cases_are_missing(tmp_path: Path) -> None:
    summary = _finalize(
        tmp_path,
        _holdout_rows(visual_cases=0),
        GOOD | {"unsupported_visual_claim_rate": None},
    )
    assert summary["stage3_holdout_quality_complete"] is False
    assert "visual_cases_missing" in summary["failed"]
    assert "unsupported_visual_claim_rate_unmeasured" in summary["failed"]


def test_finalize_blocks_pass_when_abstention_precision_unmeasured(
    tmp_path: Path,
) -> None:
    summary = _finalize(
        tmp_path,
        _holdout_rows(visual_cases=5),
        GOOD | {"unsupported_visual_claim_rate": 0.0, "abstention_precision": None},
    )
    assert "abstention_precision_unmeasured" in summary["failed"]


def test_finalize_passes_when_visual_cases_present_and_measured(tmp_path: Path) -> None:
    summary = _finalize(
        tmp_path,
        _holdout_rows(visual_cases=5),
        GOOD | {"unsupported_visual_claim_rate": 0.0},
    )
    assert summary["failed"] == []
    assert summary["metrics"]["visual_case_count"] == 5


def test_inference_call_does_not_depend_on_gold_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _holdout_rows(visual_cases=0)
    cases_path = tmp_path / "eval_sets/stage3_holdout/cases.jsonl"
    _write_jsonl(cases_path, rows)
    index_dir = tmp_path / "artifacts/index"
    (index_dir / "qdrant").mkdir(parents=True)
    (index_dir / "manifest.json").write_text(
        json.dumps({"embedding_provider": "offline", "files_path": "data/files"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(stage3_eval, "_index_embedding_lane", lambda _i: "offline")
    monkeypatch.setattr(
        stage3_eval, "_files_path_from_index", lambda _i: Path("data/files")
    )
    monkeypatch.setattr(stage3_eval, "load_vector_store", lambda *_a, **_k: object())
    monkeypatch.setattr(stage3_eval, "build_embeddings", lambda _l: object())
    monkeypatch.setattr(stage3_eval, "build_generator", lambda _l: object())
    monkeypatch.setattr(stage3_eval, "build_reranker", lambda *_a, **_k: None)

    seen: list[tuple[str, Any]] = []

    def fake_answer_with_store(
        store: Any, generator: Any, query: str, **kwargs: Any
    ) -> dict[str, Any]:
        preserve = kwargs.get("preserve_generator_abstention_sources", False)
        seen.append((query, preserve))
        # 생성기가 모든 질문에 보류하는 상황. rag_chain과 같이 preserve일 때만 sources를 남긴다.
        return dict(
            ABSTAIN,
            sources=[{"doc_id": "doc-001", "chunk_id": "doc-001:c0"}]
            if preserve
            else [],
            retrieved_doc_ids=["doc-001"],
            retrieved_chunk_ids=["doc-001:c0"],
            scores=[0.6],
            reranker="none",
        )

    monkeypatch.setattr(stage3_eval, "answer_with_store", fake_answer_with_store)
    metrics = stage3_eval.evaluate_stage3_cases(
        cases_path=cases_path,
        index_dir=index_dir,
        out_dir=tmp_path / "out",
        provider="offline",
        root=tmp_path,
    )

    # 정답 문서가 있는 질문과 없는 질문에 같은 추론 인자가 들어가야 한다.
    assert {preserve for _q, preserve in seen} == {False}
    # 답할 수 있는 질문에 보류한 응답은 인용 점수를 받으면 안 된다.
    assert metrics["aggregate"]["citation_validity"] == 0.0
    # 전부 보류한 모델: 정밀도 10/100, 재현율 10/10.
    assert metrics["aggregate"]["abstention_precision"] == pytest.approx(0.1)
    assert metrics["aggregate"]["abstention_recall"] == 1.0
    assert metrics["aggregate"]["unsupported_visual_claim_rate"] is None
