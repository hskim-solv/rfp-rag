"""Independent acceptance cases for the single-product day-count contract."""

from dataclasses import replace
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from examples.agent_citation_scope import run, synthetic_agent
from examples.delivery_matrix import documents, evaluate, summarize
from rfp_rag.agent.graph import build_agent_graph, initial_state, run_config
from rfp_rag.providers import LLMAnswer

ASK = "품목 RV-9의 납기는 며칠인가요?"
ANSWER = "품목 RV-9의 납기는 41일입니다. [doc:07]"
FACTS = [("RV-9", 41, "doc:07"), ("RV-90", 41, "doc:77")]


def test_bound_deadlines_in_graph(tmp_path):
    rows = evaluate(tmp_path)
    assert summarize(rows) == {
        "valid": {"passed": 4, "total": 4},
        "answer_subject": {"passed": 16, "total": 16},
        "source_subject": {"passed": 8, "total": 8},
        "delivery_days": {"passed": 4, "total": 4},
    }
    for r in rows:
        assert set(r["retrieved"]) == {"card-91", "card-07"}
        assert r["issue"] == r["expected_issue"]
        if r["expected_issue"]:
            assert r["calls"] == 2 and r["output_sources"] == []
            assert r["proposed"] not in r["output"]
        else:
            assert r["calls"] == 1 and r["output_sources"] == [r["cited"]]
            assert r["output"] == r["proposed"]


@pytest.mark.parametrize(
    ("text", "cid", "issue"),
    [
        (ANSWER, "doc:07", None),
        ("41일", "doc:07", None),
        ("RV-9 납품기한은 41 일 [doc:07].", "doc:07", None),
        ("제품 RV-9는 41일입니다. [doc:07]", "doc:07", None),
        ("품목 RV-90은 41일 [doc:07]", "doc:07", "answer_subject"),
        (ANSWER.replace("doc:07", "doc:77"), "doc:77", "source_subject"),
        (ANSWER.replace("RV-9", "RV-90"), "doc:07", "answer_subject"),
        (ANSWER.replace("41일", "4일"), "doc:07", "delivery_days"),
        ("41일 [doc:77]", "doc:77", "source_subject"),
        ("41일이 아니라 51일 [doc:07]", "doc:07", "unparsed_delivery"),
        ("41영업일 [doc:07]", "doc:07", "delivery_unit"),
        ("41개월 [doc:07]", "doc:07", "unparsed_delivery"),
        (ANSWER + " 추가로 10일입니다.", "doc:07", "unparsed_delivery"),
    ],
)
def test_similar_codes(tmp_path, text, cid, issue):
    with synthetic_agent(tmp_path, chunks=documents(FACTS)) as (runtime, invoke):
        invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=[cid])
        result = run(runtime, ASK)
        assert result["outcome"] == ("abstained" if issue else "answered")
        assert result.get("verify_issue") == issue
        assert invoke.call_count == (2 if issue else 1)


def test_bad_days_never_reach_save_interrupt(tmp_path):
    with synthetic_agent(tmp_path, chunks=documents(FACTS)) as (runtime, invoke):
        invoke.return_value = LLMAnswer(answer="42일", cited_chunk_ids=["doc:07"])
        result = run(runtime, ASK + " 보고서로 저장해줘")
        assert result["save_requested"]
        assert result["outcome"] == "abstained" and invoke.call_count == 2
        assert "__interrupt__" not in result and not runtime.reports_dir.exists()
        assert not any(c["tool"] == "save_report" for c in result["tool_calls"])


def test_regeneration_can_correct_the_source(tmp_path):
    with synthetic_agent(tmp_path, chunks=documents(FACTS)) as (runtime, invoke):
        invoke.side_effect = [
            LLMAnswer(answer="41일", cited_chunk_ids=["doc:77"]),
            LLMAnswer(answer=ANSWER, cited_chunk_ids=["doc:07"]),
        ]
        result = run(runtime, ASK)
        assert result["regenerated"] and result["outcome"] == "answered"
        assert result.get("verify_issue") is None and invoke.call_count == 2
        assert result["answer"]["answer"] == ANSWER
        assert result["answer"]["cited_chunk_ids"] == ["doc:07"]


def test_only_corrected_answer_reaches_preview_and_report(tmp_path):
    with synthetic_agent(tmp_path, chunks=documents(FACTS)) as (runtime, invoke):
        invoke.side_effect = [
            LLMAnswer(answer="86일 [doc:07]", cited_chunk_ids=["doc:07"]),
            LLMAnswer(answer=ANSWER, cited_chunk_ids=["doc:07"]),
        ]
        graph = build_agent_graph(runtime, checkpointer=MemorySaver())
        config = run_config("corrected")
        first = graph.invoke(initial_state(ASK + " 보고서로 저장해줘"), config)
        preview = first["__interrupt__"][0].value["preview"]
        assert ANSWER in preview and "86일" not in preview
        assert not runtime.reports_dir.exists()
        final = graph.invoke(Command(resume="approve"), config)
        report = Path(final["answer"]["report_path"]).read_text(encoding="utf-8")
        assert ANSWER in report and "86일" not in report
        assert "bundle-0" in report and "bundle-1" not in report
        assert invoke.call_count == 2 and final["outcome"] == "answered"


