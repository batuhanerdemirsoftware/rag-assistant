# Architecture

The system has two processes that share one PostgreSQL database: the **web app** (chat, admin UI, APIs, question answering) and the **indexing worker**. Each connects with its own database role.

## Components

| Component | Role | What it does |
|---|---|---|
| `web` (FastAPI) | `rag_web` | Chat UI and `/api/ask`, escalations, admin UI and `/api/documents`, `/health`. Loads the embedder and reranker once at start. |
| `worker` | `rag_worker` | Leases queued documents, parses, chunks, embeds, swaps chunks in. Runs on an internal Docker network with no internet route. |
| `migrate` | `rag_owner` | Alembic migrations (DDL and grants), then exits. |
| `seed` | `rag_web` | Uploads the demo documents through the same code path as the admin UI, then exits. |
| PostgreSQL 16 + pgvector 0.8 | superuser only at init | Creates the roles, the `rag` schema and the `vector` extension (in its own `extensions` schema). |

Code layout (`src/ragassist/`):

| Module | Responsibility |
|---|---|
| `ingest/validate.py` | Upload checks before any parser runs (type by magic bytes, ZIP limits, size). |
| `ingest/loaders.py` | PDF (pypdf), DOCX (python-docx) and Markdown → sections with heading and page. |
| `ingest/chunker.py` | Sentence-aligned chunks with one sentence of overlap, never across sections. |
| `models.py`, `model_files.py` | ONNX embedder and cross-encoder; pinned revisions and SHA-256 checks. |
| `indexer.py`, `worker.py` | Lease, index, atomic swap, retries; the polling loop. |
| `retrieval.py` | Vector + full-text search, reciprocal-rank fusion, reranking. |
| `llm/` | Prompt, offline mock and fabricating models, Gemini client. |
| `guard.py` | Strict output parsing and the citation / number / support checks. |
| `answer.py` | The question pipeline, token budget, question log. |
| `documents.py` | Upload, activate/deactivate, re-index, seed (shared by UI, API and CLI). |
| `evaluation.py` | Eval runner, metrics, threshold sweep, reports. |
| `web/` | FastAPI app, security helpers, templates, static JS/CSS. |

## Answering one question

```mermaid
sequenceDiagram
    participant U as Browser
    participant W as web
    participant DB as PostgreSQL
    participant M as LLM (mock / Gemini)
    U->>W: POST /api/ask {question}
    W->>W: clean, length check, per-client rate limit
    W->>W: embed query (bge-small, local)
    W->>DB: top 20 by vector (HNSW) + top 20 by full-text, active documents only
    W->>W: RRF fusion → top 12 → cross-encoder scores
    alt best score < MIN_RERANK_SCORE
        W->>DB: log question (refused, low_retrieval_score)
        W-->>U: "I can't confirm that" + escalation token
    else
        W->>DB: reserve worst-case tokens for today (atomic)
        W->>M: numbered, escaped sources + question
        M-->>W: JSON draft (sentences + source numbers)
        W->>W: guard: parse strictly, check citations, numbers, support
        W->>DB: settle token usage, log question and citations
        W-->>U: cited answer, or refusal with a reason
    end
    U->>W: POST /api/escalations {question_id, token, note}
    W->>DB: insert once per question (ON CONFLICT DO NOTHING)
```

## Document life cycle

```mermaid
stateDiagram-v2
    [*] --> pending: upload (deduplicated by SHA-256)
    pending --> indexing: worker leases it (SKIP LOCKED, token + 1)
    indexing --> ready: chunks swapped in, one transaction
    indexing --> pending: transient error, back-off (attempts < max)
    indexing --> failed: unreadable file, or attempts exhausted
    indexing --> indexing: lease expired, another worker takes over
    ready --> pending: re-index requested, or model/chunker version changed
    failed --> pending: re-index requested
```

The lease is not renewed while a document is processed. With several workers, a document that takes longer than `LEASE_SECONDS` (300 s by default) to parse and embed is leased again and indexed twice; fencing keeps the result correct, but the work is repeated and each re-lease uses up an attempt. Keep `LEASE_SECONDS` above the slowest expected document, or add a heartbeat that extends the lease.

`active` is independent of the status: a deactivated document keeps its chunks but is excluded by the retrieval query, so reactivation is instant.

