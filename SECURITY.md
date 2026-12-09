# Security

This is a portfolio project that runs on synthetic data. The controls below are real and tested, but the defaults (demo accounts from a YAML file, placeholder secrets) are for a local demo; see "Known gaps". The full STRIDE threat model is in [THREAT-MODEL.md](THREAT-MODEL.md); this page summarises controls per asset.

## Reporting a vulnerability

Please open a GitHub security advisory on this repository rather than a public issue.

## Threat model

| Asset | Threat | Control (where) |
|---|---|---|
| Users' trust in answers | The model invents a figure, a condition or a source | The answer guard: strict JSON, a citation on every sentence, only sources that were shown, numbers and content words checked against the cited text (`guard.py`); refusal otherwise. Measured with deliberately fabricated answers in the eval. |
| Users' trust in answers | Off-topic or unanswerable questions get a confident answer | Confidence gate on the cross-encoder score, checked before the model is called (`answer.py`); threshold chosen by a rule on a tuning split (`evaluation.py`). |
| Restricted documents | A person retrieves or is cited a document outside their groups | Group overlap in every retrieval query and row-level security on `rag.chunks` (`retrieval.py`, migration 0002); groups re-read from the database per request; the web role cannot write users or memberships. Tested per person and question (`test_access.py`) and in the eval (0 restricted chunks retrieved). |
| The model's instructions | A document or question contains instructions ("ignore the rules…") or tries to close the prompt fence | Ingestion scan and quarantine (`ingest/scan.py`, `indexer.py`); sources and question HTML-escaped inside `<source>` / `<question>` tags; hidden text removed at ingestion (`text.clean`); answer guard incl. the link rule. Measured in `eval/injection.md`. |
| Server availability | Crafted uploads (zip bombs, huge or encrypted PDFs, non-UTF-8 text) | Type by magic bytes, ZIP entry / size / ratio limits, page and text limits, size limit enforced before the body is read (`ingest/validate.py`, `web/security.py`). |
| Server availability | Question flooding, runaway model spend | Per-client rate limit on `/api/ask`; daily token budget reserved atomically before each call; statement timeouts per role. |
| Index integrity | A compromised web process poisons the index | `rag_web` cannot write chunks; only the worker can, and only from stored uploads (`migrations/versions/0001_initial.py`, tested in `test_db_security.py`). |
| Uploaded files | The web process leaks stored originals | `rag_web` has no SELECT on `documents.content`. |
| Document text | Text leaves the machine during embedding | Models run locally (ONNX Runtime); onnxruntime telemetry is disabled (below); the worker has no internet route. With Gemini enabled, the question and retrieved passages (not whole documents) are sent to Google. |
| Model files | A tampered or swapped model | Fixed Hugging Face revisions, SHA-256 verified at download and on every load (`model_files.py`). |
| Accounts and admin functions | CSRF, session theft, password guessing, privilege escalation | scrypt password hashes; CSRF token on every form and on the chat API; `SameSite=Strict` signed cookie; login throttling per client address; unknown names cost the same as wrong passwords; admin rights re-read per request; bearer token for the admin API. |
| Chat page | XSS through document text or questions | The chat inserts all server text with `textContent`; templates autoescape; CSP `script-src 'self'; style-src 'self'` (no inline code). Tested with hostile input. |
| Escalations | Someone files escalations for other people's questions | Each answer carries an HMAC token bound to its question id and the asker's user name. One escalation per question. |
| Secrets | Keys in git or logs | `.env` is git-ignored; gitleaks in pre-commit and CI (full history); secret values are `SecretStr`; log processing redacts keys, tokens and URL credentials; SQL parameters are hidden from error logs. |

## onnxruntime telemetry (found and fixed during development)

When the stack was first started, onnxruntime 1.32 logged `Failed to persist telemetry device ID`. The library binary contains a "1DS" telemetry client with a Microsoft collector URL and an `ORT_DISABLE_TELEMETRY` switch. To find out what it actually does, a container loading the embedding model was captured with tcpdump (a sidecar sharing its network namespace):

- **Default settings:** a DNS lookup, then a TLS connection to an external host on port 443 right after the model session was created.
- **`ORT_DISABLE_TELEMETRY=1`:** no outbound packets at all (only IPv6 link-local noise).

The opt-out is now set in three places: `ragassist/__init__.py` sets the variable before any module can import onnxruntime, `models.py` also calls `onnxruntime.disable_telemetry_events()`, and the Dockerfile and CI set the variable. The capture was repeated with the container's variable forced to `0`, so that only the code path was tested; it showed no outbound traffic. A unit test checks that importing the package sets the opt-out. As a further layer, the indexing worker (which reads every document) runs on an internal Docker network with no route out, and CI checks that.

To repeat the capture: start any container that loads a model, then run `docker run --rm --net container:<name> nicolaka/netshoot tcpdump -nn -i any 'not arp and not icmp6'`.

## Known gaps (accepted for a demo, required for production)

- **The guard is lexical, not semantic.** It catches invented numbers, claims about topics absent from the cited text and bogus citations. A sentence that reuses the source's words with a changed meaning (negation, swapped conditions) can pass. Production would add an entailment (NLI) or LLM-judge check per sentence.
- **The ingestion scan matches known patterns.** Planted instructions in the usual shapes are quarantined, but a paraphrased instruction or a plain false statement passes and will be quoted faithfully, with a citation (2 of 16 eval attacks). Production needs an approval step for new documents and owners per document.
- **Local accounts.** People and groups come from `data/users.yaml`, synced by the schema owner. Production would take them from the identity provider (OIDC claims or SCIM).
- **Admins read everything.** The question log, escalation queue and review panel show content from every document, whatever the admin's own groups. The release of a quarantined document is enforced by the app, not by a database privilege.
- **`/health` is unauthenticated** and reports the number of active documents, restricted ones included (a count only).
- **Questions are stored verbatim with the asker's user name** in `rag.questions` for the admin log; employees may type personal data. Production needs a retention period, access control on the log and a privacy notice.
- **Stateless sessions** (logout clears the browser's cookie; a copied cookie stays valid until it expires unless the account is deactivated) and in-memory rate limiting per process. Production needs server-side sessions and a shared limiter.
- **Rate limits and the login throttle key on the client address.** Behind a reverse proxy every request comes from the proxy, so all users would share one limit. uvicorn trusts `X-Forwarded-For` only from the addresses in `FORWARDED_ALLOW_IPS`; set it to the proxy's address in such a setup.
- **Parsers run in the worker process.** The checks bound size and structure, but a parser bug triggered by a crafted file would run with the worker's privileges (no internet, limited database role, read-only file system, no capabilities). A stricter setup would parse in a separate sandbox per file with a CPU time limit.
- **The capture tooling is not hash-locked.** The Playwright image is pinned by digest and the pip package by exact version, but the capture container (used only to make screenshots) is outside pip-audit.
- **No TLS between containers and no secret manager.** Production would use `sslmode=verify-full` and Docker/Kubernetes secrets or Vault.
