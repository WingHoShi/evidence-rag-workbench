from __future__ import annotations

import json
from math import isfinite, log2
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean


@dataclass(frozen=True)
class GoldCase:
    id: str
    question: str
    expected_documents: tuple[str, ...]
    expect_refusal: bool


@dataclass(frozen=True)
class EvaluationObservation:
    case_id: str
    retrieved_documents: tuple[str, ...] | None
    cited_documents: tuple[str, ...]
    outcome: str
    retrieval_ms: float
    generation_ms: float | None
    total_ms: float | None = None


def load_gold_cases(path: Path) -> list[GoldCase]:
    cases: list[GoldCase] = []
    ids: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            case_id = raw["id"]
            question = raw["question"]
            expected_documents = raw["expected_documents"]
            expect_refusal = raw["expect_refusal"]
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            raise ValueError(f"第 {line_number} 行金标格式无效") from error
        if not isinstance(case_id, str) or not case_id.strip() or not isinstance(question, str) or not question.strip():
            raise ValueError(f"第 {line_number} 行缺少有效 id 或 question")
        if case_id in ids:
            raise ValueError(f"金标 id 重复：{case_id}")
        if not isinstance(expected_documents, list) or not all(isinstance(item, str) for item in expected_documents):
            raise ValueError(f"第 {line_number} 行 expected_documents 必须为字符串数组")
        if any(not item.strip() for item in expected_documents) or len(set(expected_documents)) != len(expected_documents):
            raise ValueError(f"第 {line_number} 行 expected_documents 不得包含空值或重复项")
        if not isinstance(expect_refusal, bool):
            raise ValueError(f"第 {line_number} 行 expect_refusal 必须为布尔值")
        if expect_refusal and expected_documents:
            raise ValueError(f"第 {line_number} 行拒答题不应标注预期文档")
        if not expect_refusal and not expected_documents:
            raise ValueError(f"第 {line_number} 行可回答题必须标注预期文档")
        ids.add(case_id)
        cases.append(GoldCase(case_id, question, tuple(expected_documents), expect_refusal))
    if not cases:
        raise ValueError("金标文件不能为空")
    return cases


def evaluate(cases: list[GoldCase], observations: list[EvaluationObservation]) -> dict:
    _validate_case_ids(cases)
    if len({observation.case_id for observation in observations}) != len(observations):
        raise ValueError("运行记录中 case_id 不得重复")
    by_id = {observation.case_id: observation for observation in observations}
    if set(by_id) != {case.id for case in cases}:
        raise ValueError("运行记录必须与金标一一对应")
    for observation in observations:
        if observation.outcome not in {"answered", "refused"}:
            raise ValueError(f"运行记录 {observation.case_id} 的 outcome 无效")
        _validate_duration(observation.retrieval_ms, observation.case_id, "retrieval_ms")
        if observation.generation_ms is not None:
            _validate_duration(observation.generation_ms, observation.case_id, "generation_ms")
        if observation.total_ms is not None:
            _validate_duration(observation.total_ms, observation.case_id, "total_ms")

    answerable = [case for case in cases if not case.expect_refusal]
    citation_hits = [
        bool(set(case.expected_documents) & set(by_id[case.id].cited_documents))
        for case in answerable
    ]
    refusal_hits = [
        (by_id[case.id].outcome == "refused") == case.expect_refusal
        for case in cases
    ]
    retrieval_times = [by_id[case.id].retrieval_ms for case in cases]
    generation_times = [
        by_id[case.id].generation_ms
        for case in cases
        if by_id[case.id].generation_ms is not None
    ]
    total_times = [
        by_id[case.id].total_ms
        for case in cases
        if by_id[case.id].total_ms is not None
    ]
    observed_cases = [case for case in cases if by_id[case.id].retrieved_documents is not None]
    ranked = _ranking_metrics(observed_cases, {case.id: by_id[case.id].retrieved_documents for case in observed_cases}, 5)
    false_accepts = sum(
        case.expect_refusal and by_id[case.id].outcome == "answered"
        for case in cases
    )
    false_refusals = sum(
        not case.expect_refusal and by_id[case.id].outcome == "refused"
        for case in cases
    )
    refusal_count = sum(case.expect_refusal for case in cases)
    return {
        "case_count": len(cases),
        "answerable_case_count": len(answerable),
        "retrieval_observed_case_count": len(observed_cases),
        # Keep the historical key as document-level Hit@5 for report compatibility.
        "recall_at_5": ranked["document_hit_rate_at_5"],
        "document_hit_rate_at_5": ranked["document_hit_rate_at_5"],
        "mean_document_recall_at_5": ranked["mean_document_recall_at_5"],
        "mrr_at_5": ranked["mrr_at_5"],
        "ndcg_at_5": ranked["ndcg_at_5"],
        "citation_hit_rate": _rate(citation_hits),
        "refusal_accuracy": _rate(refusal_hits),
        "false_accept_rate": false_accepts / refusal_count if refusal_count else None,
        "false_refusal_rate": false_refusals / len(answerable) if answerable else None,
        "false_accept_count": false_accepts,
        "false_refusal_count": false_refusals,
        "average_retrieval_ms": fmean(retrieval_times),
        "p50_retrieval_ms": _percentile(retrieval_times, 0.50),
        "p95_retrieval_ms": _percentile(retrieval_times, 0.95),
        "average_generation_ms": fmean(generation_times) if generation_times else None,
        "p50_generation_ms": _percentile(generation_times, 0.50),
        "p95_generation_ms": _percentile(generation_times, 0.95),
        "average_total_ms": fmean(total_times) if total_times else None,
        "p50_total_ms": _percentile(total_times, 0.50),
        "p95_total_ms": _percentile(total_times, 0.95),
    }


