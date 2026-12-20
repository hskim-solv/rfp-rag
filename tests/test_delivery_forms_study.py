"""Independent checks on split integrity, inputs and measurement counts."""

from collections import Counter
from copy import deepcopy
import hashlib
import json

import pytest

from examples.delivery_forms_cases import build
from examples.delivery_forms_infer import predict as infer
from examples.delivery_forms_review import DOCS, grade, predict, prepare, verify_inputs
from examples.delivery_transfer import DATA


def test_cases_and_prediction_boundary(tmp_path):
    verify_inputs()
    cases = build()
    earlier = [
        case
        for fname in ("transfer.json", "unseen.json")
        for case in json.loads((DATA / fname).read_text())
    ]
    assert len({c["question"] for c in cases}) == 32
    assert not {c["question"] for c in cases} & {c["question"] for c in earlier}
    assert not {v for c in cases for v in c["documents"].values()} & {
        v for c in earlier for v in c["documents"].values()
    }
    assert len({v for c in cases for v in c["documents"].values()}) == 64
    for group in ("names", "tables"):
        mutations = Counter(c["mutation"] for c in cases if c["group"] == group)
        assert mutations == {"quantity": 3, "source": 3, "item": 3, "unit": 3}
    records = prepare(cases)
    assert len(records) == 128
    for _, _, request in records:
        assert set(request) == {"question", "documents", "text", "citation", "k"}
    for bad in ("id", "expected", "source", "supported", "group"):
        with pytest.raises(ValueError, match="unexpected input"):
            infer({**records[0][2], bad: True}, tmp_path)


def test_bad_split_stops_before_scoring():
    control = build()
    for field in ("id", "documents"):
        changed = deepcopy(control)
        changed[2][field] = changed[0][field]
        with pytest.raises(ValueError):
            prepare(changed)
    changed = deepcopy(control)
    for x in changed[0]["candidates"]:
        x["supported"] = True
    with pytest.raises(ValueError):
        prepare(changed)
    with pytest.raises(ValueError):
        prepare(control[:-1])


def test_reverse_replay_and_detect_rank_or_source_drift():
    # Invert the inference order, then restore only the case order used for printing.
    cases = build()
    records = prepare(cases)
    results = predict([r[2] for r in reversed(records)])[::-1]
    report = grade(cases, records, results)
    data = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode()
    assert (
        hashlib.sha256(data).hexdigest()
        == (DOCS / "report.sha256").read_text().split()[0]
    )
    assert all(report["conditions"].values())
    assert report["panels"]["tables_k1"]["scores"]["forms"]["retrieved"] == 11
    boundary = report["panels"]["exploration_k2"]["scores"]["forms"]
    assert (boundary["false_accepted"], boundary["valid_refused"]) == (2, 3)
    # A trial with a changed candidate ranking or suppressed sources cannot be compared.
    corrupted = deepcopy(results)
    next(p for p in corrupted if len(p["forms"]["ranking"]) == 2)["forms"][
        "ranking"
    ].reverse()
    with pytest.raises(ValueError, match="retrieval changed"):
        grade(cases, records, corrupted)
    corrupted = deepcopy(results)
    next(p for p in corrupted if p["forms"]["answered"])["forms"]["sources"] = []
    with pytest.raises(ValueError, match="source"):
        grade(cases, records, corrupted)
