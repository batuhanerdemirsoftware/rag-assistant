#!/bin/sh
# Creates least-privilege roles, the `rag` schema and the pgvector extension in each database.
# Runs automatically on first start of the postgres container (docker-entrypoint-initdb.d)
# and in CI against the service container. Table-level grants live in the migrations.
#
#   rag_owner   owns the schema and runs the Alembic migrations (DDL)
#   rag_worker  indexing worker: reads uploaded files, writes chunks and index status
#   rag_web     chat, admin UI and APIs: reads chunks, stores uploads and questions,
#               cannot write chunks or read the stored file bytes
set -eu

: "${RAG_OWNER_PASSWORD:?}" "${RAG_WORKER_PASSWORD:?}" "${RAG_WEB_PASSWORD:?}"

for db in "$POSTGRES_DB" ${RAG_EXTRA_DATABASES:-}; do
  if [ "$db" != "$POSTGRES_DB" ]; then
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tc \
      "SELECT 1 FROM pg_database WHERE datname = '$db'" | grep -q 1 \
      || psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE DATABASE \"$db\""
  fi
  psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$db" \
    -v owner_pw="$RAG_OWNER_PASSWORD" \
    -v worker_pw="$RAG_WORKER_PASSWORD" \
    -v web_pw="$RAG_WEB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE rag_owner LOGIN PASSWORD %L', :'owner_pw')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_owner') \gexec
SELECT format('CREATE ROLE rag_worker LOGIN PASSWORD %L', :'worker_pw')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_worker') \gexec
SELECT format('CREATE ROLE rag_web LOGIN PASSWORD %L', :'web_pw')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rag_web') \gexec

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO rag_owner, rag_worker, rag_web',
              current_database()) \gexec
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- pgvector needs a superuser to install; it lives in its own schema that the roles may use.
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
GRANT USAGE ON SCHEMA extensions TO rag_owner, rag_worker, rag_web;

CREATE SCHEMA IF NOT EXISTS rag AUTHORIZATION rag_owner;
GRANT USAGE ON SCHEMA rag TO rag_worker, rag_web;
ALTER ROLE rag_owner SET search_path = rag, extensions;
ALTER ROLE rag_worker SET search_path = rag, extensions;
ALTER ROLE rag_web SET search_path = rag, extensions;
ALTER ROLE rag_worker SET statement_timeout = '120s';
ALTER ROLE rag_web SET statement_timeout = '15s';
SQL
done
