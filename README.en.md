<div align="center">

# Evidence Studio

**A local RAG knowledge workbench: follow citations back to their sources.**

![API · FastAPI](https://img.shields.io/badge/API-FastAPI-087F73?style=flat-square)
![Vectors · Qdrant](https://img.shields.io/badge/Vectors-Qdrant-B34566?style=flat-square)
![Ranking · BM25 + RRF](https://img.shields.io/badge/Ranking-BM25%20%2B%20RRF-4257A3?style=flat-square)
![UI · React](https://img.shields.io/badge/UI-React-325B7C?style=flat-square)

[简体中文](README.md) · **English**

[Walkthrough](#walkthrough) · [Product and features](#product-and-features) · [Example](#example) · [Download and install](#download-and-install) · [Using the app](#using-the-app) · [Architecture](#architecture) · [Evaluation](#evaluation) · [FAQ](#faq) · [Privacy](#privacy-and-limitations)

</div>

## Walkthrough

Can scheduling resume from a checkpoint after a crash? Follow the citation to the source, then reopen the saved passage from your chat history.

[![Watch the 32-second Evidence Studio demo](docs/media/intro.webp)](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)

[Watch the demo · 32 s · 1080p](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64) · Chinese UI and captions, sample data and simulated API responses.

## Product and features

Evidence Studio organizes local documents into searchable knowledge bases, answers questions using retrieval-augmented generation (RAG), and keeps snapshots of cited passages. It is intended for individual study, technical documentation lookup, and organizing reference material; the included fictional documents demonstrate finding recovery steps in a troubleshooting guide.

| Module | Input and purpose | Result and limits |
| --- | --- | --- |
| Knowledge bases | Create multiple bases and select the current scope | Retrieval and conversation history are isolated by knowledge base |
| Document import | Batch upload Markdown (`.md`, `.markdown`), TXT, DOCX, and text-layer PDF | Start indexing after upload; scans need separate OCR |
| Index and retrieval | Parse and chunk documents, embed locally with multilingual-e5-small | Qdrant vector search and BM25 term search, fused using RRF |
| Grounded questions | A question, the current base, and retrieved passages | An answer with citations; the system can abstain when evidence is insufficient |
| Citations and history | Open citations in answers or history | Inspect saved passages, locations, and versions; snapshots survive individual document deletion |
| Model settings | Your OpenAI-compatible endpoint, model name, and key | Save local settings and test the connection; no model quota is included |
| Evaluation | Controlled cases or a separate document acceptance set | Inspect retrieval hits, actual citations, and abstention separately; see the [evaluation notes](docs/evaluation.md) |

Default limits are 20 MiB per file and 100 MiB per knowledge base; see the [configuration template](.env.example). Deleting an entire knowledge base also deletes its history; deleting a single document does not erase historical snapshots.

## Example

| Step | Content |
| --- | --- |
| Input | “If the scheduling node crashes, do we need to collect student information again?” |
| Inspect citation | Open `[S1]` in the answer and examine [checkpoint_guide.md](evaluation/controlled_docs/checkpoint_guide.md) |
| Check the source | The fictional Campus Planner saves a checkpoint after intake. After a scheduling crash, it resumes from the last completed checkpoint; a checkpoint belongs to the same `thread_id`. |

![Citation S1 showing checkpoint recovery steps](docs/images/citation-example.png)

For another example, upload [workflow_design.md](evaluation/controlled_docs/workflow_design.md) and ask how to handle a calendar API 5xx versus a missing course name. The source specifies at most three attempts for the former, including the initial request; the latter requires pausing for clarification.

## Download and install

**The current distribution is source code + Docker; no prebuilt installer is provided.** Download the source archive from [GitHub Releases](https://github.com/WingHoShi/evidence-rag-workbench/releases):

- [Download the v1.0.0 source ZIP](https://github.com/WingHoShi/evidence-rag-workbench/releases/download/v1.0.0/evidence-rag-workbench-v1.0.0.zip) and extract it.
- Or clone with Git:

```sh
git clone https://github.com/WingHoShi/evidence-rag-workbench.git
cd evidence-rag-workbench
```

**Requirements:** Docker Desktop or Docker Engine with Compose **2.24+**, running Linux containers. The first build and model download require network access. On Windows, run this in PowerShell from the project root the first time:

```powershell
& '.\Evidence Studio.cmd' -Build
```

After the build, double-click `Evidence Studio.cmd` for normal launches. On macOS / Linux, run from the project root:

```sh
docker compose up -d --build
```

Open **[http://127.0.0.1:8000](http://127.0.0.1:8000)**. When rebuilding after a code update, Windows users should run the command with `-Build` again; Compose users should rerun the build command above. See the [setup guide](docs/setup.md) for details and troubleshooting. The interface and additional guides are in Chinese.

### First use

1. Download and extract the source or clone the repository; install and start Docker.
2. Run the command for your system above and open the local address in a browser.
3. Create a knowledge base, upload [checkpoint_guide.md](evaluation/controlled_docs/checkpoint_guide.md), and start indexing manually. The first indexing run downloads the E5 model from ModelScope and may take time.
4. In model settings (「模型设置」), enter your OpenAI-compatible chat API base URL, model name, and your own API key, then save. Do not include the full `/chat/completions` path in the base URL.
5. Ask “If the scheduling node crashes, do we need to collect student information again?” Open the answer's citation and compare it with the source.

> You can import and index without a generation model. Saving settings makes no model call; connection tests and questions may incur charges. The project provides no public model quota. Complete settings saved in the UI take precedence over `.env`.

## Using the app

### From import to verification

1. Upload files to the intended knowledge base and check their status. Uploading does not finish indexing automatically; after a batch upload, you can start all indexing tasks.
2. Ask a question after indexing. Open a citation to inspect the corresponding source passage.
3. Revisit answers and citation snapshots in history. Removing an uploaded copy in the app does not modify the original source file.
4. Check important conclusions yourself: valid citation labels do not prove that every claim is supported by the source.

### Data and maintenance

| Location | Contents |
| --- | --- |
| Docker named volume `app_data` | SQLite application data and uploaded copies |
| Docker named volume `qdrant_storage` | Vectors and source metadata |
| Docker named volume `model_cache` | Embedding model cache |
| Host directory `runtime-config/` | UI model settings, including the plaintext API key |

Before backup, identify the matching application database, uploaded files, and vectors, and protect the separately mounted configuration directory. Compose project names affect volume selection; check volume names and backups before migration or renaming a directory. `docker compose down` retains named volumes; adding `-v` deletes their data and is not a normal restart. See [data and maintenance](docs/setup.md#数据与维护).

<details>
<summary>Check status and logs</summary>

```sh
docker compose ps
docker compose logs --tail 100 api
```

The health endpoint is [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health); a health check does not replace an end-to-end upload, indexing, and real question test.

</details>

## Architecture

```mermaid
flowchart LR
    U[User] --> UI[React + TypeScript]
    UI --> API[FastAPI]
    API --> P[Parse and chunk]
    P --> E[Local E5 embeddings]
    E --> Q[Qdrant]
    API --> R[Vector search + BM25]
    Q --> R
    R --> F[RRF rank fusion]
    F --> L[OpenAI-compatible model service]
    L --> V[Citation label validation]
    V -->|SSE events| UI
    API --> DB[SQLite: documents, conversations and snapshots]
```

| Design | Implementation and trade-off |
| --- | --- |
| Retrieval | [Indexing](backend/src/evidence_rag/indexing.py) uses local multilingual-e5-small; [retrieval](backend/src/evidence_rag/retrieval.py) fuses vector and BM25 ranks with RRF rather than adding scores on different scales. |
| Answering | The [answer service](backend/src/evidence_rag/answering.py) checks candidate evidence, buffers the full answer, and validates citation labels before returning SSE events. This can catch invalid labels before display, at the cost of a longer initial wait. |
| Traceability | The [database](backend/src/evidence_rag/database.py) stores history and citation snapshots for later inspection; privacy cleanup must therefore include history and backups. |
| Configuration | [Model settings](backend/src/evidence_rag/model_config.py) are stored locally. A complete UI configuration takes precedence over environment configuration; changing the endpoint requires re-entering the key. |

## Evaluation

Retrieving a document and actually citing it are different outcomes. The project checks:

1. Whether an expected document appears in the top five retrieval results.
2. Whether an actual citation includes an expected document; the [event parser](backend/src/evidence_rag/live_evaluation.py) filters using `done.citation_labels`.
3. Whether the system abstains without evidence and avoids refusing when evidence is sufficient.

The repository contains **40 original controlled cases** and a separate **10-question LangGraph document acceptance set**; the corpora and scopes differ. The 2026-12-26 controlled run evaluated retrieval only. A legacy script counted all candidate sources as citations, so its figures cannot establish answer quality. See the [evaluation notes](docs/evaluation.md) for historical observations, metric definitions, and reproduction conditions; these results are not an accuracy guarantee for all documents or answers.

## Project structure and documentation

```text
backend/src/evidence_rag/   Backend, indexing, retrieval, answering, persistence
frontend/                   React + TypeScript workbench
evaluation/                 Controlled documents and evaluation cases
scripts/                    Startup and evaluation scripts
docs/                       Setup, API and evaluation guides
compose.yaml                Compose configuration for the app and Qdrant
Evidence Studio.cmd         Windows launcher
```

- [Setup and configuration](docs/setup.md): installation, volumes, backups, and native development.
- [API and SSE events](docs/api.md): request and event formats.
- [Evaluation and reproduction](docs/evaluation.md) · [Evaluation materials](evaluation/README.md): scope, materials, and metrics.
- [Report an issue or share feedback](https://github.com/WingHoShi/evidence-rag-workbench/issues).

## FAQ

**The page does not open or the port is occupied.** Check the Docker engine and containers with `docker compose ps` and the logs. The default binding is local port 8000; avoid starting another development service on the same port.

**Can I use it without an API key?** Import and indexing work without one; answer generation requires your own compatible service. Check the endpoint, model access, quota, and network. Connection tests may incur charges.

**Why is first indexing slow?** E5 must first be downloaded or loaded, and CPU indexing takes time. Check the task status and errors before retrying.

**Why does a PDF fail to index?** Check whether its text can be copied; scans require separate OCR. See [product and features](#product-and-features) for formats and default limits.

**Why do I still see the old version after updating?** Rebuild after updating source: use `& '.\Evidence Studio.cmd' -Build` on Windows or `docker compose up -d --build` on other systems.

**How do I back up or reset?** Identify and back up application data, vectors, uploaded copies, and separately mounted configuration first. Deleting named volumes loses their data. Read [data and maintenance](docs/setup.md#数据与维护) before acting.

**Why did an edit to `.env` have no effect?** An existing UI configuration takes precedence; environment changes also require reloading runtime configuration. Do not delete data volumes to troubleshoot a model connection.

## Privacy and limitations

- This is a local, single-user application. Do not expose it directly to the public internet or upload documents you are not authorized to share.
- Parsing and vector indexing run locally. **The configured model provider receives the question, selected passages, and up to two earlier questions from the same conversation, each truncated to 240 characters.**
- The API key is stored in plaintext on the host at `runtime-config/model.json`. Configuration, logs, volumes, backups, and snapshots may contain keys or sensitive material; inspect and protect them before sharing.
- Valid citation labels do not verify every claim. Read the source for important conclusions. Removing a document copy does not automatically erase historical snapshots or backups.