While a document is re-indexed, its previous chunks stay searchable; the new ones replace them in the same transaction that marks it `ready`. A worker only commits if `lease_token` is still the one it leased with, so a run that stalled past its lease cannot overwrite the run that replaced it.

## Data model

```mermaid
erDiagram
    documents ||--o{ chunks : "split into"
    questions ||--o| escalations : "may be escalated"
    documents {
        bigint id PK
        text title
        text filename
        text sha256 UK
        bytea content "original file, for re-indexing"
        bool active
        text status "pending | indexing | ready | failed"
        text index_version "embedding model + chunker version"
        int attempts
        int lease_token "fencing token"
        timestamptz lease_until
        timestamptz available_at "back-off"
    }
    chunks {
        bigint id PK
        bigint document_id FK
        int ordinal
        text heading
        int page
        text text
        vector embedding "384 dims, HNSW cosine"
        tsvector tsv "generated, GIN"
    }
    questions {
        bigint id PK
        text question
        text outcome "answered | refused"
        text reason
        text answer
        jsonb citations
        float top_score
        int input_tokens
        int output_tokens
    }
    escalations {
        bigint id PK
        bigint question_id FK, UK
        text note
        text status "open | resolved"
    }
    llm_usage {
        date day PK
        bigint tokens
    }
    admin_events {
        bigint id PK
        text actor
        text action "upload | activate | deactivate | reindex"
        bigint document_id
    }
```

## Roles and privileges

| Role | Can | Cannot |
|---|---|---|
| `rag_owner` | DDL in schema `rag` (migrations only) | — (not used by the running services) |
| `rag_worker` | read documents (including file bytes); update index status columns; insert/delete chunks | insert or (de)activate documents; read questions, escalations or admin events |
| `rag_web` | insert documents; update title, `active` and re-index columns; read chunks; insert questions, escalations, admin events; budget upserts | write chunks; read the stored file bytes; delete anything; change a document's hash or index version |

Both runtime roles have a statement timeout (web 15 s, worker 2 min). The grants are tested in `tests/integration/test_db_security.py`.

## Key decisions and trade-offs

- **Reranker score as the confidence signal.** Embedding cosine similarity is a weak signal for "is this answered here": during development, an unrelated passage could score higher than a paraphrased passage that does answer the question. A cross-encoder reads question and passage together and separated the two much more clearly; the per-case top scores and the threshold sweep in [`eval/report.md`](eval/report.md) show how answerable and out-of-scope questions spread. Trade-off: a second model to pin and ship, and CPU time on every question.
- **Hybrid retrieval with RRF.** Vector search handles paraphrases; full-text handles exact names ("Larkspur Connect", "VPN"). Reciprocal-rank fusion merges the two lists without calibrating their scores against each other. Trade-off: two queries per question (both use indexes and are cheap at this scale).
- **A threshold rule instead of a hand-picked number.** The sweep in the eval report shows every candidate threshold on the dev split, and the rule (fewest dev errors, lowest such value) picks one. The held-out split shows what that choice costs (one false refusal at v0.1.0). Trade-off: with 25 dev questions the plateau is wide; more data would narrow it.
- **A lexical guard.** The number and support checks are deterministic, explainable in a sentence and free to run. They catch the common fabrications (wrong figures, invented conditions, bogus citations) but not every misreading. An NLI or LLM-judge step would catch more, at the cost of latency, another model, and a check that itself needs evaluating.
- **The offline mock is extractive.** It quotes the best source's most relevant sentences, so the demo, tests and CI need no key and cannot hallucinate. It also means the published eval measures retrieval, the gate and the guard, not answer quality from a real LLM; the README says so.
- **Documents are their own job queue.** No broker: a status column, `available_at` for back-off and `SKIP LOCKED` leasing. This is enough for one or a few workers. Trade-off: with very high upload volume a dedicated queue would separate concerns better.
- **Original files are kept in the database** so a parser, chunker or model change can re-index everything without asking anyone to upload again. Trade-off: database size; an object store with the hash as key would be the production choice beyond a few thousand files.
- **Chunk text carries title and heading** (the embedding input is "title — heading\ntext"). Short chunks such as "Up to 5 days can be carried over" then still match questions about annual leave. The stored chunk text stays clean for citations.
- **Server-rendered admin, a small vanilla-JS chat.** No build step, a strict CSP without inline code, and the chat inserts every server string with `textContent`. Trade-off: no streaming answers.
