"""Who is asking, and which documents they may read.

A `Principal` is a signed-in person and their groups. Retrieval passes the groups into
the SQL that finds chunks (`ragassist.retrieval`) and into the transaction setting the
row-level security policy reads, so a document outside the person's groups is never a
candidate: it cannot be ranked, shown to the model, cited or quoted.

Users and groups are managed by the schema owner (`rag users data/users.yaml`, run by
the migrate service). The web role can read them to sign people in; it cannot create a
user, change a password or add anyone to a group.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ragassist.db.tables import Document, Group, User, UserGroup

_N, _R, _P = 2**14, 8, 1  # scrypt cost: ~50 ms per check, 16 MiB of memory
# A hash to compare against when the user does not exist, so a wrong user name takes as
# long as a wrong password and the response time does not reveal which names exist.
_DUMMY = "scrypt$" + "00" * 16 + "$" + "00" * 64


@dataclass(frozen=True)
class Principal:
    """A signed-in person: what the answer pipeline needs to know about them."""

    username: str
    display_name: str
    groups: tuple[str, ...]
    is_admin: bool = False

    @property
    def group_setting(self) -> str:
        """The `rag.groups` transaction setting: group names joined by commas."""
        return ",".join(self.groups)


SYSTEM = Principal("system", "System", ())  # reads nothing; used where no person acts


def hash_password(password: str) -> str:
    """Scrypt with a random salt: `scrypt$<salt hex>$<hash hex>`."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of a password against `hash_password` output."""
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return hmac.compare_digest(digest.hex(), digest_hex)


def load_principal(session: Session, username: str) -> Principal | None:
    """Return the active user with this name and their groups, or None."""
    user = session.scalars(
        select(User).where(User.username == username, User.active.is_(True))
    ).first()
    if user is None:
        return None
    groups = session.scalars(
        select(UserGroup.group_name)
        .where(UserGroup.user_id == user.id)
        .order_by(UserGroup.group_name)
    ).all()
    return Principal(user.username, user.display_name, tuple(groups), user.is_admin)


def authenticate(session: Session, username: str, password: str) -> Principal | None:
    """Return the principal if name and password match an active user, else None."""
    stored = session.scalars(
        select(User.password_hash).where(User.username == username, User.active.is_(True))
    ).first()
    ok = verify_password(password, stored or _DUMMY)
    return load_principal(session, username) if stored is not None and ok else None


def group_labels(session: Session) -> dict[str, str]:
    """All groups, name -> label, in name order."""
    return dict(session.execute(select(Group.name, Group.label).order_by(Group.name)).all())


def readable_documents(session: Session, principal: Principal) -> int:
    """Count the indexed, active documents this person's groups may read."""
    return session.execute(
        select(func.count())
        .select_from(Document)
        .where(
            Document.active.is_(True),
            Document.status == "ready",
            Document.access_groups.overlap(list(principal.groups)),
        )
    ).scalar_one()


def sync_users(session: Session, path: Path, passwords: dict[str, str]) -> dict[str, int]:
    """Create or update the groups and users in a YAML file (run as the schema owner).

    `passwords` maps a password key in the file (`admin`, `demo`) to its value from the
    environment. A user whose password is empty is skipped: no account without one.
    Memberships are replaced by the file's, so removing a group there revokes it here.
    """
    spec: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    for group in spec["groups"]:
        session.execute(
            text(
                "INSERT INTO rag.groups (name, label) VALUES (:n, :l) "
                "ON CONFLICT (name) DO UPDATE SET label = excluded.label"
            ),
            {"n": group["name"], "l": group["label"]},
        )
    counts = {"users": 0, "skipped": 0}
    for entry in spec["users"]:
        password = passwords.get(str(entry.get("password", "demo")), "")
        if not password:
            counts["skipped"] += 1
            continue
        user_id = session.execute(
            text(
                "INSERT INTO rag.users (username, display_name, password_hash, is_admin) "
                "VALUES (:u, :d, :h, :a) ON CONFLICT (username) DO UPDATE SET "
                "display_name = excluded.display_name, password_hash = excluded.password_hash, "
                "is_admin = excluded.is_admin, active = true RETURNING id"
            ),
            {
                "u": entry["username"],
                "d": entry["display_name"],
                "h": hash_password(password),
                "a": bool(entry.get("admin", False)),
            },
        ).scalar_one()
        session.execute(text("DELETE FROM rag.user_groups WHERE user_id = :id"), {"id": user_id})
        for group in entry.get("groups", []):
            session.execute(
                text("INSERT INTO rag.user_groups (user_id, group_name) VALUES (:id, :g)"),
                {"id": user_id, "g": group},
            )
        counts["users"] += 1
    return counts
