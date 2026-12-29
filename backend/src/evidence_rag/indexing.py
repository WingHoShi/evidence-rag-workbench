from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from threading import Lock, RLock
from typing import Protocol
from uuid import UUID, uuid5
from zipfile import BadZipFile, ZipFile

import pymupdf
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from modelscope import snapshot_download
from qdrant_client.http import models as qmodels
from sentence_transformers import SentenceTransformer

from evidence_rag.lifecycle import DocumentLifecycleService, LifecycleError
from evidence_rag.settings import Settings
from evidence_rag.vector_store import VectorIndex, create_qdrant_client


# 限制一次驻留内存的向量和单次 Qdrant 请求体，独立于模型推理的 batch_size。
INDEX_BATCH_SIZE = 256
# 限制压缩文件展开后的处理量，上传字节数不代表解析规模。
MAX_DOCX_BYTES = 100 * 1024 * 1024
MAX_PDF_PAGES = 5_000
MAX_PDF_CHARS = 20_000_000
MAX_CHUNKS = 100_000


@dataclass(frozen=True)
class ParsedSection:
    text: str
    heading: str | None
    locator: str


@dataclass(frozen=True)
class DocumentChunk:
    text: str
    heading: str | None
    locator: str
    index: int


class DocumentParseError(ValueError):
    pass


def _check_chunk_limit(count: int) -> None:
    if count >= MAX_CHUNKS:
        raise DocumentParseError("文档片段过多，请拆分后上传")


class EmbeddingEngine(Protocol):
    model_name: str
    dimension: int

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_queries(self, texts: list[str]) -> list[list[float]]: ...


class DocumentParser:
    def parse(self, path: Path) -> list[ParsedSection]:
        suffix = path.suffix.lower()
        if suffix in {".md", ".markdown", ".txt"}:
            return self._parse_text(path, markdown=suffix != ".txt")
        if suffix == ".docx":
            try:
                return self._parse_docx(path)
            except (BadZipFile, KeyError, SyntaxError, NotImplementedError) as error:
                raise DocumentParseError("DOCX 格式损坏或不受支持，请重新导出后上传") from error
        if suffix == ".pdf":
            try:
                return self._parse_pdf(path)
            except pymupdf.FileDataError as error:
                raise DocumentParseError("PDF 格式损坏或不受支持，请重新导出后上传") from error
        raise DocumentParseError("不支持该文件类型")

    def _parse_text(self, path: Path, *, markdown: bool) -> list[ParsedSection]:
        sections: list[ParsedSection] = []
        heading: str | None = None
        buffer = StringIO()

        def flush() -> None:
            text = buffer.getvalue().strip()
            if text:
                _check_chunk_limit(len(sections))
                locator = f"paragraph {len(sections) + 1}"
                if markdown:
                    locator = f"heading: {heading}" if heading else "document start"
                sections.append(ParsedSection(text=text, heading=heading, locator=locator))
            buffer.seek(0)
            buffer.truncate()

        with path.open(encoding="utf-8-sig", errors="replace") as source:
            for line in source:
                match = re.match(r"^#{1,6}\s+(\S.*)", line) if markdown else None
                if match:
                    flush()
                    heading = match.group(1).rstrip()
                elif not markdown and line.isspace():
                    flush()
                else:
                    buffer.write(line)
        flush()
        return self._require_text(sections)

    def _parse_docx(self, path: Path) -> list[ParsedSection]:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 4096 or sum(item.file_size for item in entries) > MAX_DOCX_BYTES:
                raise DocumentParseError("DOCX 解压后过大或条目过多，请拆分后上传")
            if any(item.flag_bits & 1 for item in entries):
                raise DocumentParseError("请先解除 DOCX 密码保护再上传")
        try:
            document = Document(path)
        except ValueError as error:
            raise DocumentParseError("文件不是有效的 DOCX 文档，请重新导出后上传") from error
        sections: list[ParsedSection] = []
        heading: str | None = None
        paragraph_index = table_index = 0
        for block in document.element.body:
            if block.tag.endswith("}p"):
                paragraph_index += 1
                paragraph = Paragraph(block, document)
                text = paragraph.text.strip()
                if not text:
                    continue
                if paragraph.style.name.startswith("Heading"):
                    heading = text
                    continue
                _check_chunk_limit(len(sections))
                sections.append(ParsedSection(text=text, heading=heading, locator=f"paragraph {paragraph_index}"))
            elif block.tag.endswith("}tbl"):
                table_index += 1
                table = Table(block, document)
                for row_index, row in enumerate(table.rows, 1):
                    for cell_index, cell in enumerate(row.cells, 1):
                        text = cell.text.strip()
                        if text:
                            _check_chunk_limit(len(sections))
                            sections.append(ParsedSection(text=text, heading=heading,
                                locator=f"table {table_index}, row {row_index}, cell {cell_index}"))
        return self._require_text(sections)

    def _parse_pdf(self, path: Path) -> list[ParsedSection]:
        sections: list[ParsedSection] = []
        with pymupdf.open(path) as document:
            if not document.is_pdf or document.needs_pass:
                raise DocumentParseError("请上传有效且未加密的 PDF 文件")
            if document.page_count > MAX_PDF_PAGES:
                raise DocumentParseError("PDF 页数过多，请拆分后上传")
            characters = 0
            for page_number, page in enumerate(document, start=1):
                text = page.get_text("text").strip()
                characters += len(text)
                if characters > MAX_PDF_CHARS:
                    raise DocumentParseError("PDF 提取文本过长，请拆分后上传")
                if text:
                    sections.append(
                        ParsedSection(text=text, heading=None, locator=f"page {page_number}")
                    )
        if not sections:
            raise DocumentParseError("PDF 不包含可复制文本，暂不支持 OCR 或扫描件")
        return sections

    @staticmethod
    def _require_text(sections: list[ParsedSection]) -> list[ParsedSection]:
        if not sections:
            raise DocumentParseError("文档不包含可提取文本")
        return sections


