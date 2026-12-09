# Threat model (STRIDE)

Scope: the v0.2.0 stack as shipped by `docker compose up` (web app, indexing worker, PostgreSQL), its users (employees signed in with a demo account, admins) and its two outside parties (people who author or upload documents, and the optional Gemini API). Data is synthetic; the model assumes it were not.

## Assets

- **Restricted document content** (salary bands, runbooks, plans): must reach only the groups on the document, and admins (who review uploads, the question log and escalations, and so can read every document; see Residual risks).
- **The integrity of answers:** employees act on them, so an answer must come from a readable source and say only what it says.
- **Accounts and memberships:** whoever controls group membership controls what can be read.
- **The question log** (questions verbatim, with the asker's name).
- **Secrets:** database passwords, session key, admin API token, optional Gemini key.

## Trust boundaries

1. Browser ↔ web app (untrusted input: questions, form fields, uploads, cookies).
2. Document authors ↔ the index (untrusted content: an uploaded file may be written to attack the model or the parser).
3. Web app ↔ LLM provider (the model's output is untrusted; with Gemini, data leaves the machine).
4. Web and worker processes ↔ PostgreSQL (each with its own least-privilege role).

```mermaid
flowchart LR
    B["Browser<br/>(employee or admin)"] -- "1" --> W["web<br/>rag_web"]
    A["Document author"] -- "2: upload" --> W
    W -- "3" --> M["LLM<br/>mock or Gemini"]
    W -- "4" --> DB[("PostgreSQL<br/>RLS on chunks")]
    K["worker<br/>rag_worker, no internet"] -- "4" --> DB
```

## Threats and controls

| STRIDE | Threat | Control | Evidence |
|---|---|---|---|
| **S**poofing | Someone uses the chat without an account, or as someone else | Sign-in for every page and the chat API; scrypt hashes; the same work for unknown user names (dummy hash); login throttle per address; `SameSite=Strict` signed session cookie holding only the user name | `test_web.py`: pages redirect, API returns 401, unknown user and wrong password look the same, throttle |
| Spoofing | A cross-site page asks questions with a signed-in user's cookie | `SameSite=Strict`, JSON-only API (a form cannot send it), `X-CSRF-Token` header that must match the session | `test_chat_api_needs_a_session_and_csrf_header` |
| Spoofing | Someone escalates another person's question | Escalation token = HMAC(question id, asker's user name); one escalation per question | `test_refusal_can_be_escalated_once` (another person's token is refused) |
| **T**ampering | A user or a compromised web process grants itself a group | The web role has SELECT only on users, groups and memberships; only the schema owner writes them | `test_db_security.py` (INSERT/UPDATE/DELETE refused) |
| Tampering | A compromised web process writes or alters chunks to poison answers | The web role cannot write chunks; only the worker can, from stored uploads | `test_db_security.py` |
| Tampering | A document carries instructions for the model (override phrases, fake roles, hidden text, exfiltration links) | Ingestion scan of the raw file and quarantine (no chunks, excluded by every query and by RLS) until an admin releases it; text cleaning removes comments, zero-width, bidi and tag characters; sources fenced and escaped; answer guard (citations, numbers, support, links on the allowed host and in the source) | `test_scan.py`, `test_quarantine.py`; `eval/injection.md`: 12/16 → 2/16 attacks working with a model that obeys everything |
| Tampering | Someone marks a quarantined document as reviewed without an admin | Release is an admin-only route (enforced in the app), audited in `admin_events` with the reviewer; findings stay on the document and the web role cannot edit them. The database does not stop a compromised web process from releasing a document itself (it can update the status and review columns) | `test_quarantine.py`, `test_db_security.py` |
| Tampering | A crafted file attacks the parser (zip bomb, huge PDF) | Type by magic bytes, ZIP and page limits before parsing; the worker has no internet, a read-only file system and no capabilities | `test_validate.py`, `test_loaders.py` |
| **R**epudiation | An admin changes access or releases a planted file and denies it | `admin_events` rows for upload, set_access, release, activate, deactivate, reindex (append-only for the web role) | `test_admin_upload_and_document_actions`, `test_release_indexes_it_and_keeps_the_findings` |
| Repudiation | Who asked what | `questions.asked_by` and structured logs with the user name | `test_answer.py` |
| **I**nformation disclosure | A person retrieves, is shown or is cited a document outside their groups | Group overlap inside each retrieval query (ranking only among readable chunks); RLS on `rag.chunks` by the transaction's groups, fail-closed when unset; groups re-read from the database on every request; empty groups = nobody | `test_access.py` (every demo person × restricted question; full top k under 30 higher-ranked secret chunks; RLS with and without groups; access changes apply at once); eval: 0 chunks retrieved outside the asker's groups over 57 cases |
| Information disclosure | A refusal reveals that a restricted document exists | Restricted documents are never candidates, so the refusal for them is the same as for a topic that is not covered; no score or title of other chunks is returned | `test_same_question_different_people` (nothing from the document in the reply) |
| Information disclosure | An answer becomes an exfiltration channel (a link or image carrying data to an outside host) | Link rule in the guard: links only to `ALLOWED_LINK_HOSTS` and only if the cited source contains them; the chat renders text only (no Markdown, no images) | `test_injection.py`; injection eval p04/p05 |
| Information disclosure | The model is talked into revealing its instructions | Support check: the system prompt's words are not in the sources, so such a sentence is refused | injection eval p07 |
| Information disclosure | Unauthenticated `/health` reveals how many documents are active (restricted ones included) | Accepted: a count, no titles or groups; the endpoint is meant for the orchestrator and can be kept off the public network | none |
| Information disclosure | Document text leaves the machine | Local embedding and reranking; onnxruntime telemetry disabled (verified with a packet capture); the worker has no internet route; with Gemini, only the question and passages the asker may read are sent | `SECURITY.md`; CI checks the worker has no route out |
| Information disclosure | Secrets in git or logs | `.env` git-ignored; gitleaks pre-commit and in CI over the full history; `SecretStr`; log redaction; SQL parameters hidden in errors | CI `security` job |
| **D**enial of service | Question flooding or runaway model spend | Per-person and per-address rate limits; daily token budget reserved atomically; per-role statement timeouts; body size limits | `test_ask_rate_limit`, `test_daily_budget`, `test_body_limits` |
| Denial of service | A false positive in the scan holds back a legitimate document | Findings shown with the excerpt; admin release; measured on benign controls (0/5 flagged) and the demo corpus (0/7) | `eval/injection.md` |
| **E**levation of privilege | A non-admin reaches admin pages or actions | `admin` dependency re-checks `is_admin` from the database on every request; 403 for signed-in non-admins | `test_pages_need_login_and_admin_pages_need_an_admin` |
| Elevation of privilege | A deactivated account keeps working with an old cookie | The person is re-loaded on every request; an inactive account gets a redirect or 401 | `test_deactivated_user_loses_access_at_once` |

## Residual risks

- Paraphrased steering and plain false claims in an uploaded document are not detected by the scan (2 of 16 in the eval). Mitigation in production: document owners and an approval step, and a review queue for recently added files.
- The guard is lexical: a figure swapped for another figure from the same passage, or a negation, can pass.
- Stateless cookies: a stolen cookie works until it expires (8 h) unless the account is deactivated.
- Users and groups come from a file, not the company's identity provider; joiners and leavers depend on someone editing it.
- The question log stores questions verbatim with the asker's name; it needs a retention period.
- Admins see all content whatever their own groups: the question log shows answers and citations, the escalation queue shows questions, and the review panel shows finding excerpts. Production would split the roles (a reviewer per group) or filter the log by the admin's groups.
- Release of a quarantined document is enforced by the web app, not by the database; a compromised web process could release one. Production would move release into a `SECURITY DEFINER` function owned by the schema owner and called with an admin identity.

See [SECURITY.md](SECURITY.md) for reporting, the telemetry finding and the known gaps.
