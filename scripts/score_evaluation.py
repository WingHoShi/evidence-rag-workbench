"""对真实运行记录评分；本脚本不生成回答，也不预置任何指标。"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from evidence_rag.evaluation import EvaluationObservation, GoldCase, evaluate, evaluate_retrieval, load_gold_cases


def score_observations(cases: list[GoldCase], path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    if not any("outcome" in row or "cited_documents" in row for row in rows):
        documents = {row["case_id"]: tuple(row["retrieved_documents"]) for row in rows}
        if len(documents) != len(rows):
            raise ValueError("运行记录中 case_id 不得重复")
        return evaluate_retrieval(cases, documents, {row["case_id"]: float(row["retrieval_ms"]) for row in rows})
    if not all("outcome" in row and "cited_documents" in row for row in rows):
        raise ValueError("生成记录必须都有 outcome 和 cited_documents，不能混入纯检索记录")
    return evaluate(cases, [
        EvaluationObservation(
            case_id=item["case_id"],
            retrieved_documents=tuple(item["retrieved_documents"]) if item["retrieved_documents"] is not None else None,
            cited_documents=tuple(item["cited_documents"]),
            outcome=item["outcome"],
            retrieval_ms=float(item["retrieval_ms"]),
            generation_ms=float(item["generation_ms"]) if item.get("generation_ms") is not None else None,
            total_ms=float(item["total_ms"]) if item.get("total_ms") is not None else None,
        )
        for item in rows
    ])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("observations", type=Path, help="真实运行生成的 JSONL 记录")
    parser.add_argument("--gold", type=Path, default=Path("evaluation/gold_cases.jsonl"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = {"generated_at": datetime.now(UTC).isoformat(), **score_observations(load_gold_cases(args.gold), args.observations)}
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