def chunk_sections(
    sections: list[ParsedSection],
    *,
    chunk_size: int = 900,
    overlap: int = 160,
) -> list[DocumentChunk]:
    if not 0 <= overlap < chunk_size:
        raise ValueError("overlap 必须非负且小于 chunk_size")
    chunks: list[DocumentChunk] = []
    for section in sections:
        prefix = f"{section.heading}\n\n" if section.heading else ""
        text = f"{prefix}{section.text}".strip()
        start = 0
        while start < len(text):
            end = min(start + chunk_size, len(text))
            if end < len(text):
                boundary = max(text.rfind("\n", start, end), text.rfind(" ", start, end))
                if boundary > start + chunk_size // 2:
                    end = boundary
            piece = text[start:end].strip()
            if piece:
                _check_chunk_limit(len(chunks))
                chunks.append(
                    DocumentChunk(
                        text=piece,
                        heading=section.heading,
                        locator=section.locator,
                        index=len(chunks),
                    )
                )
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
    if not chunks:
        raise DocumentParseError("文档切分后没有可索引内容")
    return chunks


class MultilingualE5EmbeddingEngine:
    dimension = 384
    required_model_files = [
        "config.json",
        "model.safetensors",
        "modules.json",
        "sentence_bert_config.json",
        "sentencepiece.bpe.model",
        "special_tokens_map.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "1_Pooling/config.json",
    ]

    def __init__(self, settings: Settings) -> None:
        self.model_name = settings.embedding_model
        self.model_dir = settings.embedding_model_dir
        self.batch_size = settings.embedding_batch_size
        self._model: SentenceTransformer | None = None
        self._load_lock = Lock()

    @staticmethod
    def prefix_passage(text: str) -> str:
        return f"passage: {text}"

    @staticmethod
    def prefix_query(text: str) -> str:
        return f"query: {text}"

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self.prefix_passage(text) for text in texts])

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        return self._encode([self.prefix_query(text) for text in texts])

    def _encode(self, texts: list[str]) -> list[list[float]]:
        model = self._get_model()
        vectors = model.encode(
            texts,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
            batch_size=self.batch_size,
        )
        return [vector.tolist() for vector in vectors]

    def _get_model(self) -> SentenceTransformer:
        with self._load_lock:
            if self._model is None:
                model = SentenceTransformer(str(self._ensure_model_path()), device="cpu")
                dimension = model.get_sentence_embedding_dimension()
                if dimension != self.dimension:
                    raise RuntimeError(f"Embedding 维度应为 {self.dimension}，实际为 {dimension}")
                self._model = model
            return self._model

    def _ensure_model_path(self) -> Path:
        if ((self.model_dir / "model.safetensors").is_file() and (self.model_dir / "config.json").is_file()
                and any((self.model_dir / name).is_file() for name in ("tokenizer.json", "sentencepiece.bpe.model"))):
            return self.model_dir
        self.model_dir.parent.mkdir(parents=True, exist_ok=True)
        downloaded_path = snapshot_download(
            self.model_name,
            local_dir=str(self.model_dir),
            allow_patterns=self.required_model_files,
        )
        return Path(downloaded_path)


