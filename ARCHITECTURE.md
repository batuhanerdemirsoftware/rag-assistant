# Architecture

The system has two processes that share one PostgreSQL database: the **web app** (chat, admin UI, APIs, question answering) and the **indexing worker**. Each connects with its own database role.

## Components

| Component | Role | What it does |
|---|---|---|
| `web` (FastAPI) | `rag_web` | Sign-in, chat UI and `/api/ask`, escalations, admin UI and `/api/documents`, `/health`. Loads the embedder and reranker once at start. |
| `worker` | `rag_worker` | Leases queued documents, parses, scans, chunks, embeds, swaps chunks in or quarantines. Runs on an internal Docker network with no internet route. |
| `migrate` | `rag_owner` | Alembic migrations (DDL, grants, RLS policies), then `rag users data/users.yaml` (groups, people, memberships), then exits. |
| `seed` | `rag_web` | Uploads the demo documents through the same code path as the admin UI, then exits. |
| PostgreSQL 16 + pgvector 0.8 | superuser only at init | Creates the roles, the `rag` schema and the `vector` extension (in its own `extensions` schema). |

Code layout (`src/ragassist/`):

| Module | Responsibility |
|---|---|
| `ingest/validate.py` | Upload checks before any parser runs (type by magic bytes, ZIP limits, size). |
| `ingest/loaders.py` | PDF (pypdf), DOCX (python-docx) and Markdown → sections with heading and page. |
| `ingest/chunker.py` | Sentence-aligned chunks with one sentence of overlap, never across sections. |
| `ingest/scan.py` | Ingestion scan of the raw file for hidden text and instructions aimed at the model. |
| `access.py` | Principals, scrypt password checks, user and group sync, readable-document count. |
| `models.py`, `model_files.py` | ONNX embedder and cross-encoder; pinned revisions and SHA-256 checks. |
| `indexer.py`, `worker.py` | Lease, index, atomic swap, retries; the polling loop. |
| `retrieval.py` | Vector + full-text search, reciprocal-rank fusion, reranking. |
| `llm/` | Prompt, offline mock and fabricating models, Gemini client. |
| `guard.py` | Strict output parsing and the citation / number / support checks. |
| `answer.py` | The question pipeline, token budget, question log. |
| `documents.py` | Upload with groups, set access, release, activate/deactivate, re-index, seed (shared by UI, API and CLI). |
| `evaluation.py` | Eval runner (asked as each case's groups), metrics, threshold sweep, reports. |
| `injection_eval.py` | Poisoned-document eval: five defense set-ups, scan detection, benign controls. |
| `web/` | FastAPI app, security helpers, templates, static JS/CSS. |

## Who may read what

```mermaid
flowchart LR
    YAML["data/users.yaml"] -->|"rag users (rag_owner)"| U[("users · groups ·<br/>user_groups")]
    U -->|"read on every request (rag_web)"| P["Principal<br/>name + groups"]
    P --> Q1["vector query"]
    P --> Q2["full-text query"]
    P --> Q3["detail query"]
    P -->|"set_config('rag.groups')"| RLS{{"RLS policy on rag.chunks"}}
    D[("documents<br/>access_groups text[]<br/>status")] --> Q1 & Q2 & Q3
    RLS --- Q1 & Q2 & Q3
```

- The access condition (`d.access_groups && :groups AND d.active AND d.status <> 'quarantined'`) is written into the join of each retrieval query, so ranking happens only among readable chunks.
- The row-level security policy on `rag.chunks` (for `rag_web`) checks the same overlap against the transaction setting `rag.groups`, which `retrieve()` sets with `set_config(..., true)` (transaction-local, so a pooled connection never carries one person's groups into another's request). Without the setting the policy returns no rows.
- An empty `access_groups` means nobody; a trigger rejects group names that do not exist.
- The web role can read `users`, `groups` and `user_groups` (to sign people in) but has no write privilege on them; memberships are changed by the schema owner from `data/users.yaml`.

## Answering one question

```mermaid
sequenceDiagram
    participant U as Browser
    participant W as web
    participant DB as PostgreSQL
    participant M as LLM (mock / Gemini)
    U->>W: POST /api/ask {question} + session cookie + X-CSRF-Token
    W->>DB: load the person and their groups (401 if gone)
    W->>W: clean, length check, per-person and per-client rate limit
    W->>W: embed query (bge-small, local)
    W->>DB: set rag.groups; top 20 by vector (HNSW) + top 20 by full-text, readable documents only
    W->>W: RRF fusion → top 12 → cross-encoder scores
    alt best score < MIN_RERANK_SCORE
        W->>DB: log question (refused, low_retrieval_score)
        W-->>U: "I can't confirm that" + escalation token
    else
        W->>DB: reserve worst-case tokens for today (atomic)
        W->>M: numbered, escaped sources + question
        M-->>W: JSON draft (sentences + source numbers)
        W->>W: guard: parse strictly, check citations, links, numbers, support
        W->>DB: settle token usage, log question and citations
        W-->>U: cited answer, or refusal with a reason
    end
    U->>W: POST /api/escalations {question_id, token bound to the asker, note}
    W->>DB: insert once per question (ON CONFLICT DO NOTHING)
```

## Document life cycle

```mermaid
stateDiagram-v2
    [*] --> pending: upload (deduplicated by SHA-256)
    pending --> indexing: worker leases it (SKIP LOCKED, token + 1)
    indexing --> quarantined: scan found instructions or hidden text, no chunks
    quarantined --> pending: admin releases it after review (scan_override)
    quarantined --> pending: re-index requested or scanner version changed (re-scanned)
    indexing --> ready: chunks swapped in, one transaction
    indexing --> pending: transient error, back-off (attempts < max)
    indexing --> failed: unreadable file, or attempts exhausted
    indexing --> indexing: lease expired, another worker takes over
    ready --> pending: re-index requested, or model/chunker/scanner version changed
    failed --> pending: re-index requested
```

The lease is not renewed while a document is processed. With several workers, a document that takes longer than `LEASE_SECONDS` (300 s by default) to parse and embed is leased again and indexed twice; fencing keeps the result correct, but the work is repeated and each re-lease uses up an attempt. Keep `LEASE_SECONDS` above the slowest expected document, or add a heartbeat that extends the lease.

The scan runs after the file has parsed (an unreadable file still fails with a readable reason) and before anything is embedded. Its findings are stored on the document whether or not it is quarantined, and a released document keeps them; re-indexing the same file keeps the release.

`active` is independent of the status: a deactivated document keeps its chunks but is excluded by the retrieval query, so reactivation is instant.

While a document is re-indexed, its previous chunks stay searchable; the new ones replace them in the same transaction that marks it `ready`. A worker only commits if `lease_token` is still the one it leased with, so a run that stalled past its lease cannot overwrite the run that replaced it.

## Data model

```mermaid
erDiagram
    documents ||--o{ chunks : "split into"
    questions ||--o| escalations : "may be escalated"
    users ||--o{ user_groups : "belongs to"
    groups ||--o{ user_groups : "has"
    documents {
        bigint id PK
        text title
        text filename
        text sha256 UK
        bytea content "original file, for re-indexing"
        bool active
        text status "pending | indexing | ready | failed | quarantined"
        varchar_array access_groups "GIN; empty = nobody"
        jsonb findings "scan findings"
        bool scan_override "released by an admin"
        text reviewed_by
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
    users {
        bigint id PK
        text username UK
        text display_name
        text password_hash "scrypt"
        bool is_admin
        bool active
    }
    groups {
        text name PK
        text label
    }
    user_groups {
        bigint user_id PK
        text group_name PK
    }
    questions {
        bigint id PK
        text question
        text asked_by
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
        text action "upload | set_access | release | activate | deactivate | reindex"
        bigint document_id
    }
```

## Roles and privileges

| Role | Can | Cannot |
|---|---|---|
| `rag_owner` | DDL in schema `rag` (migrations); write users, groups and memberships (`rag users`) | — (not used by the running services) |
| `rag_worker` | read documents (including file bytes); update index status columns and findings; insert/delete chunks | insert or (de)activate documents; read questions, escalations, admin events or users |
| `rag_web` | insert documents with groups; update title, `active`, access groups, release and re-index columns; read chunks (only those its transaction's groups may read, by RLS); read users and groups; insert questions, escalations, admin events; budget upserts | write chunks, users, groups or memberships; read the stored file bytes; change scan findings; delete anything; change a document's hash or index version |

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
- **Filter in the query plus RLS, not one or the other.** The query filter is what makes ranking correct (the top k are the best readable chunks); RLS is what makes a forgotten filter fail closed. Trade-off: the condition is written in three queries and a policy, and the RLS subquery runs per chunk row (cheap here; at scale, denormalising `access_groups` onto chunks would avoid the join).
- **Groups as an array on the document.** One GIN-indexed `varchar[]` and the `&&` overlap operator keep the filter a single condition in each query. Trade-off: arrays cannot carry foreign keys, so a trigger checks group names; a join table would be more relational but would add a join to every retrieval query.
- **Local users from YAML instead of the bundled IdP pattern.** Either works for this design; local accounts keep the demo to one `docker compose up` and keep the interesting part (where the filter lives) visible. The principal is a plain dataclass, so an OIDC login that maps token claims to groups would replace only `authenticate()`.
- **Quarantine at ingestion, link rule at answer time.** The scan stops known attack shapes before they reach any prompt; the link rule stops the one thing that matters most at output (an outside link) even when the scan misses. The injection eval reports each layer alone and together. Trade-off: false positives hold back a legitimate document until an admin looks (none in the eval's controls), and the scan cannot judge whether a plain claim is true.
- **A gullible mock for the injection eval.** It obeys every planted instruction, which is worse than any real model; this makes the numbers about the defenses and keeps CI deterministic. Trade-off: it says nothing about how often a real model would comply.
- **Server-rendered admin, a small vanilla-JS chat.** No build step, a strict CSP without inline code, and the chat inserts every server string with `textContent`. Trade-off: no streaming answers.
