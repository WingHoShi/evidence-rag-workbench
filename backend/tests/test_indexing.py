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
    assert indexed_app.state.services.database.get_document(kb["id"], docs[1]["id"])["status"] == "failed"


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


def test_state_update_failure_after_write_cleans_vectors(indexed_app, monkeypatch):
    kb = create_knowledge_base(indexed_app, "state-error")
    doc = upload(indexed_app, kb["id"], "source.txt", b"state failure source")
    database = indexed_app.state.services.database
    original = database.upsert_index_state
    def fail_ready(*args, **kwargs):
        if args[3] == "ready":
            raise RuntimeError("database failure")
        return original(*args, **kwargs)
    monkeypatch.setattr(database, "upsert_index_state", fail_ready)
    response = request(indexed_app, "POST", f"/api/knowledge-bases/{kb['id']}/documents/{doc['id']}/index")
    assert response.status_code == 500
    assert not indexed_app.state.indexing_service.index.list_chunks(kb["id"])
    assert database.get_document(kb["id"], doc["id"])["status"] == "failed"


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
