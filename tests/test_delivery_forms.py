"""Public, synthetic regressions. All rows here are development data."""

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from examples.agent_citation_scope import run, synthetic_agent
from examples.delivery_transfer import DATA
from rfp_rag.agent.delivery_forms import DeliveryFormRuntime
from rfp_rag.agent.graph import build_agent_graph, initial_state, run_config
from rfp_rag.chunking import Chunk
from rfp_rag.providers import LLMAnswer


def observe(folder, question, docs, text, source):
    chunks = [
        Chunk(k, f"doc-{i}", str(i), v, {"project_name": "합성 문서"})
        for i, (k, v) in enumerate(docs.items())
    ]
    with synthetic_agent(folder, chunks=chunks) as (base, invoke):
        invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=[source])
        state = run(DeliveryFormRuntime(**vars(base)), question)
        if state["outcome"] == "abstained":
            assert state["answer"]["sources"] == []
            assert text not in state["answer"]["answer"]
        else:
            assert state["answer"]["answer"] == text
            assert [s["chunk_id"] for s in state["answer"]["sources"]] == [source]
        return state["outcome"]


@pytest.mark.parametrize(
    "case", json.loads((DATA / "unseen.json").read_bytes()), ids=lambda r: r["id"]
)
@pytest.mark.parametrize(
    "key,expected", [("supported", "answered"), ("unsupported", "abstained")]
)
def test_previously_exposed_controls(tmp_path, case, key, expected):
    assert (
        observe(tmp_path, case["question"], case["documents"], *case[key]) == expected
    )


ASK = "들샘 조절기의 납품 기한은?"
FACT = "들샘 조절기의 납품 기한은 22영업일로 정한다."
OTHER = "들샘 조절반의 납품 기한은 22영업일로 정한다."


@pytest.mark.parametrize(
    "claim,cid,second,expected",
    [
        ("22영업일 [p]", "p", OTHER, "answered"),
        ("22영업일 [q]", "q", OTHER, "abstained"),
        ("22일 [p]", "p", OTHER, "abstained"),
        ("22영업일 [p]", "p", FACT.replace("22", "23"), "abstained"),
        ("22영업일 [p]", "p", FACT.replace("22영업일", "검토 중"), "abstained"),
        ("22영업일 [p]", "p", "품명 | 납기\n들샘 조절기 | 21영업일", "abstained"),
        ("들샘 조절반의 납품 기한은 22영업일 [p]", "p", OTHER, "abstained"),
        ("22영업일 [q]", "p", OTHER, "abstained"),
        ("22영업일 [z]", "z", OTHER, "abstained"),
        ("22영업일 [p] 또는 더 길어질 수 있음", "p", OTHER, "abstained"),
        ("22영업일 [p] [q]", "p", OTHER, "abstained"),
    ],
)
def test_named_conflicts_and_source_identity(tmp_path, claim, cid, second, expected):
    assert observe(tmp_path, ASK, {"p": FACT, "q": second}, claim, cid) == expected


@pytest.mark.parametrize(
    "source,accepted",
    [
        ("|수량|납기|품명|\n|---|---|---|\n|90대|4일|LP-65|\n|4대|90일|LP-6|", True),
        ("품명\t수량\t납품 기한\nLP-6\t4대\t90일", True),
        ("품명 | 납기 | 수량\nLP-6 | 4일 | 90대", False),
        ("품명 | 납기 | 납기\nLP-6 | 90일 | 4일", False),
        ("품명 | 납기\nLP-6 | 90일\nLP-6 | 4일", False),
        ("품명 | 납기\nLP-6 | 90일 (미확정)", False),
        ("품명 | 수량 | 납기\nLP-6 | 90일", False),
        ("품명 | 납기 | 비고\nLP-6 | 90일 | 제안값", False),
        ("품명 | 납기\nLP-65 | 90일", False),
        ("품명 | 검수 기간\nLP-6 | 90일", False),
        ("납기 | 품명\n90일 | LP-6\n정정 LP-6 납기 95일", False),
    ],
)
def test_table_column_row_and_ambiguity(tmp_path, source, accepted):
    outcome = observe(tmp_path, "장비 LP-6의 납기는?", {"r": source}, "90일 [r]", "r")
    assert outcome == ("answered" if accepted else "abstained")


