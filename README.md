# RAG Assistant with Citations & Hallucination Guard

[![CI](https://github.com/batuhanerdemirsoftware/rag-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/batuhanerdemirsoftware/rag-assistant/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![mypy strict](https://img.shields.io/badge/mypy-strict-blue)
![ruff](https://img.shields.io/badge/lint-ruff-261230)
![coverage gate](https://img.shields.io/badge/coverage%20gate-%E2%89%A580%25-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**A knowledge-base assistant that answers only from your documents, cites every sentence, and says "I can't confirm that" (with a hand-off to a person) when the documents don't support an answer.**

![Demo: a cited answer, the source opened, then a question the documents can't answer is refused and escalated](docs/portfolio/demo.gif)

## What it does

An internal help desk assistant for a fictional company's employee handbook, benefits guide and IT FAQ.

- **Ingests PDF, DOCX and Markdown.** Each file is checked before parsing, split into sections that keep their heading and page, chunked, and embedded with a local model (bge-small-en-v1.5 on ONNX Runtime). Chunks are stored in PostgreSQL with pgvector.
- **Retrieves with hybrid search:** vector similarity (HNSW) plus PostgreSQL full-text search, merged with reciprocal-rank fusion, then reranked by a local cross-encoder (ms-marco-MiniLM-L6-v2).
- **Answers with citations.** The model must cite a source number on every sentence. The chat shows the citations as clickable chips next to the passage they came from (document, section, page).
- **Refuses when it can't confirm.** If retrieval confidence is low, or the answer fails the guard, the user gets "I can't confirm that from the documents I have access to." and can hand the question to a person with an optional note.
- **Document admin** (web UI and bearer-token API):
  - upload;
  - re-index (the old chunks stay searchable until the new ones are swapped in);
  - activate / deactivate (inactive documents are never retrieved).
- **Admin views:** a question log with outcomes and refusal reasons, an escalation queue, and the eval report.
- **Eval:** `eval/` holds 49 questions with expected sources, split into a tuning set and a held-out set. The report covers retrieval hit-rate, "refused when it should", and how many deliberately fabricated answers the guard catches.
- **No paid key needed:** the default model is an offline extractive mock; Gemini's free tier is optional. Embedding and reranking always run locally.

| Cited answer, source highlighted | Refusal and escalation |
|---|---|
| ![Cited answer](docs/portfolio/01-cited-answer.png) | ![Refusal](docs/portfolio/02-refusal-escalation.png) |
| **Document admin** | **Eval report** |
| ![Documents](docs/portfolio/03-document-admin.png) | ![Eval](docs/portfolio/04-eval-report.png) |

## Architecture

```mermaid
flowchart LR
    subgraph web["web (role rag_web)"]
        CHAT["chat UI · POST /api/ask"] --> RET
        RET["hybrid retrieval<br/>pgvector + full-text → RRF"] --> RR["cross-encoder<br/>rerank"]
        RR --> GATE{"best score ≥<br/>threshold?"}
        GATE -->|no| REF["I can't confirm that<br/>+ escalate"]
        GATE -->|yes| LLM["LLM drafts JSON<br/>(mock or Gemini)"]
        LLM --> GUARD{"answer guard<br/>citations · numbers · support"}
        GUARD -->|fail| REF
        GUARD -->|pass| ANS["cited answer"]
        ADMIN["admin UI / API<br/>upload · re-index · activate"]
    end
    subgraph worker["worker (role rag_worker, no internet)"]
        IDX["validate → parse → chunk → embed<br/>atomic chunk swap"]
    end
    DB[("PostgreSQL + pgvector<br/>documents · chunks · questions<br/>escalations · admin_events")]
    ADMIN -->|"file bytes, status=pending"| DB
    DB -->|"lease (SKIP LOCKED)"| IDX -->|chunks + vectors| DB
    RET <--> DB
    ANS --> DB
    REF --> DB
```

More diagrams (indexing life cycle, data model, roles) and the design trade-offs are in [ARCHITECTURE.md](ARCHITECTURE.md).

## Security and reliability decisions

- **The guard is code, not a prompt.** The model is asked for JSON with a citation per sentence, but nothing trusts that. Before an answer is shown:
  - the output must parse strictly (one to six sentences, no extra fields);
  - every sentence must cite at least one source, and only sources that were actually shown to the model;
  - every number in a sentence must appear in the sources it cites;
  - at least half of a sentence's content words must appear in those sources.
- **The confidence gate uses the reranker, not embedding similarity.** Cosine similarity hardly separates "answerable" from "on-topic but not answered". The cross-encoder logit does, and the gate is checked before the model is called, so a hopeless question costs no tokens.
- **The threshold is chosen by a rule, on a tuning split only.** The rule: the lowest threshold with the fewest errors on the dev questions. The held-out test questions are reported separately and were never used for tuning (see the sweep in [`eval/report.md`](eval/report.md)).
- **Retrieved text is data, not instructions.** Sources and question are HTML-escaped inside `<source>` / `<question>` tags, so a document cannot close the fence. Hidden content (HTML comments, zero-width and bidi characters, Unicode tag characters) is removed at ingestion.
- **Uploads are untrusted:**
  - the type is decided by magic bytes;
  - DOCX archives are checked for entry count, expanded size and compression ratio (zip bombs);
  - PDFs have a page limit and encrypted ones are refused;
  - extracted text has a size limit;
  - file names are reduced to a safe base name.
- **Least privilege in PostgreSQL:**
  - the web role can store uploads but cannot write chunks or read the stored file bytes;
  - the worker can write chunks but cannot see questions, escalations or admin events;
  - each role has a statement timeout;
  - the indexing worker runs on a Docker network with no route to the internet.
- **Models are pinned and local.** Both ONNX models are fetched at a fixed Hugging Face revision and verified by SHA-256 at build time and again on every load. onnxruntime (1.32 here) sends usage telemetry by default: a packet capture showed an HTTPS connection to an external host at model load. It is switched off in code, and with the opt-out the capture showed no outbound traffic.
- **Web hardening:**
  - CSP without inline scripts or styles, and the chat renders server text with `textContent` only;
  - CSRF tokens and `SameSite=Strict` signed cookies for the admin UI;
  - login throttling and constant-time credential checks;
  - per-client rate limit on questions (thread-safe; see Limitations for proxies);
  - JSON-only APIs;
  - body size limits (bodies without a length are refused);
  - escalations require an HMAC token that only the asker received.
- **Reliable indexing:**
  - documents are leased with `FOR UPDATE SKIP LOCKED`, and the lease token fences stalled runs;
  - transient failures retry with exponential back-off, and unreadable files fail at once with a readable reason;
  - the chunk swap is one transaction;
  - a model or chunker change re-queues everything;
  - uploads are idempotent by SHA-256.
- **Graceful failure:** a model outage, invalid model output or an exhausted daily token budget become refusals with a reason, not errors. Model calls retry with back-off and the budget reservation is released when a call fails. A database outage returns 503 and `/health` reports it.
- **Supply chain and secrets:**
  - gitleaks runs in pre-commit and in CI over the full history;
  - pip-audit checks the hash-locked dependencies;
  - base images are pinned by digest and GitHub Actions by commit SHA;
  - log processing redacts secrets.

The threat model is in [SECURITY.md](SECURITY.md).

## Quickstart

Requires Docker with Compose v2. The first build downloads the two ONNX models from Hugging Face (verified by hash), so it takes a few minutes.

```bash
git clone https://github.com/batuhanerdemirsoftware/rag-assistant.git
cd rag-assistant
cp .env.example .env        # change the passwords for anything beyond a local demo
docker compose up
```

`docker compose up` starts these services in order:
1. PostgreSQL with pgvector, which creates the three roles on first start.
2. The migrations.
3. A one-shot seed that uploads the demo documents through the same path as the admin UI. One of them, a superseded 2025 expense policy, is uploaded inactive.
4. The indexing worker.
5. The web app.

Open <http://localhost:8200/> for the chat. The admin pages are at <http://localhost:8200/admin>; sign in as `admin` with the `ADMIN_PASSWORD` from `.env` (`change-me-admin` in the example).

```bash
# Ask through the API:
curl -s localhost:8200/api/ask -H 'content-type: application/json' \
  -d '{"question": "What is the deadline for submitting expense receipts?"}'

# Upload a document through the admin API (idempotent by content):
curl -s -H 'Authorization: Bearer change-me-api' -F file=@my-policy.pdf localhost:8200/api/documents

docker compose run --rm web rag ask "Can I fly business class?"   # CLI, same pipeline
```

**Using Gemini instead of the mock:** set `LLM_PROVIDER=gemini` and `GEMINI_API_KEY` in `.env` (a free-tier key works). Only the question and the retrieved passages are sent; the key travels in a header, never in a URL or a log.

## Tests and eval

```bash
make test     # unit + integration tests against PostgreSQL + pgvector with the production roles
make eval     # the 49-question eval against the running stack; writes eval/report.md and .json
make lint     # ruff + mypy --strict
make audit    # pip-audit on the locked runtime dependencies
make secrets  # gitleaks over the full git history
```

- **Unit tests** cover:
  - text cleaning, sentence splitting and the light stemmer;
  - upload checks (magic bytes, zip bombs, encrypted and broken PDFs, path tricks);
  - PDF, DOCX and Markdown parsing (headings, pages, tables, running footers);
  - chunking;
  - every guard rule and strict output parsing;
  - prompt escaping;
  - the mock and fabricating models, retries with back-off, the Gemini client (HTTP mocked);
  - model pinning (missing, tampered and wrong-hash files);
  - the eval metrics and threshold sweep;
  - the real ONNX models.
- **Integration tests** run against PostgreSQL 16 + pgvector with the real roles:
  - the database refuses what each role must not do;
  - seeding and indexing of all three formats;
  - idempotent uploads;
  - re-indexing with an atomic swap;
  - activation, and inactive documents never being retrieved;
  - retries, back-off and giving up;
  - unreadable files;
  - lease recovery and fencing of a stalled run;
  - re-indexing after a model change;
  - the worker loop surviving errors;
  - every refusal path (low score, empty index, model outage, invalid output, model declined, fabrications, daily budget);
  - the web app (citations, escalation tokens, rate limit, body limits, CSRF, login throttle, XSS escaping, upload and document actions, admin API, database outage);
  - the CLI end to end with the real models.
- CI enforces ≥ 80 % branch coverage on `src/ragassist` (99 % at v0.1.0). It reruns the eval on a fresh database, fails if the summary differs from the committed report, and fails if any fabricated answer gets through.
- **The eval** ([`eval/report.md`](eval/report.md)), with the offline extractive mock model:

  | Metric | Dev (tuning, 25) | Test (held out, 24) |
  |---|---|---|
  | Retrieval hit@1 | 17/17 | 14/16 |
  | Retrieval hit@4 | 17/17 | 16/16 |
  | Answered with a correct citation | 16/17 | 13/16 |
  | Refused when it should | 7/8 | 7/8 |
  | … of which near misses (topic covered, fact not) | 2/3 | 2/3 |
  | Fabricated answers caught by the guard | 48/48 | 39/39 |

  - "Fabricated answers" are the extractive answers corrupted on purpose: a changed figure, an extra unsupported claim, or a citation of a source that was not shown. They test the guard, not a model.
  - The mock model cannot judge answerability, so the refusals above come from the confidence gate alone. The two misses are near misses where the topic scores high: "daily allowance for trips *without* an overnight stay" and "days of *unpaid* leave".
  - Run `LLM_PROVIDER=gemini make eval` to score a real model; that run has not been published here.

## Limitations / what I'd do in production

- **The guard is lexical.** Numbers and content words must appear in the cited sources, so invented figures and claims about topics the sources never mention are caught. A sentence that reuses the source's words with a wrong meaning ("*not* reimbursed") is not. Production would add an NLI or LLM-judge check per sentence and track its precision.
- **Near misses need a model that can say "not stated".** The confidence gate filters out-of-scope questions, but a question on a covered topic about a fact the documents don't state scores high (see the two misses above). A real LLM with the `answerable` flag helps; that is not measured here.
- **The eval set is small and written by me** (49 questions, one corpus). The held-out split keeps the threshold honest, but the numbers say little about other document collections. Production needs questions from real users and periodic re-calibration.
- **Single-turn chat.** Each question is answered on its own; follow-ups like "and for part-timers?" are not rewritten with the conversation context.
- **Scanned PDFs are refused** (no OCR), and the PDF heading detection relies on numbered headings ("3.1 Annual leave"); other layouts become one section per page.
- **The chat is open to anyone who can reach it.** Production would put it behind SSO, filter documents per user group (the access check belongs in the retrieval query), and set a retention period for the question log, which stores questions verbatim.
- **One admin account from the environment**, stateless cookie sessions and an in-memory rate limiter per process. Production needs SSO, per-user roles, server-side sessions and a shared limiter.
- **Limits key on the client address.** Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to the proxy's address so uvicorn uses the real client address; otherwise all users share one limit.
- **Leases are not renewed.** With several workers, a document that takes longer than `LEASE_SECONDS` to index is processed twice (the result stays correct thanks to fencing). A lease heartbeat would fix that.
- **Numbers are compared as written.** The guard treats "1,500" as 1500, so a European decimal comma ("1,5") would be misread; the corpus here is English.
- **HNSW with a filter:** inactive documents are filtered after the index scan (pgvector iterative scan is enabled). With many inactive documents, recall could drop; partitioning or a partial index per collection would fix that.
- **Data:** the company ("Larkspur Robotics (fictional)"), its policies and all documents are synthetic.

## License

[MIT](LICENSE)