def evaluate_retrieval(
    cases: list[GoldCase],
    retrieved_documents: dict[str, tuple[str, ...]],
    retrieval_ms: dict[str, float],
    *,
    cutoff: int = 5,
) -> dict:
    """对不依赖生成模型的检索阶段单独评分。"""
    if cutoff < 1:
        raise ValueError("cutoff 必须大于零")
    _validate_case_ids(cases)
    expected_ids = {case.id for case in cases}
    if set(retrieved_documents) != expected_ids or set(retrieval_ms) != expected_ids:
        raise ValueError("检索记录必须与金标一一对应")
    for case_id, duration in retrieval_ms.items():
        _validate_duration(duration, case_id, "retrieval_ms")
    ranked = _ranking_metrics(cases, retrieved_documents, cutoff)
    answerable_count = sum(not case.expect_refusal for case in cases)
    times = list(retrieval_ms.values())
    return {
        "case_count": len(cases),
        "answerable_case_count": answerable_count,
        **({"recall_at_5": ranked["document_hit_rate_at_5"]} if cutoff == 5 else {}),
        **ranked,
        "average_retrieval_ms": fmean(times),
        "p50_retrieval_ms": _percentile(times, 0.50),
        "p95_retrieval_ms": _percentile(times, 0.95),
    }


def _ranking_metrics(
    cases: list[GoldCase],
    retrieved_documents: dict[str, tuple[str, ...]],
    cutoff: int,
) -> dict:
    answerable = [case for case in cases if not case.expect_refusal]
    recall_values: list[float] = []
    hit_values: list[bool] = []
    reciprocal_ranks: list[float] = []
    ndcg_values: list[float] = []
    for case in answerable:
        # Multiple retrieved chunks from one document count as a single document.
        ranked_documents = list(dict.fromkeys(retrieved_documents[case.id]))[:cutoff]
        expected = set(case.expected_documents)
        hits = [document in expected for document in ranked_documents]
        relevant_found = sum(hits)
        recall_values.append(relevant_found / len(expected) if expected else 0.0)
        hit_values.append(relevant_found > 0)
        first_rank = next((index for index, is_relevant in enumerate(hits, start=1) if is_relevant), None)
        reciprocal_ranks.append(1 / first_rank if first_rank is not None else 0.0)
        dcg = sum(1 / log2(index + 1) for index, is_relevant in enumerate(hits, start=1) if is_relevant)
        ideal_relevant = min(len(expected), cutoff)
        ideal_dcg = sum(1 / log2(index + 1) for index in range(1, ideal_relevant + 1))
        ndcg_values.append(dcg / ideal_dcg if ideal_dcg else 0.0)
    return {
        f"document_hit_rate_at_{cutoff}": _rate(hit_values),
        f"mean_document_recall_at_{cutoff}": fmean(recall_values) if recall_values else None,
        f"mrr_at_{cutoff}": fmean(reciprocal_ranks) if reciprocal_ranks else None,
        f"ndcg_at_{cutoff}": fmean(ndcg_values) if ndcg_values else None,
    }


def _validate_case_ids(cases: list[GoldCase]) -> None:
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("金标 id 不得重复")


def _validate_duration(value: float, case_id: str, field: str) -> None:
    if not isfinite(value) or value < 0:
        raise ValueError(f"运行记录 {case_id} 的 {field} 必须是非负有限数")


def _percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(quantile * len(ordered) + 0.999999) - 1))
    return ordered[index]


def _rate(values: list[bool]) -> float | None:
    return sum(values) / len(values) if values else None
