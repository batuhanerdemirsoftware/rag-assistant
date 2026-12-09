"""Users, groups and document-level access; ingestion scan findings and quarantine.

* `users`, `groups`, `user_groups`: who may read what. Only the schema owner (the `rag
  users` command, run by the migrate service) can change them; the web role can read
  them to sign people in, never grant itself or anyone else a group.
* `documents.access_groups`: the groups that may retrieve a document. Empty means
  nobody: an upload without groups is invisible, not public. Documents from v0.1.0,
  when everything was open to every employee, get `all-staff`.
* Row-level security on `chunks` for the web role: a chunk is visible only when the
  transaction's groups (`rag.groups`, set by the retrieval code) overlap its document's
  groups. The retrieval query filters the same way; this is the second, independent
  check, so a future query that forgets the filter returns nothing instead of
  everything.
* `documents.findings` and the `quarantined` status: what the ingestion scan found, and
  documents held back until an admin reviews them.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

S = "rag"
TZ = sa.DateTime(timezone=True)
NOW = sa.text("now()")
OLD_STATUSES = "status IN ('pending', 'indexing', 'ready', 'failed')"
NEW_STATUSES = "status IN ('pending', 'indexing', 'ready', 'failed', 'quarantined')"

SQL_UP = f"""
    -- every group named on a document must exist (arrays cannot carry foreign keys)
    CREATE FUNCTION {S}.check_access_groups() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
      IF EXISTS (SELECT 1 FROM unnest(NEW.access_groups) g
                  WHERE g NOT IN (SELECT name FROM {S}.groups)) THEN
        RAISE EXCEPTION 'unknown group in access_groups: %', NEW.access_groups
          USING ERRCODE = 'foreign_key_violation';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER documents_access_groups
      BEFORE INSERT OR UPDATE OF access_groups ON {S}.documents
      FOR EACH ROW EXECUTE FUNCTION {S}.check_access_groups();

    -- the groups of the person a transaction acts for; unset means none (fail closed)
    CREATE FUNCTION {S}.session_groups() RETURNS varchar[]
    LANGUAGE sql STABLE AS $$
      SELECT coalesce(
        string_to_array(nullif(current_setting('rag.groups', true), ''), ',')::varchar[],
        '{{}}'::varchar[])
    $$;

    ALTER TABLE {S}.chunks ENABLE ROW LEVEL SECURITY;
    CREATE POLICY chunks_worker ON {S}.chunks TO rag_worker USING (true) WITH CHECK (true);
    CREATE POLICY chunks_web_read ON {S}.chunks FOR SELECT TO rag_web USING (
      EXISTS (SELECT 1 FROM {S}.documents d
               WHERE d.id = chunks.document_id
                 AND d.access_groups && {S}.session_groups()
                 AND d.status <> 'quarantined'));

    REVOKE ALL ON {S}.users, {S}.groups, {S}.user_groups FROM PUBLIC;
    GRANT SELECT ON {S}.users, {S}.groups, {S}.user_groups TO rag_web;
    GRANT EXECUTE ON FUNCTION {S}.session_groups() TO rag_web, rag_worker;

    GRANT SELECT (access_groups, findings, scan_override, reviewed_by, reviewed_at)
          ON {S}.documents TO rag_web;
    GRANT INSERT (access_groups) ON {S}.documents TO rag_web;
    GRANT UPDATE (access_groups, scan_override, reviewed_by, reviewed_at)
          ON {S}.documents TO rag_web;
    GRANT UPDATE (findings) ON {S}.documents TO rag_worker;
"""

SQL_DOWN = f"""
    DROP POLICY IF EXISTS chunks_web_read ON {S}.chunks;
    DROP POLICY IF EXISTS chunks_worker ON {S}.chunks;
    ALTER TABLE {S}.chunks DISABLE ROW LEVEL SECURITY;
    DROP TRIGGER IF EXISTS documents_access_groups ON {S}.documents;
    DROP FUNCTION IF EXISTS {S}.check_access_groups();
    DROP FUNCTION IF EXISTS {S}.session_groups();
"""


def upgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("name", sa.String(50), primary_key=True),
        sa.Column("label", sa.String(100), nullable=False),
        sa.CheckConstraint("name ~ '^[a-z][a-z0-9-]{1,49}$'", name="groups_name"),
        schema=S,
    )
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("username", sa.String(100), nullable=False, unique=True),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", TZ, nullable=False, server_default=NOW),
        schema=S,
    )
    op.create_table(
        "user_groups",
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey(f"{S}.users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "group_name", sa.String(50),
            sa.ForeignKey(f"{S}.groups.name", ondelete="CASCADE"), primary_key=True,
        ),
        schema=S,
    )  # fmt: skip
    op.execute(f"INSERT INTO {S}.groups (name, label) VALUES ('all-staff', 'All staff')")

    op.add_column(
        "documents",
        sa.Column("access_groups", ARRAY(sa.String(50)), nullable=False, server_default="{}"),
        schema=S,
    )
    op.execute(f"UPDATE {S}.documents SET access_groups = '{{all-staff}}'")
    op.add_column(
        "documents",
        sa.Column("findings", JSONB, nullable=False, server_default="[]"),
        schema=S,
    )
    op.add_column(
        "documents",
        sa.Column("scan_override", sa.Boolean, nullable=False, server_default=sa.false()),
        schema=S,
    )
    op.add_column("documents", sa.Column("reviewed_by", sa.String(100)), schema=S)
    op.add_column("documents", sa.Column("reviewed_at", TZ), schema=S)
    op.create_index(
        "documents_access_groups", "documents", ["access_groups"], schema=S,
        postgresql_using="gin",
    )  # fmt: skip
    op.drop_constraint("documents_status", "documents", schema=S)
    op.create_check_constraint("documents_status", "documents", NEW_STATUSES, schema=S)
    op.add_column("questions", sa.Column("asked_by", sa.String(100)), schema=S)
    op.execute(SQL_UP)


LOSSY = (
    f"SELECT count(*) FROM {S}.documents WHERE access_groups <> '{{all-staff}}' "
    "OR status = 'quarantined' OR findings <> '[]'::jsonb"
)


def downgrade() -> None:
    # 0001 has no access control and no scan: going back would make every restricted
    # document readable by everyone (and re-upgrading cannot know the old groups), and
    # a held document would be indexed unscanned. Refuse unless explicitly told to.
    lossy = op.get_bind().execute(sa.text(LOSSY)).scalar_one()
    if lossy and os.environ.get("RAG_ALLOW_LOSSY_DOWNGRADE") != "1":
        raise RuntimeError(
            f"{lossy} documents have restricted groups or scan findings that 0001 cannot "
            "keep; set RAG_ALLOW_LOSSY_DOWNGRADE=1 to drop them anyway"
        )
    op.execute(SQL_DOWN)
    op.drop_column("questions", "asked_by", schema=S)
    op.execute(f"UPDATE {S}.documents SET status = 'failed' WHERE status = 'quarantined'")
    op.drop_constraint("documents_status", "documents", schema=S)
    op.create_check_constraint("documents_status", "documents", OLD_STATUSES, schema=S)
    op.drop_index("documents_access_groups", "documents", schema=S)
    for column in ("reviewed_at", "reviewed_by", "scan_override", "findings", "access_groups"):
        op.drop_column("documents", column, schema=S)
    for table in ("user_groups", "users", "groups"):
        op.drop_table(table, schema=S)
