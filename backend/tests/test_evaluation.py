import json

import pytest

from evidence_rag.evaluation import EvaluationObservation, GoldCase, evaluate, evaluate_retrieval, load_gold_cases


def test_evaluator_reports_recall_citation_refusal_and_latency() -> None:
    cases = [
        GoldCase("answer-hit", "What is a checkpoint?", ("persistence.md",), False),
        GoldCase("answer-miss", "What is a node?", ("graph-api.md",), False),
        GoldCase("refusal", "What is the launch code?", (), True),
    ]
    observations = [
        EvaluationObservation("answer-hit", ("persistence.md",), ("persistence.md",), "answered", 12.0, 32.0),
        EvaluationObservation("answer-miss", ("overview.md",), ("overview.md",), "answered", 18.0, 40.0),
        EvaluationObservation("refusal", (), (), "refused", 6.0, None),
    ]

    report = evaluate(cases, observations)

    assert report["case_count"] == 3
    assert report["answerable_case_count"] == 2
    assert report["recall_at_5"] == 0.5
    assert report["citation_hit_rate"] == 0.5
    assert report["refusal_accuracy"] == 1.0
    assert report["average_retrieval_ms"] == 12.0
    assert report["average_generation_ms"] == 36.0


def test_gold_loader_requires_unique_ids_and_expected_fields(tmp_path) -> None:
    path = tmp_path / "gold.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"id": "a", "question": "q", "expected_documents": ["a.md"], "expect_refusal": False}),
                json.dumps({"id": "a", "question": "q2", "expected_documents": [], "expect_refusal": True}),
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="重复"):
        load_gold_cases(path)


def test_score_cli_accepts_retrieval_only_and_generation_rows(tmp_path, monkeypatch, capsys):
    import sys
    from scripts import score_evaluation

    gold = tmp_path / "gold.jsonl"
    gold.write_text(json.dumps({"id": "a", "question": "q", "expected_documents": ["a.md"],
                                "expect_refusal": False}), encoding="utf-8")
    path = tmp_path / "observations.jsonl"
    monkeypatch.setattr(sys, "argv", ["score_evaluation", str(path), "--gold", str(gold)])
    row = {"case_id": "a", "retrieved_documents": ["a.md"], "retrieval_ms": 10, "embedding_ms": 2}
    path.write_text(json.dumps(row), encoding="utf-8")
    score_evaluation.main()
    report = json.loads(capsys.readouterr().out)
    assert report["document_hit_rate_at_5"] == 1
    assert "citation_hit_rate" not in report and "refusal_accuracy" not in report
    path.write_text((json.dumps(row) + "\n") * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="重复"):
        score_evaluation.main()
    generated = dict(row, retrieved_documents=None, cited_documents=["a.md"], outcome="answered")
    path.write_text(json.dumps(generated), encoding="utf-8")
    score_evaluation.main()
    report = json.loads(capsys.readouterr().out)
    assert report["document_hit_rate_at_5"] is None and report["citation_hit_rate"] == 1
    path.write_text(json.dumps(row) + "\n" + json.dumps({**generated, "case_id": "b"}), encoding="utf-8")
    with pytest.raises(ValueError, match="生成"):
        score_evaluation.main()


def test_retrieval_evaluator_excludes_refusal_cases_from_recall() -> None:
    cases = [
        GoldCase("hit", "q", ("guide.md",), False),
        GoldCase("miss", "q", ("other.md",), False),
        GoldCase("refusal", "q", (), True),
    ]
    retrieved = {"hit": ("guide.md",), "miss": ("guide.md",), "refusal": ()}

    report = evaluate_retrieval(cases, retrieved, {"hit": 10.0, "miss": 20.0, "refusal": 30.0})

    assert report["case_count"] == 3
    assert report["answerable_case_count"] == 2
    assert report["recall_at_5"] == 0.5
    assert report["document_hit_rate_at_5"] == 0.5
    assert report["mean_document_recall_at_5"] == 0.5
    assert report["average_retrieval_ms"] == 20.0
    assert report["p50_retrieval_ms"] == 20.0
    assert report["p95_retrieval_ms"] == 30.0


def test_evaluator_reports_multi_document_ranking_and_answerability_errors() -> None:
    cases = [
        GoldCase("multi", "q1", ("a.md", "b.md"), False),
        GoldCase("miss", "q2", ("b.md",), False),
        GoldCase("unknown", "q3", (), True),
    ]
    observations = [
        EvaluationObservation("multi", ("x.md", "a.md"), (), "answered", 10.0, 5.0, 20.0),
        EvaluationObservation("miss", ("x.md",), (), "refused", 20.0, None, 25.0),
        EvaluationObservation("unknown", ("x.md",), (), "answered", 30.0, 7.0, 40.0),
    ]

    report = evaluate(cases, observations)

    assert report["document_hit_rate_at_5"] == 0.5
    assert report["mean_document_recall_at_5"] == 0.25
    assert report["mrr_at_5"] == 0.25
    assert report["false_accept_count"] == 1
    assert report["false_refusal_count"] == 1
    assert report["false_accept_rate"] == 1.0
    assert report["false_refusal_rate"] == 0.5
    assert report["refusal_accuracy"] == 1 / 3
    assert report["p50_retrieval_ms"] == 20.0
    assert report["p95_total_ms"] == 40.0
