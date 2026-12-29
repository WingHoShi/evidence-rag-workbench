import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pymupdf
import pytest
from docx import Document

from evidence_rag.app import create_app
from evidence_rag.indexing import (
    DocumentParser,
    DocumentParseError,
    MultilingualE5EmbeddingEngine,
    ParsedSection,
    QdrantChunkIndex,
    chunk_sections,
)
from evidence_rag.settings import Settings


class FakeEmbeddingEngine:
    dimension = 384

    def __init__(self, model_name: str = "fake-e5-v1") -> None:
        self.model_name = model_name
        self.passages: list[str] = []
        self.queries: list[str] = []

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.passages.extend(texts)
        return [self._vector_for(text) for text in texts]

    def embed_queries(self, texts: list[str]) -> list[list[float]]:
        self.queries.extend(texts)
        return [self._vector_for(text) for text in texts]

    def _vector_for(self, text: str) -> list[float]:
        normalized = text.lower()
        first_dimension = 1.0 if "state" in normalized or "状态" in text else 0.0
        second_dimension = 1.0 - first_dimension
        return [first_dimension, second_dimension] + [0.0] * (self.dimension - 2)


class CloseRecordingClient:
    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


def request(app, method: str, url: str, **kwargs) -> httpx.Response:
    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(send())


