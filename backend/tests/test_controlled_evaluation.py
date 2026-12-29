from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import sys

from evidence_rag.evaluation import GoldCase


def test_generation_refusal_preserves_retrieval_and_reuses_query_vector(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_controlled_evaluation.py"
    spec = importlib.util.spec_from_file_location("controlled_evaluation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Engine:
        calls = 0
        def embed_queries(self, texts):
            self.calls += 1
            return [[1.0]]
    class Retriever:
        def __init__(self):
            self.engine = Engine()
            self.indexing_service = type("Indexing", (), {"embedding_engine": self.engine})()
        def vector_search(self, kb, question, limit, *, query_vector):
            assert query_vector == [1.0]
            return [{"original_filename": "source.md"}]
        def hybrid_search(self, kb, question, limit, *, query_vector):
            assert query_vector == [1.0]
            return [{"original_filename": "source.md"}]
    retriever = Retriever()
    @contextmanager
    def workspace():
        yield object(), "kb", retriever
    class AnswerService:
        def __init__(self, retriever, client):
            pass
        async def stream_events(self, kb, question, *, candidates):
            assert candidates[0]["original_filename"] == "source.md"
            yield "sources", {"sources": []}
            yield "delta", {"text": "refused"}
            yield "done", {"citation_labels": [], "retrieval_ms": 0, "generation_ms": 1, "total_ms": 2}
    monkeypatch.setattr(module, "evaluation_workspace", workspace)
    monkeypatch.setattr(module, "load_gold_cases", lambda _: [GoldCase("case", "question", ("source.md",), False)])
    monkeypatch.setattr(module, "GroundedAnswerService", AnswerService)
    monkeypatch.setattr(module, "OpenAICompatibleChatClient", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["test", "--with-generation", "--output-dir", str(tmp_path)])
    module.main()
    assert retriever.engine.calls == 1
    row = json.loads((tmp_path / "hybrid-observations.jsonl").read_text(encoding="utf-8"))
    assert row["retrieved_documents"] == ["source.md"]
    assert row["outcome"] == "refused"
    report = json.loads((tmp_path / "hybrid-report.json").read_text(encoding="utf-8"))
    assert report["recall_at_5"] == 1
    assert row["total_ms"] == 2 + row["retrieval_ms"] + row["embedding_ms"]
    assert report["average_total_ms"] == row["total_ms"]


def test_controlled_workspace_forces_local_index_and_closes_on_setup_failure(monkeypatch, tmp_path):
    import pytest
    from scripts import run_controlled_evaluation as controlled

    closed = []
    monkeypatch.setenv("EVIDENCE_RAG_QDRANT_MODE", "server")
    monkeypatch.setenv("EVIDENCE_RAG_EMBEDDING_MODEL_DIR", str(tmp_path / "custom-model"))

    def fail(settings, index):
        assert settings.qdrant_mode == "local"
        assert settings.embedding_model_dir == tmp_path / "custom-model"
        monkeypatch.setattr(index, "close", lambda: closed.append(True))
        raise RuntimeError("interrupted")

    monkeypatch.setattr(controlled, "build_services", fail)
    with pytest.raises(RuntimeError, match="interrupted"), controlled.evaluation_workspace():
        pass
    assert closed == [True]
