from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import UploadFile

from evidence_rag.database import Database
from evidence_rag.settings import Settings
from evidence_rag.vector_store import NoopVectorIndex, VectorIndex


SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".docx", ".pdf"}
CHUNK_SIZE = 1024 * 1024


class LifecycleError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


class DocumentLifecycleService:
    """管理上传副本、SQLite 元数据和文档任务状态。"""

    def __init__(self, settings: Settings, vector_index: VectorIndex | None = None) -> None:
        self.settings = settings
        self.database = Database(settings.database_path)
        self.vector_index = vector_index or NoopVectorIndex()
        self.upload_root = settings.data_dir.resolve() / "uploads"
        self.staging_root = self.upload_root / ".staging"
        self._check_path(self.staging_root, self.upload_root)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self._writing: set[str] = set()
        self._lock = Lock()

    @contextmanager
    def writing(self, knowledge_base_id: str):
        # 单进程内保护跨 SQLite、文件与向量库的写操作，不让请求排队等待模型。
        with self._lock:
            if knowledge_base_id in self._writing:
                raise LifecycleError(409, "该知识库正在更新，请稍后重试")
            self._writing.add(knowledge_base_id)
        try:
            self._require_knowledge_base(knowledge_base_id)
            yield
        finally:
            with self._lock:
                self._writing.remove(knowledge_base_id)

    def create_knowledge_base(self, name: str) -> dict:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise LifecycleError(422, "知识库名称不能为空")
        if len(cleaned_name) > 80:
            raise LifecycleError(422, "知识库名称不能超过 80 个字符")
        try:
            return self.database.create_knowledge_base(cleaned_name)
        except sqlite3.IntegrityError as error:
            raise LifecycleError(409, "已存在同名知识库") from error

    def list_knowledge_bases(self) -> list[dict]:
        return self.database.list_knowledge_bases()

    async def upload_document(self, knowledge_base_id: str, upload: UploadFile) -> dict:
        self._require_knowledge_base(knowledge_base_id)
        filename = Path((upload.filename or "").replace("\\", "/")).name
        if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise LifecycleError(422, "仅支持 Markdown、TXT、DOCX 和可复制文本 PDF 文件")

        staging_path = self.staging_root / f"{uuid4()}.part"
        size_bytes = 0
        digest = hashlib.sha256()
        try:
            self._check_path(staging_path, self.staging_root)
            with staging_path.open("xb") as destination:
                while chunk := await upload.read(CHUNK_SIZE):
                    size_bytes += len(chunk)
                    if size_bytes > self.settings.max_file_bytes:
                        raise LifecycleError(
                            413,
                            f"单文件不能超过 {self.settings.max_file_bytes} 字节",
                        )
                    digest.update(chunk)
                    destination.write(chunk)

            with self.writing(knowledge_base_id):
                return self._store_upload(knowledge_base_id, filename, staging_path, digest.hexdigest(), size_bytes)
        finally:
            try:
                self._remove_owned_file(staging_path)
            finally:
                await upload.close()

    def _store_upload(self, knowledge_base_id: str, filename: str, staging_path: Path,
                      sha256: str, size_bytes: int) -> dict:
        suffix = Path(filename).suffix.lower()
        if self.database.duplicate_hash_exists(knowledge_base_id, sha256):
            raise LifecycleError(409, "该知识库已存在内容相同的文件")
        if self.database.total_size(knowledge_base_id) + size_bytes > self.settings.max_knowledge_base_bytes:
            raise LifecycleError(
                413,
                f"单知识库不能超过 {self.settings.max_knowledge_base_bytes} 字节",
            )

        relative_path = Path("uploads") / knowledge_base_id / str(uuid4()) / f"{uuid4()}{suffix}"
        final_path = self._document_path(knowledge_base_id, relative_path)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        staging_path.replace(final_path)
        try:
            return self.database.create_document(
                knowledge_base_id=knowledge_base_id,
                original_filename=filename,
                storage_path=relative_path.as_posix(),
                sha256=sha256,
                size_bytes=size_bytes,
            )
        except Exception:
            self._remove_owned_file(final_path)
            raise

    def list_documents(self, knowledge_base_id: str) -> list[dict]:
        self._require_knowledge_base(knowledge_base_id)
        return self.database.list_documents(knowledge_base_id)

    def list_tasks(self, knowledge_base_id: str, document_id: str) -> list[dict]:
        tasks = self.database.list_tasks(knowledge_base_id, document_id)
        if tasks is None:
            raise LifecycleError(404, "文档不存在或不属于该知识库")
        return tasks

    def delete_document(self, knowledge_base_id: str, document_id: str) -> None:
        with self.writing(knowledge_base_id):
            document = self.database.get_document(knowledge_base_id, document_id)
            if document is None:
                raise LifecycleError(404, "文档不存在或不属于该知识库")
            path = self.storage_path_for(document_id)
            self.vector_index.delete_document_vectors(knowledge_base_id, document["version_id"])
            self._remove_owned_file(path)
            self.database.delete_document(knowledge_base_id, document_id)

    def retry_document(self, knowledge_base_id: str, document_id: str) -> dict:
        with self.writing(knowledge_base_id):
            document = self.database.retry_document(knowledge_base_id, document_id)
        if document is None:
            raise LifecycleError(404, "文档不存在或不属于该知识库")
        if document.get("status") == "not_failed":
            raise LifecycleError(409, "仅失败的文档可以重试")
        return document

    def delete_knowledge_base(self, knowledge_base_id: str) -> None:
        with self.writing(knowledge_base_id):
            with self.database.connection() as db:
                rows = db.execute(
                    "SELECT storage_path FROM document_versions WHERE knowledge_base_id = ?",
                    (knowledge_base_id,),
                ).fetchall()
            paths = [self._document_path(knowledge_base_id, row["storage_path"]) for row in rows]
            self.vector_index.delete_knowledge_base_vectors(knowledge_base_id)
            for path in paths:
                self._remove_owned_file(path)
            self.database.delete_knowledge_base(knowledge_base_id)

    def storage_path_for(self, document_id: str) -> Path:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT v.storage_path, d.knowledge_base_id FROM document_versions AS v
                JOIN documents AS d ON d.id = v.document_id
                WHERE v.document_id = ? ORDER BY v.version_number DESC LIMIT 1
                """,
                (document_id,),
            ).fetchone()
        if row is None:
            raise LifecycleError(404, "文档不存在")
        return self._document_path(row["knowledge_base_id"], row["storage_path"])

    def _document_path(self, knowledge_base_id: str, relative_path: str | Path) -> Path:
        relative = Path(relative_path)
        if relative.parts[:2] != ("uploads", knowledge_base_id) or ".." in relative.parts:
            raise LifecycleError(409, "上传副本路径异常，请检查本机数据目录")
        path = self.upload_root.parent / relative
        self._check_path(path, self.upload_root / knowledge_base_id)
        return path

    @staticmethod
    def _check_path(path: Path, root: Path) -> None:
        # 数据目录本身可由用户配置，其下的上传副本不能经链接跳到其他位置。
        if root not in path.parents or path.resolve() != path:
            raise LifecycleError(409, "上传副本路径异常，请检查本机数据目录")

    def _require_knowledge_base(self, knowledge_base_id: str) -> None:
        if not self.database.knowledge_base_exists(knowledge_base_id):
            raise LifecycleError(404, "知识库不存在")

    def _remove_owned_file(self, path: Path) -> None:
        self._check_path(path, self.upload_root)
        path.unlink(missing_ok=True)
        if path.parent == self.staging_root:
            return
        parent = path.parent
        while parent != self.upload_root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
