<div align="center">

# Evidence Studio

**Search your documents and inspect the source behind each citation.**

![API · FastAPI](https://img.shields.io/badge/API-FastAPI-087F73?style=flat-square)
![Vectors · Qdrant](https://img.shields.io/badge/Vectors-Qdrant-B34566?style=flat-square)
![Ranking · BM25 + RRF](https://img.shields.io/badge/Ranking-BM25%20%2B%20RRF-4257A3?style=flat-square)
![UI · React](https://img.shields.io/badge/UI-React-325B7C?style=flat-square)

[简体中文](README.md) · **English**　|　[Walkthrough](#walkthrough) · [Example](#example) · [Quick start](#quick-start) · [Under the hood](#under-the-hood) · [Evaluation](#evaluation) · [Privacy](#privacy)

</div>

## Walkthrough

Can scheduling resume from a checkpoint after a crash? Follow the citation to the source, then reopen the saved passage from your chat history.

[![Watch the 32-second Evidence Studio demo](docs/media/intro.webp)](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)

[Watch the demo · 32 s · 1080p](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64) · Chinese UI and captions, sample data and simulated API responses.

## Example

**“If the scheduling node crashes, do we need to collect student information again?”** Open `[S1]` and compare the answer with the [sample guide](evaluation/controlled_docs/checkpoint_guide.md). Campus Planner saves a checkpoint after intake, so it can resume scheduling with the same `thread_id`.

<details>
<summary>View the citation snapshot for the scheduling workflow</summary>

![Citation S1 showing the recovery steps in checkpoint_guide.md](docs/images/citation-example.png)

</details>

## Quick start

Start Docker with Linux containers and **Compose 2.24+**. Run these commands from the repository root.

```sh
docker compose up -d --build
docker compose ps
```

On Windows, you can also run `& '.\Evidence Studio.cmd' -Build` in PowerShell. Double-click `Evidence Studio.cmd` for subsequent launches.

1. Open <http://127.0.0.1:8000>, create a knowledge base, and upload and index [workflow_design.md](evaluation/controlled_docs/workflow_design.md). The first indexing run downloads E5 from ModelScope.
2. Under **模型设置**, enter your OpenAI-compatible chat endpoint, model name and API key. Saving the configuration makes no model call. Connection tests and questions may incur charges.
3. Ask **“How should the calendar tool handle a 5xx response and a missing course name?”** Compare the answer with the source. One failure is transient. The other requires clarification. The limit is three **attempts**, including the initial request.

<details>
<summary>Supported files, providers and updates</summary>

- Batch-index Markdown, TXT, DOCX and text PDFs. Run OCR separately on scans. Searches and conversation history stay within the selected knowledge base.
- Use your own provider account, such as DeepSeek. You can import and index documents before configuring a generation model.
- A complete configuration saved in the UI takes precedence over `.env`. Changing the endpoint requires re-entering the key. Rebuild with `-Build` after code changes when needed.
- See the [setup guide](docs/setup.md) for installation, volumes, backups and troubleshooting.

</details>

## Under the hood

A React and TypeScript client talks to FastAPI, which coordinates indexing, retrieval, generation and conversation history.

| Question | Design choice |
| --- | --- |
| How do searches handle both paraphrases and exact error codes? | [Indexing](backend/src/evidence_rag/indexing.py) uses local multilingual-e5-small embeddings and Qdrant. [Retrieval](backend/src/evidence_rag/retrieval.py) combines vector and BM25 rankings with reciprocal rank fusion (RRF), so the raw scores need no shared scale. |
| What if the model cites a missing passage? | The [answer service](backend/src/evidence_rag/answering.py) checks evidence before generation and buffers the complete answer to validate citations before sending SSE events. That delays the first visible text but catches invalid references before display. |
| Can I verify an old answer after deleting a file? | SQLite keeps the cited passage, location and version. Snapshots survive deletion of an individual document. Deleting the whole knowledge base also removes its history. |

## Evaluation

**Retrieving a document and citing it are separate outcomes.** The evaluation tracks three questions.

1. Did the expected document appear in the top five results?
2. Did the answer cite that document? The [event parser](backend/src/evidence_rag/live_evaluation.py) filters sources by `done.citation_labels`.
3. Did the system abstain when evidence was missing, and did it answer when evidence was present?

The 40 controlled cases and 10 LangGraph questions use different corpora. A legacy script counted all candidate sources as citations, so its historical figures cannot establish answer quality. Read the [evaluation notes](docs/evaluation.md) before reproducing a run.

## Privacy

- This is a local, single-user app with a Chinese interface. Parsing and embedding run locally. **Your configured model provider receives the question, selected passages and up to two earlier questions from this conversation (240 characters each).** Keep the app off the public internet and use only documents you may share.
- The API key is stored in plaintext in `runtime-config/model.json`. Protect the configuration, logs, snapshots and data volumes.
- A valid citation label cannot establish that the passage supports every claim. Open the source to verify important conclusions.

## Documentation

Additional guides are in Chinese. [Setup](docs/setup.md) · [API and SSE events](docs/api.md) · [Evaluation](docs/evaluation.md)