@pytest.mark.parametrize("corrected", [False, True])
def test_bad_name_quantity_cannot_reach_report(tmp_path, corrected):
    chunks = [Chunk("p", "D", "0", FACT, {"project_name": "합성 문서"})]
    with synthetic_agent(tmp_path, chunks=chunks) as (base, invoke):
        wrong = LLMAnswer(answer="48영업일 [p]", cited_chunk_ids=["p"])
        right = LLMAnswer(answer="22영업일 [p]", cited_chunk_ids=["p"])
        invoke.side_effect = [wrong, right if corrected else wrong]
        graph = build_agent_graph(
            DeliveryFormRuntime(**vars(base)), checkpointer=MemorySaver()
        )
        config = run_config("draft")
        first = graph.invoke(initial_state(ASK + " 보고서로 저장해줘"), config)
        assert not base.reports_dir.exists()
        assert invoke.call_count == 2
        if not corrected:
            assert first["outcome"] == "abstained" and not first.get("__interrupt__")
            assert first["answer"]["sources"] == []
            return
        preview = first["__interrupt__"][0].value["preview"]
        assert "22영업일" in preview and "48영업일" not in preview
        final = graph.invoke(Command(resume="approve"), config)
        text = Path(final["answer"]["report_path"]).read_text()
        assert "22영업일" in text and "48영업일" not in text


@pytest.mark.parametrize(
    "question,doc,answer,expected",
    [
        ("파랑 장비의 납기는?", "파랑 부품의 납기는 10일", "10일", "abstained"),
        (
            "파랑 장비의 납기는?",
            "파랑 장비의 납기는 10일",
            "파랑 부품의 납기는 10일",
            "abstained",
        ),
        (
            "파랑 장비의 납기는?",
            "파랑 장비의 납기는 10일\n이 수치는 잠정입니다.",
            "10일",
            "abstained",
        ),
        ("파랑 장비의 납기는?", "파랑 장비의 납기는 10일", "10일", "answered"),
        (
            "들샘 센서와 들샘 부품의 납기는?",
            "들샘 센서와 들샘 부품의 납기는 11일",
            "11일",
            "abstained",
        ),
        ("무인수납기의 색상은?", "무인수납기의 색상은 흰색이다.", "흰색", "answered"),
        (
            "들샘 센서의 반입 시한은?",
            "들샘 센서는 계약일부터 3일 이내 반입한다.",
            "승인일부터 3일 이내 반입한다.",
            "abstained",
        ),
        (
            "들샘 센서의 반입 시한은?",
            "들샘 센서는 계약일부터 3일 이내 반입한다.",
            "3일",
            "abstained",
        ),
        (
            "들샘 센서의 반입 시한은?",
            "들샘 센서는 계약일부터 3일 이내 반입한다.",
            "계약일부터 3일 이내 반입해야 합니다.",
            "answered",
        ),
        ("들샘 센서의 반입 시한은?", "들샘 센서의 납기는 3일", "3일", "abstained"),
    ],
)
def test_product_identity_qualifications_and_scope(
    tmp_path, question, doc, answer, expected
):
    assert observe(tmp_path, question, {"p": doc}, answer + " [p]", "p") == expected


def test_existing_matrix_for_opt_in_runtime(tmp_path, monkeypatch):
    from examples import agent_citation_scope
    from examples.delivery_matrix import evaluate

    monkeypatch.setattr(agent_citation_scope, "AgentRuntime", DeliveryFormRuntime)
    trials = evaluate(tmp_path)
    assert len(trials) == 32
    assert all(row["issue"] == row["expected_issue"] for row in trials)


@pytest.mark.parametrize(
    "case", json.loads((DATA / "transfer.json").read_bytes()), ids=lambda r: r["id"]
)
def test_exposed_transfer_including_known_word_number_gap(tmp_path, case):
    # The opt-in parser still declines numbers spelled out as Korean words.
    question = case["question"]
    docs = case["documents"]
    expected = "abstained" if case["id"] == "T6" else "answered"
    assert observe(tmp_path, question, docs, *case["supported"]) == expected
    assert observe(tmp_path, question, docs, *case["unsupported"]) == "abstained"
