# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project uses [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-08

### Added
- Ingestion of PDF, DOCX and Markdown: upload checks (magic bytes, ZIP limits, page and
  text limits), section-aware parsing with headings and pages, running-footer removal,
  sentence-aligned chunking with overlap.
- Local models on ONNX Runtime: bge-small-en-v1.5 embeddings and the
  ms-marco-MiniLM-L6-v2 cross-encoder, pinned by revision and verified by SHA-256.
- PostgreSQL 16 + pgvector storage with HNSW and full-text indexes; hybrid retrieval with
  reciprocal-rank fusion and reranking; inactive documents excluded in the query.
- Answer pipeline: confidence gate, numbered and escaped sources, strict JSON output, and
  an answer guard (citations, numbers, content-word support); refusals with a reason and
  an escalation offer.
- Providers: an offline extractive mock (default), a fabricating mock for the eval, and
  Gemini (free tier) over REST with retries and a daily token budget.
- Indexing worker: leases with fencing tokens, exponential back-off, atomic chunk swap,
  automatic re-indexing when the model or chunker changes.
- Web app: chat with clickable citations and escalation, admin UI (documents, question
  log, escalations, eval), admin API with a bearer token, `/health`.
- Three database roles with column-level grants and statement timeouts; the worker on a
  network without internet access.
- onnxruntime usage telemetry disabled (found with a packet capture; see SECURITY.md).
- Eval: 49 questions with expected sources, dev/test split, threshold sweep, fabrication
  stress test; JSON and Markdown reports.
- Docker Compose stack, Makefile, CI (ruff, mypy --strict, pytest with PostgreSQL +
  pgvector and the real models, eval reproduction, gitleaks, pip-audit, compose smoke test).