@pytest.mark.parametrize(
    "other", ["제품 RV-9의 납기는 42일", "제품 RV-9의 납기는 41일 (미정)"]
)
def test_conflicting_or_qualified_evidence_is_not_a_fixed_answer(tmp_path, other):
    chunks = documents(FACTS)
    chunks[1] = replace(chunks[1], text=other)
    with synthetic_agent(tmp_path, chunks=chunks) as (runtime, invoke):
        invoke.return_value = LLMAnswer(answer=ANSWER, cited_chunk_ids=["doc:07"])
        result = run(runtime, ASK)
        assert result["outcome"] == "abstained"
        assert result["verify_issue"] == "ambiguous_delivery"


def test_citation_id_cannot_stand_in_for_missing_subject_in_body(tmp_path):
    chunks = documents(FACTS)
    chunks[0] = replace(
        chunks[0],
        text="검수 기간은 41일",
        metadata={"project_name": "제품 RV-9의 납기는 41일"},
    )
    with synthetic_agent(tmp_path, chunks=chunks) as (runtime, invoke):
        invoke.return_value = LLMAnswer(answer=ANSWER, cited_chunk_ids=["doc:07"])
        result = run(runtime, ASK)
        assert result["outcome"] == "abstained"


def test_other_queries_keep_the_existing_id_contract(tmp_path):
    with synthetic_agent(tmp_path, chunks=documents(FACTS)) as (runtime, invoke):
        invoke.return_value = LLMAnswer(
            answer="제품 RV-9 [doc:07]", cited_chunk_ids=["doc:07"]
        )
        result = run(runtime, "제품 RV-9의 이름은?")
        assert result["outcome"] == "answered" and invoke.call_count == 1


@pytest.mark.parametrize(
    ("question", "proposed", "extra", "expected"),
    [
        ("혹시 제품 C-1의 납품 기한은?", "900일", "", "delivery_days"),
        ("혹시 제품 C-1의 납품 기한은?", "11일", "", None),
        (
            "제품 C-1의 납품 기한은?",
            "11일",
            "\n변경: 제품 C-1의 납기는 38일",
            "ambiguous_delivery",
        ),
        ("제품 C-1의 납품 기한은?", "11일", "\n변경: 제품 C-10의 납기는 38일", None),
        ("제품 C-1의 납품 기한은?", "11일", "\n제품 C-1의 보증 기간은 38일", None),
        ("제품 C-1의 납기와 제품 C-10의 납기는?", "11일", "", "ambiguous_delivery"),
        ("제품 C-10과 C-1의 납기는?", "11일", "", "ambiguous_delivery"),
        ("C-1 제품의 납기는?", "38일", "", "delivery_days"),
        ("제품 X.C-1의 납기는?", "11일", "", "unparsed_delivery"),
        ("제품 X/C-1의 납기는?", "11일", "", "unparsed_delivery"),
    ],
)
def test_context_and_revisions(tmp_path, question, proposed, extra, expected):
    chunks = documents([("C-1", 11, "d-4"), ("C-10", 38, "d-5")])
    chunks[0] = replace(chunks[0], text=chunks[0].text + extra)
    with synthetic_agent(tmp_path, chunks=chunks) as (runtime, invoke):
        invoke.return_value = LLMAnswer(
            answer=proposed + " [d-4]", cited_chunk_ids=["d-4"]
        )
        result = run(runtime, question)
        assert result["outcome"] == ("abstained" if expected else "answered")
        assert result.get("verify_issue") == expected


@pytest.mark.parametrize(
    ("response", "source", "issue"),
    [
        ("주문 후 9영업일 내에 납품합니다.", "ord", None),
        ("모델 F-7은 주문 후 9영업일 이내 납품", "ord", None),
        ("주문 후 19영업일 내 납품", "ord", "delivery_days"),
        ("주문 후 9일 이내 납품", "ord", "delivery_unit"),
        ("계약 후 9영업일 이내 납품", "ord", "delivery_start"),
        ("주문 후 9영업일 이내 납품", "alt", "source_subject"),
        ("모델 F-8은 주문 후 9영업일 이내 납품", "ord", "answer_subject"),
        ("9영업일", "ord", "unparsed_delivery"),
    ],
)
def test_relative_deadlines(tmp_path, response, source, issue):
    chunks = documents([("F-7", 9, "ord"), ("F-8", 9, "alt")])
    chunks = [
        replace(c, text=f"모델 {model}은 주문 후 9영업일 이내 납품")
        for model, c in zip(["F-7", "F-8"], chunks, strict=True)
    ]
    with synthetic_agent(tmp_path, chunks=chunks) as (runtime, invoke):
        invoke.return_value = LLMAnswer(
            answer=f"{response} [{source}]", cited_chunk_ids=[source]
        )
        result = run(runtime, "모델 F-7은 주문 후 며칠 이내에 납품해야 하나요?")
        assert result["outcome"] == ("abstained" if issue else "answered")
        assert result.get("verify_issue") == issue
