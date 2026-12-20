"""Run with python -m examples.agent_citation_scope from the project root."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from langgraph.checkpoint.memory import MemorySaver

from rfp_rag.agent.brains import RuleQueryRewriter, RuleRouter
from rfp_rag.agent.graph import build_agent_graph, initial_state, run_config
from rfp_rag.agent.nodes import AgentRuntime
from rfp_rag.agent.tools import AuditLogger
from rfp_rag.chunking import Chunk
from rfp_rag.providers import (
    LexicalHashEmbeddings,
    LLMAnswer,
    LLMAnswerGenerator,
)
from rfp_rag.vector_index import build_vector_store

QUESTION = "A 납품 기한은?"


@contextmanager
def synthetic_agent(tmp_path: Path, *, chunks: list[Chunk] | None = None):
    if chunks is None:
        chunks = [
            Chunk(
                chunk_id=cid,
                doc_id=f"doc-{cid}",
                csv_row_id=cid,
                text=f"{cid} 납품 기한은 {days}일",
                metadata={"project_name": f"공개 예제 {cid}"},
            )
            for cid, days in [("A", 10), ("B", 20)]
        ]
    store = build_vector_store(
        chunks, LexicalHashEmbeddings(dim=512), qdrant_path=None, lane="offline"
    )
    invoke = Mock()
    runtime = AgentRuntime(
        store=store,
        generator=LLMAnswerGenerator(invoke=invoke),
        router=RuleRouter(),
        rewriter=RuleQueryRewriter(),
        docs=[],
        audit=AuditLogger(tmp_path / "audit.jsonl"),
        reports_dir=tmp_path / "reports",
        top_k=2,
        min_score=0.05,
    )
    try:
        yield runtime, invoke
    finally:
        store.client.close()


def run(runtime, question=QUESTION):
    graph = build_agent_graph(runtime, checkpointer=MemorySaver())
    return graph.invoke(initial_state(question), run_config("synthetic"))


def main():
    # The expected support labels are for inspection only, never model inputs.
    cases = [(10, "A", True), (20, "A", False), (10, "B", False), (10, "Z", False)]
    with (
        TemporaryDirectory() as folder,
        synthetic_agent(Path(folder)) as (runtime, invoke),
    ):
        for days, cid, supported in cases:
            invoke.reset_mock()
            text = f"A 납품 기한은 {days}일 [{cid}]"
            invoke.return_value = LLMAnswer(answer=text, cited_chunk_ids=[cid])
            result = run(runtime)
            sources = [s["chunk_id"] for s in result["answer"]["sources"]]
            print(
                text,
                "sources=",
                sources,
                "outcome=",
                result["outcome"],
                "calls=",
                invoke.call_count,
                "supported_by_source=",
                supported,
            )


if __name__ == "__main__":
    main()
