.PHONY: up down test lint audit secrets eval poisoned media docs clean

up:            ## start PostgreSQL + pgvector, the indexing worker and the web app (chat + admin)
	docker compose up -d --build

down:
	docker compose down

test:          ## full test suite against a real PostgreSQL + pgvector (separate test database)
	docker compose --profile test run --rm --build tests

lint:          ## ruff + mypy --strict
	docker compose --profile test run --rm --no-deps tests sh -c "ruff format --check . && ruff check . && mypy"

eval:          ## answers, access and the guard (needs `make up`), then the injection eval; writes eval/*
	docker compose run --rm --no-deps --user "$(shell id -u)" -v "$(PWD)/eval:/app/eval" web rag eval
	docker compose run --rm --no-deps --user "$(shell id -u)" -v "$(PWD)/eval:/app/eval" web rag injection-eval

poisoned:      ## regenerate the poisoned-document test corpus in data/poisoned
	docker compose --profile test run --rm --no-deps --user "$(shell id -u)" -v "$(PWD)/data:/app/data" tests python scripts/make_poisoned_docs.py

audit:         ## known-vulnerability scan of the locked runtime dependencies
	docker compose --profile test run --rm --no-deps tests sh -c \
	  "uv export --no-dev --no-emit-project --format requirements-txt > /tmp/r.txt && pip-audit --strict --require-hashes --disable-pip -r /tmp/r.txt"

secrets:       ## gitleaks over the whole git history
	docker run --rm -v "$(PWD):/repo" zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f git /repo --redact --verbose

docs:          ## regenerate the synthetic PDF and DOCX in data/docs
	docker compose --profile test run --rm --no-deps --user "$(shell id -u)" -v "$(PWD)/data:/app/data" tests python scripts/make_sample_docs.py

media:         ## re-capture docs/portfolio screenshots and the demo GIF
	./scripts/capture_media.sh

clean:         ## remove containers AND volumes (deletes all documents and the question log)
	docker compose --profile test down -v
