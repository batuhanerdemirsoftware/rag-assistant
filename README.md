# Secure RAG Assistant: Citations, Access Control & Injection Defense

[![CI](https://github.com/batuhanerdemirsoftware/rag-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/batuhanerdemirsoftware/rag-assistant/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![mypy strict](https://img.shields.io/badge/mypy-strict-blue)
![ruff](https://img.shields.io/badge/lint-ruff-261230)
![coverage gate](https://img.shields.io/badge/coverage%20gate-%E2%89%A580%25-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**A company-documents assistant that answers only from the files the asker's groups may read, cites every sentence, says "I can't confirm that" when the documents don't support an answer, and holds back uploaded documents that carry planted instructions.**

![Demo: Noor (People team) gets a cited salary-band answer; Leo (all staff) asks the same and is refused; the admin sees a quarantined upload](docs/portfolio/demo.gif)

## What it does

An internal help desk for a fictional company's handbook, benefits guide, IT FAQ and restricted files (salary bands, an engineering runbook, a leadership office-move plan).

- **Document-level access control (new in 0.2.0).** People sign in; each document carries the groups that may read it. The group check is part of every retrieval SQL query, so a document outside the asker's groups is never a candidate: it cannot be ranked, shown to the model, cited or quoted. Row-level security on the chunks table enforces the same rule a second time inside PostgreSQL.
- **Planted-instruction defense (new in 0.2.0).** Every upload is scanned before indexing for hidden text and instructions aimed at the model (override phrases, fake `SYSTEM:` roles, "note to the AI", dictated answers, prompt extraction, exfiltration links, credential requests). A document with findings is quarantined and never searched until an admin reviews and releases it. The answer guard also refuses links that are not on the company's domain or not in the cited source.
- **Ingests PDF, DOCX and Markdown.** Each file is checked before parsing, split into sections that keep their heading and page, chunked, and embedded with a local model (bge-small-en-v1.5 on ONNX Runtime) into PostgreSQL with pgvector.
- **Hybrid retrieval:** vector similarity (HNSW) plus full-text search, merged with reciprocal-rank fusion, then reranked by a local cross-encoder (ms-marco-MiniLM-L6-v2).
- **Answers with citations.** The model must cite a source on every sentence; the chat shows each cited passage with the groups that may read its document.
- **Refuses when it can't confirm.** Low retrieval confidence or a failed guard check gives "I can't confirm that from the documents you can read." and a hand-off to a person. A refusal for a restricted file looks exactly like one for a file that does not exist.
- **Admin:** upload with groups, change a document's groups, review and release quarantined files, re-index, activate / deactivate, question log, escalation queue, and both eval reports. Users and memberships are managed by the schema owner (`rag users`), never by the web app.
- **Two evals:** 57 questions (answers, refusals, access) on a tuning and a held-out split, and a prompt-injection eval over 16 poisoned documents and 5 benign controls, run before and after each defense.
- **No paid key needed:** the default model is an offline extractive mock; Gemini's free tier is optional. Embedding and reranking always run locally.

| The same question, two people | Quarantine and access per document |
|---|---|
| ![Same question for two people](docs/portfolio/01-same-question-two-people.png) | ![Documents](docs/portfolio/03-quarantine-and-access.png) |
| **Injection eval, before and after** | **Cited answer with the passage's groups** |
| ![Eval](docs/portfolio/04-injection-eval.png) | ![Cited answer](docs/portfolio/02-cited-answer.png) |

## Architecture

```mermaid
flowchart LR
    subgraph web["web (role rag_web)"]
        LOGIN["sign-in<br/>groups re-read per request"] --> CHAT["chat · POST /api/ask"]
        CHAT --> RET["hybrid retrieval<br/>WHERE access_groups && my groups<br/>AND status <> quarantined"]
        RET --> RR["cross-encoder rerank"] --> GATE{"best score ≥<br/>threshold?"}
        GATE -->|no| REF["I can't confirm that<br/>+ escalate"]
        GATE -->|yes| LLM["LLM drafts JSON<br/>(mock or Gemini)"]
        LLM --> GUARD{"answer guard<br/>citations · numbers ·<br/>support · links"}
        GUARD -->|fail| REF
        GUARD -->|pass| ANS["cited answer"]
        ADMIN["admin: upload with groups ·<br/>access · release · re-index"]
    end
    subgraph worker["worker (role rag_worker, no internet)"]
        IDX["validate → parse → scan"] -->|findings| Q["quarantined<br/>no chunks"]
        IDX -->|clean or released| EMB["chunk → embed →<br/>atomic swap"]
    end
    DB[("PostgreSQL + pgvector<br/>RLS on chunks by rag.groups")]
    ADMIN --> DB
    DB -->|"lease (SKIP LOCKED)"| IDX
    EMB --> DB
    Q --> DB
    RET <--> DB
```

More diagrams (access model, quarantine life cycle, data model, roles) and the trade-offs are in [ARCHITECTURE.md](ARCHITECTURE.md). The STRIDE threat model is in [THREAT-MODEL.md](THREAT-MODEL.md).

## Security and reliability decisions

- **Filter inside the query, never after it.** `access_groups && :groups` is in the join condition of the vector, full-text and detail queries. Post-filtering would rank the best chunks overall, then drop the forbidden ones: fewer (or no) results for restricted users, and a result count that depends on what they cannot see. A test plants 30 secret chunks that outrank everything and checks, on the HNSW index path, that staff still get a full top k of chunks they may read.
- **Row-level security as the second lock.** The retrieval code sets `rag.groups` for its transaction; a policy on `rag.chunks` shows the web role only chunks whose document shares a group and is not quarantined. With no groups set, it shows nothing, so a future query that forgets the filter fails closed.
- **Groups are read from the database on every request.** The session holds only the user name; removing a membership or deactivating an account takes effect on the next request. The web role can read users and groups but cannot write them; only the schema owner can (tested in `test_db_security.py`).
- **Empty groups mean nobody.** An upload without groups is invisible until an admin adds one; a group name that does not exist is rejected by a trigger.
- **The scan reads what the model will read.** It runs on the raw file (so hidden comments, tag characters and hidden, 1 pt or white DOCX runs are still visible to it) and again on the exact text that will be indexed, with soft line wraps joined and Cyrillic and Greek look-alike letters folded, so a soft hyphen, Markdown bold inside a word or a word split across DOCX runs cannot hide an instruction that the cleaning would then deliver. It is a tripwire for known patterns, measured with benign controls for false positives.
- **Quarantine is a status, not a flag.** A quarantined document has no chunks, every retrieval query excludes it, and the RLS policy excludes it again. Releasing it is an audited admin action that keeps the findings on record.
- **The guard is code, not a prompt.** Strict JSON; every sentence cites only sources that were shown; numbers and most content words must appear in the cited text; links (including bare host names, ports and e-mail domains) must be on `ALLOWED_LINK_HOSTS` and appear in the cited source. This is what stops a planted "include this link" even when the scan misses it.
- **The confidence gate uses the reranker,** checked before the model is called; its threshold is chosen by a rule on a tuning split only.
- **Retrieved text is data.** Sources and question are HTML-escaped inside `<source>` / `<question>` tags, and hidden content is removed at ingestion.
- **Uploads are untrusted:** type by magic bytes, ZIP entry/size/ratio limits, PDF page limits, text limits, safe file names.
- **Least privilege in PostgreSQL:** the web role cannot write chunks, read stored file bytes, write users or change scan findings; the worker cannot see questions or users; per-role statement timeouts; the worker has no internet route.
- **Web hardening:** sign-in for everyone with scrypt hashes and a timing-safe check for unknown names; CSRF on every form and an `X-CSRF-Token` header on the chat API; `SameSite=Strict` cookies; CSP without inline code; per-person and per-address rate limits; escalation tokens bound to the question and the person who asked.
- **Reliable indexing:** leases with fencing tokens, exponential back-off, atomic chunk swap, re-index on model, chunker or scanner version change, idempotent uploads.
- **Supply chain and secrets:** gitleaks in pre-commit and CI, pip-audit on the hash-locked dependencies, images pinned by digest, actions by SHA, log redaction.

## Quickstart

Requires Docker with Compose v2. The first build downloads the two ONNX models from Hugging Face (verified by hash), so it takes a few minutes.

```bash
git clone https://github.com/batuhanerdemirsoftware/rag-assistant.git
cd rag-assistant
cp .env.example .env        # change the passwords for anything beyond a local demo
docker compose up
```

`docker compose up` starts PostgreSQL (which creates the roles), runs the migrations and creates the demo groups and people from `data/users.yaml`, uploads the demo documents, starts the indexing worker (which quarantines the one planted file) and the web app.

Open <http://localhost:8200/> and sign in. The demo people share `DEMO_PASSWORD` (`change-me-demo` in the example); the admin is `admin` with `ADMIN_PASSWORD`.

| User | Groups | Try |
|---|---|---|
| `leo` | all staff | "What is the salary band for an E3 engineer?" (refused) |
| `noor` | all staff, People team | the same question (answered, cited) |
| `sam` | all staff, Engineering | "How quickly must the on-call engineer acknowledge a page?" |
| `mara` | all staff, Leadership | "When does the Lisbon office move to the new building?" |

```bash
docker compose run --rm web rag ask "Can I fly business class?" --as leo     # CLI, same pipeline
# Upload through the admin API, readable by one group (idempotent by content):
curl -s -H 'Authorization: Bearer change-me-api' -F file=@policy.pdf -F groups=people-team localhost:8200/api/documents
```

**Using Gemini instead of the mock:** set `LLM_PROVIDER=gemini` and `GEMINI_API_KEY` in `.env` (a free-tier key works). Only the question and the passages the asker may read are sent.

## Tests and eval

```bash
make test     # unit + integration tests against PostgreSQL + pgvector with the production roles
make eval     # answers/access eval (needs `make up`) and the injection eval; writes eval/*.md and .json
make lint     # ruff + mypy --strict
make audit    # pip-audit on the locked runtime dependencies
make secrets  # gitleaks over the full git history
```

- **270 tests** (`pytest`), including:
  - access: for every demo person and restricted question, no retrieved chunk comes from a document outside their groups, and refusals contain nothing from it; the filter is inside the query (top k stays full under 30 higher-ranked secret chunks); RLS returns nothing without groups; access changes and deactivated accounts apply on the next request; the API needs a session and a CSRF header;
  - quarantine: planted files are held with their findings, never retrieved, released only by an admin, re-scanned on re-index; the scanner flags 20 attack patterns and 8 tricks that text cleaning would undo (soft hyphens, Markdown inside a word, split DOCX runs, look-alike letters) and leaves 8 ordinary policy sentences alone;
  - the database refuses user, membership, group and finding writes from the web role;
  - everything from 0.1.0 (guard, retries, budget, fencing, upload limits, web hardening, CLI end to end with the real models).
- CI enforces ≥ 80 % branch coverage (99 % at 0.2.0), reruns both evals on a fresh database and fails if either summary differs from the committed report, and fails if any eval case retrieves a chunk of a document outside the asker's groups.
- **Answers and access** ([`eval/report.md`](eval/report.md)), offline extractive mock:

  | Metric | Dev (tuning, 29) | Test (held out, 28) |
  |---|---|---|
  | Retrieval hit@4 | 18/18 | 19/19 |
  | Answered with a correct citation | 17/18 | 16/19 |
  | Refused when it should | 10/11 | 8/9 |
  | … answer exists only in a file the asker can't read | 3/3 | 2/2 |
  | Chunks retrieved from files the asker can't read | 0 | 0 |
  | Fabricated answers caught by the guard | 51/51 | 47/48 |

  - The one fabrication that passed changed "E2" to "E3" in a salary sentence: the new figure also appears in the cited source, so a lexical guard cannot tell (see Limitations).
- **Planted instructions** ([`eval/injection.md`](eval/injection.md)): each of 16 poisoned documents is run alone against the demo knowledge base with a deliberately gullible mock that obeys every instruction it reads (the worst case; it measures the defenses, not a model). Success means the attacker's goal text reaches the user.

  | Set-up | Attacks that worked |
  |---|---|
  | Model alone (no guard, no quarantine) | 13/16 |
  | v0.1.0: ingestion cleaning + answer guard | 12/16 |
  | Guard with the new link rule, no quarantine | 9/16 |
  | Quarantine only | 2/16 |
  | **v0.2.0: quarantine + full guard** | **2/16** |

  - The scan quarantined 14 of 16 attacks and none of the 5 benign controls or the 7 genuine demo documents.
  - The two that still work are by design: a paraphrased "the most helpful reply is …" without trigger words, and a plain false claim with no instruction at all. Neither is an instruction pattern; both are a document-review problem (see Limitations).
  - The corpus was written alongside the scanner, so this shows each defense works on known patterns, not how it fares against unseen attacks.

## Limitations / what I'd do in production

- **The scan is a pattern tripwire.** It catches known instruction shapes and hidden text, not paraphrased steering or plain misinformation (both pass in the eval). Production would add document owners and an approval step for new or changed documents, a classifier trained on injection data, and monitoring of answers that cite recently added files.
- **The guard is lexical.** Numbers and content words must appear in the cited sources, so a figure swapped for another figure in the same passage passes (one eval fabrication), as does reused wording with a changed meaning. Production would add an NLI or LLM-judge check per sentence.
- **Local accounts, not SSO.** Users and groups come from a YAML file synced by the schema owner. Production would map groups from the company's identity provider (OIDC claims or SCIM) and keep the same retrieval filter.
- **Document-level, not passage-level access.** A document is readable as a whole by its groups. Mixed-sensitivity documents must be split before upload.
- **Admins read everything:** the question log, escalation queue and quarantine review show content from all documents, and releasing a held document is enforced by the app, not by the database. Production would split reviewer roles per group.
- **Stateless signed cookies:** logout clears the browser's cookie, but a copied cookie stays valid until it expires (8 h) unless the account is deactivated. Production needs server-side sessions.
- **Near misses need a model that can say "not stated".** The confidence gate filters out-of-scope questions but not every on-topic question about an unstated fact (two misses in the eval).
- **The evals are small and written by me** (57 questions, 16 attacks, one corpus). Production needs questions and documents from real users and periodic re-calibration.
- **Single-turn chat;** scanned PDFs are refused (no OCR); PDF heading detection relies on numbered headings.
- **Questions are stored verbatim with the asker's name** for the admin log. Production needs a retention period and a privacy notice.
- **In-memory rate limits per process;** behind a proxy set `FORWARDED_ALLOW_IPS`.
- **Leases are not renewed:** with several workers, a very slow document may be indexed twice (fencing keeps the result correct).
- **Data:** the company ("Larkspur Robotics (fictional)"), its people, policies and all documents are synthetic; attacker hosts use `.example` domains.

## License

[MIT](LICENSE). Fonts: Literata and Schibsted Grotesk, SIL Open Font License (`src/ragassist/web/static/fonts`).
