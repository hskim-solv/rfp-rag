"""CI와 같은 합성 RFP 코퍼스를 `data/` 아래에 만든다.

`.github/workflows/ci.yml`의 "Create synthetic corpus fixture" 단계와 같은 100건을
만들어, 클론 직후에도 CI와 동일한 조건으로 자격증명 없는 회귀 테스트를 돌릴 수 있게 한다.

    uv run python scripts/make_ci_fixture.py
    uv run python -m pytest -m "not real" -q

합성 코퍼스는 배관(파싱·청킹·검색·평가) 동작만 확인하는 용도다. 실제 RFP 품질
측정은 원본 `data/files`와 실 프로바이더 산출물로만 한다.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

FIELDNAMES = [
    "공고 번호",
    "공고 차수",
    "사업명",
    "사업 금액",
    "발주 기관",
    "공개 일자",
    "입찰 참여 시작일",
    "입찰 참여 마감일",
    "사업 요약",
    "파일형식",
    "파일명",
    "텍스트",
]


def write_fixture(root: Path, count: int = 100) -> Path:
    """`root/data` 아래에 합성 코퍼스를 쓰고 CSV 경로를 돌려준다."""
    data_dir = root / "data"
    files_dir = data_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    csv_path = data_dir / "data_list.csv"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        for idx in range(count):
            suffix = "pdf" if idx >= count - 4 else "hwp"
            filename = f"ci_fixture_{idx:03d}.{suffix}"
            project = (
                "한영대학교 특성화 맞춤형 교육환경 구축 - 트랙운영 학사정보시스템 고도화"
                if idx == 0
                else f"CI 합성 RFP 사업 {idx:03d}"
            )
            issuer = "한영대학" if idx == 0 else f"CI 발주기관 {idx:03d}"
            text = (
                f"{project} 제안요청서 본문. 발주기관은 {issuer}. "
                "평가 기준은 기술능력평가와 가격평가로 구성한다."
            )
            writer.writerow(
                {
                    "공고 번호": f"2026{idx:06d}",
                    "공고 차수": "0",
                    "사업명": project,
                    "사업 금액": str(100_000_000 + idx),
                    "발주 기관": issuer,
                    "공개 일자": "2026-06-17 09:00:00",
                    "입찰 참여 시작일": "2026-06-18 09:00:00",
                    "입찰 참여 마감일": "2026-06-30 17:00:00",
                    "사업 요약": f"{project} 요약",
                    "파일형식": suffix,
                    "파일명": filename,
                    "텍스트": text,
                }
            )
            (files_dir / filename).write_text(text, encoding="utf-8")
    return csv_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="저장소 루트 (기본: 현재 디렉터리)",
    )
    parser.add_argument("--count", type=int, default=100, help="문서 수 (기본: 100)")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="이미 data/data_list.csv가 있어도 덮어쓴다",
    )
    args = parser.parse_args()

    csv_path = args.root / "data" / "data_list.csv"
    if csv_path.exists() and not args.overwrite:
        print(f"{csv_path} 가 이미 있습니다. 덮어쓰려면 --overwrite 를 붙이세요.")
        return 1

    written = write_fixture(args.root, count=args.count)
    print(f"합성 코퍼스 {args.count}건 생성: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
