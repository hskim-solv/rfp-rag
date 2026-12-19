# Stage 3 평가 지표 반례 테스트 (2026-12-19)

같은 입력으로 수정 전(`74e8380`)과 수정 후 평가 코드를 비교했다.
재현: `PYTHONPATH=. uv run python scripts/stage3_counterexample_probe.py OUT.json`
회귀 테스트: `uv run pytest tests/test_stage3_counterexamples.py`

## 결과 요약

| 반례 | 수정 전 | 수정 후 |
| --- | --- | --- |
| 10문항 중 2문항만 보류가 정답, 모델이 10문항 전부 보류 | `abstention_precision=1.0` | 정밀도 0.2, 재현율 1.0 |
| 모델이 한 번도 보류하지 않음 | 0.0 (미측정과 구분 불가) | 정밀도 미측정(null), 재현율 0.0 |
| 정확히 2문항 보류 | 1.0 | 정밀도 1.0, 재현율 1.0 |
| 시각 문항 0건 | `unsupported_visual_claim_rate=0.0` → 게이트 통과 | 미측정(null), `visual_cases_missing`으로 게이트 실패 |
| 실제 `eval_sets/stage3_holdout/cases.jsonl` | 100문항 중 시각 문항 0건 | 동일(데이터 미변경) |
| 답할 수 있는 질문에 생성기가 보류(오보류) | 정답 문서가 있으면 출처 보존 → `citation_validity=1.0` | 정답 라벨과 무관하게 출처 미보존 → 0.0 |

## 무엇을 고쳤나

1. `stage3_eval._abstention_metrics`: 보류 정밀도(올바른 보류/모델 보류 전체)와 재현율(올바른 보류/보류 정답 문항)을 분리. 분모 0은 `None`.
2. `stage3_eval._unsupported_visual_claim_rate`: 시각 문항 0건이면 `None`. `visual_case_count`를 함께 기록.
3. `stage3_holdout.finalize_stage3_holdout`: 시각 문항 0건이면 `visual_cases_missing`, 미측정 지표는 `<지표>_unmeasured`로 실패. 계약 버전 `v1 → v2`.
4. `stage3_eval`·`evaluate`·`visual_sidecar_regression`: `preserve_generator_abstention_sources`를 `expected_doc_ids`(정답 라벨)에서 읽지 않고 `False`로 고정.

## 한계

- README·case-study에 적힌 Stage 3 수치(`abstention_precision=1.0`, `unsupported_visual_claim_rate=0.0`, `stage3_holdout_quality_complete=true`)는 v1 계약 기준이다. v2 기준 재측정은 유료 API 호출이 필요해 하지 않았다. 현재 홀드아웃은 시각 문항이 0건이라 v2 게이트는 데이터 보강 전까지 통과하지 않는다.
- 3번 반례는 모의 생성기로 재현했다. 실제 모델에서 오보류가 몇 건 있었는지는 원시 예측 파일이 저장소에 없어 확인하지 못했다.
- `stage3_case_builder`는 메타데이터에서 자동 생성한 문항에도 `label_source="manual_blind_label"`을 붙인다. 자동 생성·수동 검수 이력 분리는 이번 변경 범위 밖이며 다음 작업으로 남긴다.
