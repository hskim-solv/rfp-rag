"""Regression test for an offline explanation of retrieval vs generation."""

from examples.delivery_trace import inspect_trials


def test_cause_is_not_inferred_from_the_last_verifier_code(tmp_path):
    rows = inspect_trials(tmp_path)
    assert list(reversed(inspect_trials(tmp_path, reverse=True))) == rows
    for row in rows:
        assert row["grade"] == "sufficient"
        assert row["retrieved"] == (["f9"] if row["top_k"] == 1 else ["f9", "f2"])
        if (
            row["top_k"] == 2
            and row["diagnostic"]["gold_cited"]
            and row["diagnostic"]["correct_days"]
        ):
            assert row["outcome"] == "answered" and row["sources"] == ["f2"]
            assert row["calls"] == 1
        else:
            assert row["outcome"] == "abstained" and row["sources"] == []
            assert row["calls"] == 2
    miss, wrong, value = rows[1], rows[5], rows[6]
    assert miss["proposed"] == wrong["proposed"]
    assert miss["issue"] == wrong["issue"] == "source_subject"
    assert not miss["diagnostic"]["gold_retrieved"]
    assert wrong["diagnostic"]["gold_retrieved"]
    assert not wrong["diagnostic"]["gold_cited"]
    assert value["issue"] == "delivery_days" and value["diagnostic"]["gold_cited"]
    assert not value["diagnostic"]["correct_days"]
    assert rows[7]["issue"] == "invalid_citation"
