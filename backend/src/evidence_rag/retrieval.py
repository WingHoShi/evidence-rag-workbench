from __future__ import annotations

import re
from collections import defaultdict
from threading import Lock
from typing import Protocol

from rank_bm25 import BM25Okapi

from evidence_rag.indexing import DocumentIndexingService


def tokenize_for_bm25(text: str) -> list[str]:
    """以英文词与单个汉字为基础的轻量分词，避免引入额外词典依赖。"""
    return re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", text.lower())


class ChunkListingIndex(Protocol):
    revision: int

    def list_chunks(self, knowledge_base_id: str) -> list[dict]: ...


class HybridRetriever:
    """保留纯向量基线，并以 BM25 与 RRF 产生可解释的混合检索结果。"""

    def __init__(
        self,
        indexing_service: DocumentIndexingService,
        index: ChunkListingIndex,
        *,
        rrf_k: int = 60,
        min_vector_score: float = 0.55,
    ) -> None:
        self.indexing_service = indexing_service
        self.index = index
        self.rrf_k = rrf_k
        self.min_vector_score = min_vector_score
        self._cache_lock = Lock()
        self._cache_key = None
        self._chunks = []
        self._bm25 = None

    def _lexical_index(self, knowledge_base_id: str, versions: set[str]):
        # 单进程工作台只缓存最近一个库，索引写入后按版本重建。
        with self._cache_lock:
            key = (knowledge_base_id, self.index.revision, versions)
            if key != self._cache_key:
                chunks = [chunk for chunk in self.index.list_chunks(knowledge_base_id)
                          if chunk.get("document_version_id") in versions]
                tokens = [tokenize_for_bm25(chunk["text"]) for chunk in chunks]
                bm25 = BM25Okapi(tokens) if any(tokens) else None
                self._chunks, self._bm25, self._cache_key = chunks, bm25, key
            return self._chunks, self._bm25

    def vector_search(self, knowledge_base_id: str, question: str, limit: int = 5, *, query_vector: list[float] | None = None) -> list[dict]:
        return self.indexing_service.search(knowledge_base_id, question, limit, query_vector=query_vector)

    def hybrid_search(self, knowledge_base_id: str, question: str, limit: int = 5, *, query_vector: list[float] | None = None) -> list[dict]:
        candidate_limit = max(limit * 4, 20)
        revision = self.index.revision
        versions = self.indexing_service.searchable_versions(knowledge_base_id)
        if not versions:
            return []
        vector_results = self.indexing_service.search(
            knowledge_base_id, question, candidate_limit, query_vector=query_vector, versions=versions,
        )
        chunks, bm25 = self._lexical_index(knowledge_base_id, versions)
        bm25_ranked = []
        if bm25:
            tokens = set(tokenize_for_bm25(question))
            known = tokens & bm25.idf.keys()
            scores = bm25.get_scores(sorted(known))
            for chunk, frequencies, score in zip(chunks, bm25.doc_freqs, scores, strict=True):
                matches = known & frequencies.keys()
                # 多字问题仅重合一个汉字（如“的”）不足以单独越过向量门槛。
                if matches and (len(tokens) == 1 or len(matches) > 1 or next(iter(matches)).isascii()):
                    bm25_ranked.append((chunk, float(score)))
            bm25_ranked.sort(key=lambda item: item[1], reverse=True)

        candidates: dict[str, dict] = {}
        ranks: defaultdict[str, list[int]] = defaultdict(list)
        for rank, result in enumerate(vector_results, start=1):
            point_id = result["point_id"]
            candidates[point_id] = {**result, "vector_score": float(result["score"]), "bm25_score": 0.0}
            ranks[point_id].append(rank)
        for rank, (chunk, score) in enumerate(bm25_ranked[:candidate_limit], start=1):
            point_id = chunk["point_id"]
            existing = candidates.get(point_id, {})
            candidates[point_id] = {
                **chunk,
                **existing,
                "vector_score": float(existing.get("vector_score", 0.0)),
                "bm25_score": score,
                "lexical_match": True,
            }
            ranks[point_id].append(rank)

        fused = []
        for point_id, result in candidates.items():
            rrf_score = sum(1 / (self.rrf_k + rank) for rank in ranks[point_id])
            fused.append({**result, "rrf_score": rrf_score})
        fused.sort(key=lambda result: result["rrf_score"], reverse=True)
        if revision != self.index.revision:
            # 向量化或评分期间可能删除、重建了文档，不能沿用旧的完成状态。
            current = self.indexing_service.searchable_versions(knowledge_base_id)
            fused = [result for result in fused if result["document_version_id"] in current]
        return fused[:limit]

    def has_reliable_evidence(self, results: list[dict]) -> bool:
        return any(
            result.get("lexical_match", False) or result.get("bm25_score", 0) > 0
            or result.get("vector_score", float("-inf")) >= self.min_vector_score
            for result in results
        )