def create_knowledge_base(app, name: str) -> dict:
    response = request(app, "POST", "/api/knowledge-bases", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def upload(app, knowledge_base_id: str, filename: str, content: bytes) -> dict:
    response = request(
        app,
        "POST",
        f"/api/knowledge-bases/{knowledge_base_id}/documents",
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def indexed_app(tmp_path):
    settings = Settings(
        data_dir=tmp_path / "data",
        qdrant_path=tmp_path / "data" / "qdrant",
        max_file_bytes=1024 * 1024,
        max_knowledge_base_bytes=5 * 1024 * 1024,
    )
    index = QdrantChunkIndex(
        settings,
        collection_name=f"test_chunks_{uuid4().hex}",
    )
    embeddings = FakeEmbeddingEngine()
    return create_app(settings, vector_index=index, embedding_engine=embeddings)


def test_parser_preserves_markdown_txt_docx_and_pdf_locations(tmp_path) -> None:
    markdown = tmp_path / "guide.md"
    markdown.write_text("# State\nCheckpoints persist graph state.\n\n## Memory\nMemory is separate.", encoding="utf-8")
    text = tmp_path / "notes.txt"
    text.write_text("First paragraph.\n\nSecond paragraph.", encoding="utf-8")
    docx_path = tmp_path / "guide.docx"
    docx = Document()
    docx.add_heading("Tools", level=1)
    docx.add_paragraph("Tools call external functions.")
    docx.save(docx_path)
    pdf_path = tmp_path / "guide.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "State persistence stores checkpoints.")
    pdf.save(pdf_path)
    pdf.close()

    parser = DocumentParser()
    markdown_sections = parser.parse(markdown)
    text_sections = parser.parse(text)
    docx_sections = parser.parse(docx_path)
    pdf_sections = parser.parse(pdf_path)

    assert markdown_sections[0].heading == "State"
    assert markdown_sections[0].locator == "heading: State"
    assert text_sections[0].locator == "paragraph 1"
    assert docx_sections[0].heading == "Tools"
    assert pdf_sections[0].locator == "page 1"


@pytest.mark.parametrize("extension", ["docx", "pdf"])
def test_damaged_office_files_fail_as_input_errors(indexed_app, extension):
    kb = create_knowledge_base(indexed_app, "damaged")["id"]
    doc = upload(indexed_app, kb, "notes." + extension, b"not a valid document")
    url = f"/api/knowledge-bases/{kb}/documents/{doc['id']}"
    response = request(indexed_app, "POST", url + "/index")
    assert response.status_code == 422
    assert extension.upper() in response.json()["detail"]
    task = request(indexed_app, "GET", url + "/tasks").json()[-1]
    assert task["status"] == "failed" and task["error_message"] == response.json()["detail"]
    assert not indexed_app.state.indexing_service.embedding_engine.passages


def test_docx_size_checked_before_loading(tmp_path, monkeypatch):
    from zipfile import ZIP_DEFLATED, ZipFile

    path = tmp_path / "sample.docx"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("a.xml", "a" * 600)
        archive.writestr("b.xml", "b" * 600)
    monkeypatch.setattr("evidence_rag.indexing.MAX_DOCX_BYTES", 1024)
    monkeypatch.setattr("evidence_rag.indexing.Document", lambda _: pytest.fail("unexpected DOCX load"))
    with pytest.raises(DocumentParseError, match="解压"):
        DocumentParser().parse(path)


def test_parser_limits_pages_and_extracted_text(tmp_path, monkeypatch):
    path = tmp_path / "sample.pdf"
    with pymupdf.open() as pdf:
        for _ in range(2):
            pdf.new_page().insert_text((72, 72), "state")
        pdf.save(path)
    monkeypatch.setattr("evidence_rag.indexing.MAX_PDF_PAGES", 1)
    with pytest.raises(DocumentParseError, match="页数"):
        DocumentParser().parse(path)
    monkeypatch.setattr("evidence_rag.indexing.MAX_PDF_PAGES", 2)
    monkeypatch.setattr("evidence_rag.indexing.MAX_PDF_CHARS", 8)
    with pytest.raises(DocumentParseError, match="文本"):
        DocumentParser().parse(path)


def test_text_parsing_preserves_boundaries_and_limits_small_paragraphs(tmp_path, monkeypatch):
    parser = DocumentParser()
    text = tmp_path / "notes.txt"
    text.write_bytes(b"first\r\nline two\r\n \t\r\n\r\nsecond")
    assert parser.parse(text) == [
        ParsedSection("first\nline two", None, "paragraph 1"),
        ParsedSection("second", None, "paragraph 2"),
    ]
    markup = tmp_path / "guide.markdown"
    markup.write_text("intro\n# Title  \nalpha\n\nbeta", encoding="utf-8-sig")
    assert parser.parse(markup)[1] == ParsedSection("alpha\n\nbeta", "Title", "heading: Title")
    monkeypatch.setattr("evidence_rag.indexing.MAX_CHUNKS", 1)
    for path in (markup, text):
        with pytest.raises(DocumentParseError, match="片段过多"):
            parser.parse(path)
    with pytest.raises(DocumentParseError, match="片段过多"):
        chunk_sections([ParsedSection("abcdefghijkl", None, "1")], chunk_size=6, overlap=0)


def test_controlled_corpus_uses_the_same_upload_scope_as_the_app(tmp_path, monkeypatch):
    from scripts import run_controlled_evaluation as controlled

    monkeypatch.setattr(controlled, "MultilingualE5EmbeddingEngine", lambda _: FakeEmbeddingEngine())
    settings = Settings(data_dir=tmp_path, qdrant_path=tmp_path / "vectors", qdrant_mode="local")
    index = QdrantChunkIndex(settings)
    try:
        _, kb, retriever = controlled.build_services(settings, index)
        assert len(retriever.indexing_service.searchable_versions(kb)) == 6
    finally:
        index.close()


def test_chunking_preserves_section_heading_and_locator() -> None:
    sections = [
        ParsedSection(
            text="state " * 80,
            heading="State",
            locator="heading: State",
        )
    ]

    chunks = chunk_sections(sections, chunk_size=80, overlap=16)

    assert len(chunks) > 1
    assert {chunk.heading for chunk in chunks} == {"State"}
    assert {chunk.locator for chunk in chunks} == {"heading: State"}
    assert all("state" in chunk.text for chunk in chunks)


def test_e5_uses_required_query_and_passage_prefixes() -> None:
    assert MultilingualE5EmbeddingEngine.prefix_passage("hello") == "passage: hello"
    assert MultilingualE5EmbeddingEngine.prefix_query("你好") == "query: 你好"


def test_qdrant_chunk_index_closes_the_created_client() -> None:
    index = QdrantChunkIndex(Settings())
    client = CloseRecordingClient()
    index._client = client

    index.close()

    assert client.close_calls == 1
    assert index._client is None


def test_indexes_markdown_and_retrieves_english_evidence_for_chinese_query(indexed_app) -> None:
    knowledge_base = create_knowledge_base(indexed_app, "LangGraph")
    document = upload(
        indexed_app,
        knowledge_base["id"],
        "state.md",
        b"# State\nState persistence stores graph checkpoints for later recovery.",
    )

    indexed = request(
        indexed_app,
        "POST",
        f"/api/knowledge-bases/{knowledge_base['id']}/documents/{document['id']}/index",
    )
    results = indexed_app.state.indexing_service.search(knowledge_base["id"], "状态如何保存？")

    assert indexed.status_code == 200, indexed.text
    assert indexed.json()["status"] == "completed"
    assert results[0]["original_filename"] == "state.md"
    assert results[0]["locator"] == "heading: State"
    assert "checkpoints" in results[0]["text"]
    assert indexed_app.state.indexing_service.embedding_engine.passages
    assert indexed_app.state.indexing_service.embedding_engine.queries == ["状态如何保存？"]


def test_qdrant_filter_prevents_cross_knowledge_base_retrieval(indexed_app) -> None:
    first = create_knowledge_base(indexed_app, "A")
    second = create_knowledge_base(indexed_app, "B")
    first_document = upload(indexed_app, first["id"], "a.md", b"# State\nState is from A.")
    second_document = upload(indexed_app, second["id"], "b.md", b"# State\nState is from B.")

    assert request(indexed_app, "POST", f"/api/knowledge-bases/{first['id']}/documents/{first_document['id']}/index").status_code == 200
    assert request(indexed_app, "POST", f"/api/knowledge-bases/{second['id']}/documents/{second_document['id']}/index").status_code == 200

    results = indexed_app.state.indexing_service.search(first["id"], "状态")

    assert [result["original_filename"] for result in results] == ["a.md"]


def test_pdf_page_is_retained_as_citation_locator(indexed_app, tmp_path) -> None:
    source = tmp_path / "source.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "State persistence stores checkpoints.")
    pdf.save(source)
    pdf.close()
    knowledge_base = create_knowledge_base(indexed_app, "PDF")
    document = upload(indexed_app, knowledge_base["id"], "source.pdf", source.read_bytes())

    response = request(
        indexed_app,
        "POST",
        f"/api/knowledge-bases/{knowledge_base['id']}/documents/{document['id']}/index",
    )
    results = indexed_app.state.indexing_service.search(knowledge_base["id"], "状态")

    assert response.status_code == 200, response.text
    assert results[0]["locator"] == "page 1"
    assert "checkpoints" in results[0]["text"]


def test_empty_pdf_fails_task_instead_of_claiming_it_was_indexed(indexed_app, tmp_path) -> None:
    source = tmp_path / "empty.pdf"
    pdf = pymupdf.open()
    pdf.new_page()
    pdf.save(source)
    pdf.close()
    knowledge_base = create_knowledge_base(indexed_app, "扫描件")
    document = upload(indexed_app, knowledge_base["id"], "empty.pdf", source.read_bytes())

    response = request(
        indexed_app,
        "POST",
        f"/api/knowledge-bases/{knowledge_base['id']}/documents/{document['id']}/index",
    )
    tasks = request(
        indexed_app,
        "GET",
        f"/api/knowledge-bases/{knowledge_base['id']}/documents/{document['id']}/tasks",
    )

    assert response.status_code == 422
    assert tasks.json()[-1]["status"] == "failed"


def test_embedding_model_change_requires_and_then_runs_rebuild(indexed_app) -> None:
    knowledge_base = create_knowledge_base(indexed_app, "重建")
    first = upload(indexed_app, knowledge_base["id"], "first.md", b"# State\nFirst state document.")
    assert request(indexed_app, "POST", f"/api/knowledge-bases/{knowledge_base['id']}/documents/{first['id']}/index").status_code == 200
    indexed_app.state.indexing_service.embedding_engine = FakeEmbeddingEngine("fake-e5-v2")
    second = upload(indexed_app, knowledge_base["id"], "second.md", b"# State\nSecond state document.")

    changed_model = request(
        indexed_app,
        "POST",
        f"/api/knowledge-bases/{knowledge_base['id']}/documents/{second['id']}/index",
    )
    rebuilt = request(indexed_app, "POST", f"/api/knowledge-bases/{knowledge_base['id']}/rebuild-index")
    status = request(indexed_app, "GET", f"/api/knowledge-bases/{knowledge_base['id']}/index-status")

    assert changed_model.status_code == 409
    assert "重建" in changed_model.json()["detail"]
    assert rebuilt.status_code == 200, rebuilt.text
    assert status.json()["embedding_model"] == "fake-e5-v2"
    assert status.json()["status"] == "ready"

@pytest.mark.parametrize("with_paragraphs", [False, True])
def test_docx_tables_are_indexed_in_document_order(tmp_path, with_paragraphs):
    path = tmp_path / "table.docx"
    doc = Document()
    if with_paragraphs:
        doc.add_paragraph("before")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "alpha"
    table.cell(0, 1).text = "beta"
    if with_paragraphs:
        doc.add_paragraph("after")
    doc.save(path)
    sections = DocumentParser().parse(path)
    assert [s.text for s in sections] == (["before", "alpha", "beta", "after"] if with_paragraphs else ["alpha", "beta"])
    assert next(s for s in sections if s.text == "beta").locator == "table 1, row 1, cell 2"


def test_failed_upsert_is_cleaned_and_cleanup_failure_is_not_searchable(indexed_app, monkeypatch):
    kb = create_knowledge_base(indexed_app, "failed-write")
    doc = upload(indexed_app, kb["id"], "source.txt", b"unusualkeyword source")
    index = indexed_app.state.indexing_service.index
    original_upsert = index.upsert_chunks
    original_delete = index.delete_document_vectors
    calls = 0
    def write_then_fail(**kwargs):
        original_upsert(**kwargs)
        raise RuntimeError("timeout after write")
    def delete_fails_after_initial(*args):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("delete unavailable")
        original_delete(*args)
    monkeypatch.setattr(index, "upsert_chunks", write_then_fail)
    monkeypatch.setattr(index, "delete_document_vectors", delete_fails_after_initial)
    response = request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index")
    assert response.status_code == 500
    assert index.list_chunks(kb["id"])
    assert not indexed_app.state.retriever.hybrid_search(kb["id"], "unusualkeyword")
    assert indexed_app.state.services.database.get_document(kb["id"], doc["id"])["status"] == "failed"
    monkeypatch.setattr(index, "delete_document_vectors", original_delete)
    indexed_app.state.indexing_service.recover_interrupted_indexes()
    assert not index.list_chunks(kb["id"])


def test_rebuild_continues_after_document_failure(indexed_app):
    kb = create_knowledge_base(indexed_app, "partial-rebuild")
    docs = [upload(indexed_app, kb["id"], f"{i}.txt", f"content {i}".encode()) for i in range(3)]
    for doc in docs:
        assert request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index").status_code == 200
    indexed_app.state.services.storage_path_for(docs[1]["id"]).write_text("", encoding="utf-8")
    response = request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/rebuild-index")
    assert response.status_code == 500
    assert "1.txt" in response.json()["detail"]
    assert {c["original_filename"] for c in indexed_app.state.indexing_service.index.list_chunks(kb["id"])} == {"0.txt", "2.txt"}
    failed = indexed_app.state.services.database.get_document(kb["id"], docs[1]["id"])
    assert failed["status"] == "failed"
    assert failed["task"]["error_message"] == "文档不包含可提取文本"


@pytest.mark.parametrize("count", [1, 3])
def test_high_frequency_exact_keywords_are_reliable(indexed_app, count):
    kb = create_knowledge_base(indexed_app, "keywords")
    for i in range(count):
        doc = upload(indexed_app, kb["id"], f"{i}.txt", f"sharedkeyword unique{i}".encode())
        assert request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index").status_code == 200
    retriever = indexed_app.state.retriever
    retriever.min_vector_score = 2.0
    results = retriever.hybrid_search(kb["id"], "sharedkeyword")
    assert len(results) == count
    assert retriever.has_reliable_evidence(results)


def test_precomputed_query_vector_is_reused(indexed_app):
    kb = create_knowledge_base(indexed_app, "vector-reuse")
    doc = upload(indexed_app, kb["id"], "source.txt", b"sharedkeyword")
    assert request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index").status_code == 200
    retriever = indexed_app.state.retriever
    engine = retriever.indexing_service.embedding_engine
    vector = engine.embed_queries(["sharedkeyword"])[0]
    retriever.vector_search(kb["id"], "sharedkeyword", query_vector=vector)
    retriever.hybrid_search(kb["id"], "sharedkeyword", query_vector=vector)
    assert engine.queries == ["sharedkeyword"]


def test_state_update_failure_after_write_cleans_vectors(indexed_app):
    kb = create_knowledge_base(indexed_app, "state-error")
    doc = upload(indexed_app, kb["id"], "source.txt", b"state failure source")
    database = indexed_app.state.services.database
    with database.connection() as db:
        db.execute("""CREATE TRIGGER fail_ready BEFORE UPDATE ON index_states WHEN NEW.status = 'ready'
                      BEGIN SELECT RAISE(ABORT, 'database failure'); END""")
    response = request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index")
    assert response.status_code == 500
    assert not indexed_app.state.indexing_service.index.list_chunks(kb["id"])
    assert database.get_document(kb["id"], doc["id"])["status"] == "failed"
    assert database.get_index_state(kb["id"])["status"] == "failed"


def test_startup_recovery_cleans_interrupted_vectors(indexed_app):
    kb = create_knowledge_base(indexed_app, "interrupted")
    doc = upload(indexed_app, kb["id"], "source.txt", b"interrupted source")
    service = indexed_app.state.indexing_service
    assert request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index").status_code == 200
    with service.lifecycle.database.connection() as db:
        db.execute("UPDATE document_versions SET status='running' WHERE id=?", (doc["version_id"],))
    service.recover_interrupted_indexes()
    assert not service.index.list_chunks(kb["id"])
    assert service.lifecycle.database.get_document(kb["id"], doc["id"])["status"] == "failed"
    assert service.index_status(kb["id"])["status"] == "failed"


def test_batch_failure_removes_earlier_points_and_retry_keeps_indices(indexed_app, monkeypatch):
    monkeypatch.setattr("evidence_rag.indexing.INDEX_BATCH_SIZE", 2)
    kb = create_knowledge_base(indexed_app, "batch")["id"]
    doc = upload(indexed_app, kb, "batch.txt", b"a\n\nb\n\nc")
    service = indexed_app.state.indexing_service
    original = service.embedding_engine.embed_passages
    batches = []

    def embed(texts):
        batches.append(texts)
        if len(batches) == 2:
            raise RuntimeError("interrupted")
        return original(texts)

    monkeypatch.setattr(service.embedding_engine, "embed_passages", embed)
    url = f"/api/knowledge-bases/{kb}/documents/{doc['id']}"
    assert request(indexed_app, "POST", url + "/index").status_code == 500
    assert batches == [["a", "b"], ["c"]]
    assert service.index.list_chunks(kb) == []
    assert request(indexed_app, "POST", url + "/retry").is_success
    assert request(indexed_app, "POST", url + "/index").is_success
    assert sorted(c["chunk_index"] for c in service.index.list_chunks(kb)) == [0, 1, 2]


def test_rebuild_excludes_conflicting_writes_and_does_not_duplicate_queued_tasks(indexed_app, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    kb = create_knowledge_base(indexed_app, "busy")["id"]
    doc = upload(indexed_app, kb, "a.txt", b"state")
    service = indexed_app.state.indexing_service
    started, resume = Event(), Event()
    original = service.embedding_engine.embed_passages

    def embed(texts):
        started.set()
        assert resume.wait(5)
        return original(texts)

    monkeypatch.setattr(service.embedding_engine, "embed_passages", embed)
    base = f"/api/knowledge-bases/{kb}"
    url = f"{base}/documents/{doc['id']}"
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(service.rebuild_knowledge_base, kb)
        try:
            assert started.wait(5)
            assert service.index_status(kb)["status"] == "rebuilding"
            for method, path in (("POST", base + "/rebuild-index"), ("DELETE", base), ("DELETE", url),
                                 ("POST", url + "/index")):
                assert request(indexed_app, method, path).status_code == 409
        finally:
            resume.set()
        assert pending.result()["status"] == "ready"
    assert [t["status"] for t in service.lifecycle.list_tasks(kb, doc["id"])] == ["completed"]
    assert request(indexed_app, "DELETE", url).is_success
    assert service.index_status(kb)["status"] == "not_indexed"
    assert service.rebuild_knowledge_base(kb)["status"] == "not_indexed"


def test_failed_index_state_still_blocks_mixed_models_and_dimensions(indexed_app):
    from evidence_rag.lifecycle import LifecycleError

    kb = create_knowledge_base(indexed_app, "mixed")["id"]
    doc = upload(indexed_app, kb, "ok.txt", b"state")
    bad = upload(indexed_app, kb, "empty.txt", b" ")
    service = indexed_app.state.indexing_service
    service.index_document(kb, doc["id"])
    with pytest.raises(LifecycleError, match="提取文本"):
        service.index_document(kb, bad["id"])
    service.embedding_engine.dimension += 1
    with pytest.raises(LifecycleError, match="重建"):
        service.search(kb, "state")
    with pytest.raises(LifecycleError, match="维度"):
        service.rebuild_knowledge_base(kb)
    assert service.lifecycle.database.completed_versions(kb) == {doc["version_id"]}
    assert len(service.index.list_chunks(kb)) == 1
    service.embedding_engine = FakeEmbeddingEngine("new")
    with pytest.raises(LifecycleError, match="重建"):
        service.index_document(kb, bad["id"])


def test_empty_library_skips_embedding_and_cached_search_only_tokenizes_question(indexed_app, monkeypatch):
    from evidence_rag import retrieval

    kb = create_knowledge_base(indexed_app, "中文")["id"]
    retriever = indexed_app.state.retriever
    assert retriever.hybrid_search(kb, "空库") == []
    assert retriever.indexing_service.embedding_engine.queries == []
    doc = upload(indexed_app, kb, "state.md", "\ufeff# 恢复\n排课的检查点".encode())
    retriever.indexing_service.index_document(kb, doc["id"])
    retriever.min_vector_score = 2
    assert not retriever.has_reliable_evidence(retriever.hybrid_search(kb, "今日的天气"))
    calls = []
    original = retrieval.tokenize_for_bm25
    monkeypatch.setattr(retrieval, "tokenize_for_bm25", lambda text: calls.append(text) or original(text))
    results = retriever.hybrid_search(kb, "排课")
    assert retriever.has_reliable_evidence(results)
    assert results[0]["locator"] == "heading: 恢复"
    assert calls == ["排课"]


def test_invalid_embedding_dimension_is_never_cached(tmp_path, monkeypatch):
    from unittest.mock import Mock

    engine = MultilingualE5EmbeddingEngine(Settings(embedding_model_dir=tmp_path))
    (tmp_path / "model.safetensors").touch()
    download = Mock(return_value=str(tmp_path))
    monkeypatch.setattr("evidence_rag.indexing.snapshot_download", download)
    model = Mock()
    model.get_sentence_embedding_dimension.side_effect = [1, 384]
    monkeypatch.setattr("evidence_rag.indexing.SentenceTransformer", Mock(return_value=model))
    with pytest.raises(RuntimeError, match="维度"):
        engine._get_model()
    assert engine._get_model() is model
    assert download.called


def test_delete_during_hybrid_search_excludes_stale_vector_hit(indexed_app, monkeypatch):
    kb = create_knowledge_base(indexed_app, "concurrent-delete")["id"]
    doc = upload(indexed_app, kb, "a.txt", b"state")
    service = indexed_app.state.indexing_service
    service.index_document(kb, doc["id"])
    original = service.index.search

    def search(*args):
        results = original(*args)
        service.lifecycle.delete_document(kb, doc["id"])
        return results

    monkeypatch.setattr(service.index, "search", search)
    assert indexed_app.state.retriever.hybrid_search(kb, "state") == []