class QdrantChunkIndex(VectorIndex):
    def __init__(self, settings: Settings, collection_name: str = "evidence_rag_chunks") -> None:
        self.settings = settings
        self._client = None
        self._init_lock = RLock()
        self.collection_name = collection_name
        self.revision = 0

    @property
    def client(self):
        with self._init_lock:
            if self._client is None:
                self._client = create_qdrant_client(self.settings)
            return self._client

    def close(self) -> None:
        """释放本地 Qdrant 的文件句柄，便于临时索引目录在 Windows 上清理。"""
        if self._client is not None:
            self._client.close()
            self._client = None

    def upsert_chunks(
        self,
        *,
        knowledge_base_id: str,
        document_id: str,
        version_id: str,
        original_filename: str,
        chunks: list[DocumentChunk],
        vectors: list[list[float]],
        dimension: int,
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("切分结果与向量数量不一致")
        if chunks and chunks[0].index == 0:
            self.ensure_collection(dimension)
        points = [
            qmodels.PointStruct(
                id=str(uuid5(UUID(version_id), str(chunk.index))),
                vector=vector,
                payload={
                    "knowledge_base_id": knowledge_base_id,
                    "document_id": document_id,
                    "document_version_id": version_id,
                    "original_filename": original_filename,
                    "heading": chunk.heading,
                    "locator": chunk.locator,
                    "chunk_index": chunk.index,
                    "text": chunk.text,
                },
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        try:
            self.client.upsert(self.collection_name, points=points, wait=True)
        finally:
            # 超时也可能已写入，下一次检索必须重新读取。
            self.revision += 1

    def search(self, knowledge_base_id: str, query_vector: list[float], limit: int = 5) -> list[dict]:
        if not self.client.collection_exists(self.collection_name):
            return []
        response = self.client.query_points(
            self.collection_name,
            query=query_vector,
            query_filter=self._filter("knowledge_base_id", knowledge_base_id),
            limit=limit,
            with_payload=True,
        )
        return [
            {**dict(point.payload or {}), "point_id": str(point.id), "score": point.score}
            for point in response.points
        ]

    def list_chunks(self, knowledge_base_id: str) -> list[dict]:
        """仅滚动读取当前知识库的 payload，供 BM25 建立临时倒排基线。"""
        if not self.client.collection_exists(self.collection_name):
            return []
        chunks: list[dict] = []
        offset = None
        while True:
            points, offset = self.client.scroll(
                self.collection_name,
                scroll_filter=self._filter("knowledge_base_id", knowledge_base_id),
                limit=128,
                with_payload=True,
                with_vectors=False,
                offset=offset,
            )
            chunks.extend({**dict(point.payload or {}), "point_id": str(point.id)} for point in points)
            if offset is None:
                return chunks

    def delete_document_vectors(self, knowledge_base_id: str, version_id: str) -> None:
        self._delete_vectors("document_version_id", version_id)

    def delete_knowledge_base_vectors(self, knowledge_base_id: str) -> None:
        self._delete_vectors("knowledge_base_id", knowledge_base_id)

    def _delete_vectors(self, key: str, value: str) -> None:
        try:
            if self.client.collection_exists(self.collection_name):
                self.client.delete(self.collection_name, points_selector=self._filter(key, value), wait=True)
        finally:
            self.revision += 1

    def ensure_collection(self, dimension: int) -> None:
        with self._init_lock:
            if not self.client.collection_exists(self.collection_name):
                self.client.create_collection(
                    self.collection_name,
                    vectors_config=qmodels.VectorParams(size=dimension, distance=qmodels.Distance.COSINE),
                )
            else:
                params = self.client.get_collection(self.collection_name).config.params.vectors
                if not isinstance(params, qmodels.VectorParams) or params.size != dimension:
                    raise LifecycleError(409, "向量维度与共享索引不匹配，请检查 Embedding 配置")

    @staticmethod
    def _filter(key: str, value: str) -> qmodels.Filter:
        return qmodels.Filter(
            must=[qmodels.FieldCondition(key=key, match=qmodels.MatchValue(value=value))]
        )


class DocumentIndexingService:
    def __init__(
        self,
        lifecycle: DocumentLifecycleService,
        index: QdrantChunkIndex | VectorIndex,
        embedding_engine: EmbeddingEngine,
    ) -> None:
        self.lifecycle = lifecycle
        self.index = index
        self.embedding_engine = embedding_engine
        self.parser = DocumentParser()

    def _check_model(self, knowledge_base_id: str) -> None:
        state = self.lifecycle.database.get_index_state(knowledge_base_id)
        if state and (state["embedding_model"] != self.embedding_engine.model_name
                      or state["vector_dimension"] != self.embedding_engine.dimension):
            raise LifecycleError(409, "Embedding 模型或维度已变更，请先重建索引")

    def _set_state(self, knowledge_base_id: str, status: str) -> None:
        self.lifecycle.database.upsert_index_state(
            knowledge_base_id, self.embedding_engine.model_name, self.embedding_engine.dimension,
            status, indexed=status == "ready",
        )

    def index_document(self, knowledge_base_id: str, document_id: str) -> dict:
        with self.lifecycle.writing(knowledge_base_id):
            self._check_model(knowledge_base_id)
            return self._index_document(knowledge_base_id, document_id, rebuilding=False)

    def _index_document(self, knowledge_base_id: str, document_id: str, *, rebuilding: bool) -> dict:
        database = self.lifecycle.database
        document = database.start_indexing(knowledge_base_id, document_id)
        if document is None:
            raise LifecycleError(404, "文档不存在或不属于该知识库")
        if document["status"] == "not_queued":
            raise LifecycleError(409, "仅排队中的文档可以索引")
        path = None
        try:
            path = self.lifecycle.storage_path_for(document_id)
            if not rebuilding:
                self._set_state(knowledge_base_id, "indexing")
                self.index.delete_document_vectors(knowledge_base_id, document["version_id"])
            sections = self.parser.parse(path)
            chunks = chunk_sections(sections)
            for start in range(0, len(chunks), INDEX_BATCH_SIZE):
                batch = chunks[start:start + INDEX_BATCH_SIZE]
                self.index.upsert_chunks(
                    knowledge_base_id=knowledge_base_id,
                    document_id=document_id,
                    version_id=document["version_id"],
                    original_filename=document["original_filename"],
                    chunks=batch,
                    vectors=self.embedding_engine.embed_passages([chunk.text for chunk in batch]),
                    dimension=self.embedding_engine.dimension,
                )
            return database.finish_indexing(knowledge_base_id, document, rebuilding=rebuilding)
        except Exception as error:
            if path is not None:
                try:
                    self.index.delete_document_vectors(knowledge_base_id, document["version_id"])
                except Exception:
                    logging.exception("无法清理失败文档的向量")
            message = str(error) if isinstance(error, (DocumentParseError, LifecycleError)) else "索引任务失败"
            database.finish_indexing(knowledge_base_id, document, message, rebuilding=rebuilding)
            if isinstance(error, LifecycleError):
                raise
            if isinstance(error, DocumentParseError):
                raise LifecycleError(422, message) from error
            logging.exception("索引任务失败，文档 ID %s", document_id)
            raise LifecycleError(500, "索引任务失败，请查看本地日志后重试") from error

    def rebuild_knowledge_base(self, knowledge_base_id: str) -> dict:
        with self.lifecycle.writing(knowledge_base_id):
            if isinstance(self.index, QdrantChunkIndex):
                try:
                    self.index.ensure_collection(self.embedding_engine.dimension)
                except LifecycleError:
                    raise
                except Exception as error:
                    raise LifecycleError(500, "无法连接向量索引，未开始重建") from error
            # 先让旧版本退出检索。即使清理中断，也能从排队状态逐份恢复。
            documents = self.lifecycle.database.reset_knowledge_base_for_rebuild(knowledge_base_id)
            self._set_state(knowledge_base_id, "rebuilding")
            try:
                self.index.delete_knowledge_base_vectors(knowledge_base_id)
            except Exception as error:
                self._set_state(knowledge_base_id, "failed")
                raise LifecycleError(500, "清理旧索引失败，请重试重建") from error
            failures = []
            for document in documents:
                try:
                    self._index_document(knowledge_base_id, document["id"], rebuilding=True)
                except LifecycleError:
                    failures.append(document["original_filename"])
            if failures:
                self._set_state(knowledge_base_id, "failed")
                raise LifecycleError(500, "以下文档重建失败：" + "、".join(failures))
            self._set_state(knowledge_base_id, "ready" if documents else "not_indexed")
            return self.index_status(knowledge_base_id)

    def index_status(self, knowledge_base_id: str) -> dict:
        self.lifecycle._require_knowledge_base(knowledge_base_id)
        return self.lifecycle.database.get_index_state(knowledge_base_id) or {
            "knowledge_base_id": knowledge_base_id,
            "embedding_model": self.embedding_engine.model_name,
            "vector_dimension": self.embedding_engine.dimension,
            "status": "not_indexed",
            "last_indexed_at": None,
            "updated_at": None,
        }

    def searchable_versions(self, knowledge_base_id: str) -> set[str]:
        self.lifecycle._require_knowledge_base(knowledge_base_id)
        versions = self.lifecycle.database.completed_versions(knowledge_base_id)
        if versions:
            self._check_model(knowledge_base_id)
        return versions

    def search(self, knowledge_base_id: str, query: str, limit: int = 5, *,
               query_vector: list[float] | None = None, versions: set[str] | None = None) -> list[dict]:
        if versions is None:
            versions = self.searchable_versions(knowledge_base_id)
        if not versions:
            return []
        vector = query_vector if query_vector is not None else self.embedding_engine.embed_queries([query])[0]
        return [chunk for chunk in self.index.search(knowledge_base_id, vector, limit)
                if chunk.get("document_version_id") in versions]

    def recover_interrupted_indexes(self) -> None:
        for knowledge_base_id, version_id in self.lifecycle.database.recover_interrupted_indexes():
            try:
                self.index.delete_document_vectors(knowledge_base_id, version_id)
            except Exception:
                logging.exception("恢复失败文档时无法清理向量")
