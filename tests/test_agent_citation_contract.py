"""End-to-end agent tests using a local vector index and scripted model output."""

import pytest

from examples.agent_citation_scope import QUESTION, run, synthetic_agent
from rfp_rag.providers import LLMAnswer, TemplateAnswerGenerator


@pytest.fixture
def agent(tmp_path):
    with synthetic_agent(tmp_path) as pair:
        yield pair


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("A 납품 기한은 10일 [Z]", ["Z"]),
        ("A 납품 기한은 10일", []),
        ("A 납품 기한은 10일 [A]", ["A", "Z"]),
        ("A 납품 기한은 10일 [B]", ["A"]),
        ("A 납품 기한은 10일 [Z]", ["A"]),
        ("A 납품 기한은 10일 [ Z ]", ["A"]),
        ("A 납품 기한은 10일 [A, Z]", ["A"]),
        ("A 납품 기한은 10일 [A]", []),
        (" ", ["A"]),
    ],
)
def test_invalid_claims_retry_once_then_abstain_before_save(agent, text, ids):
    runtime, invoke = agent
    invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=ids)
    out = run(runtime, QUESTION + " 보고서로 저장해줘")
    assert out["outcome"] == "abstained"
    assert out["regenerated"] and not out["verify_ok"]
    assert invoke.call_count == 2
    assert set(out["answer"]["retrieved_chunk_ids"]) == {"A", "B"}
    assert out["answer"]["sources"] == out["answer"]["source_texts"] == []
    assert "__interrupt__" not in out
    assert not runtime.reports_dir.exists()


@pytest.mark.parametrize("inline", [True, False])
def test_only_cited_source_is_returned_and_checked_against_search(agent, inline):
    runtime, invoke = agent
    invoke.return_value = LLMAnswer(
        answer="A 납품 기한은 10일" + (" [A]" if inline else ""),
        cited_chunk_ids=["A", "A"],
    )
    out = run(runtime)
    answer = out["answer"]
    assert out["outcome"] == "answered" and invoke.call_count == 1
    assert {r["chunk_id"] for r in out["results"]} == {"A", "B"}
    assert [s["chunk_id"] for s in answer["sources"]] == ["A"]
    assert len(answer["source_texts"]) == 1
    assert answer["source_texts"][0].startswith("[A]")
    answer["sources"][0]["chunk_id"] = "Z"
    answer["retrieved_chunk_ids"].append("Z")
    assert not runtime.verify_node(out)["verify_ok"]


def test_regeneration_replaces_bad_reference(agent):
    runtime, invoke = agent
    invoke.side_effect = [
        LLMAnswer(answer="10일", cited_chunk_ids=["Z"]),
        LLMAnswer(answer="10일", cited_chunk_ids=["A"]),
    ]
    out = run(runtime)
    assert out["regenerated"] and out["outcome"] == "answered"
    assert [s["chunk_id"] for s in out["answer"]["sources"]] == ["A"]
    assert invoke.call_count == 2


def test_structured_abstention_has_no_retry(agent):
    runtime, invoke = agent
    invoke.return_value = LLMAnswer(answer="자료 부족", insufficient_context=True)
    out = run(runtime)
    assert out["outcome"] == "abstained"
    assert not out["regenerated"] and invoke.call_count == 1


def test_template_uses_only_first_result(agent):
    runtime, _ = agent
    runtime.generator = TemplateAnswerGenerator()
    out = run(runtime)
    assert out["outcome"] == "answered"
    assert len(out["results"]) == 2
    assert [s["chunk_id"] for s in out["answer"]["sources"]] == [
        out["results"][0]["chunk_id"]
    ]
