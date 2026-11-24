"""Load 1C user rows (FIO, login, SHA1, SHA1 of uppercased password) into public.users.

Existing rows keep their id when FIO matches. New people get a stable local id.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
STATUS = BACKEND_ROOT / "tmp_load_status.txt"
STATUS.write_text("started\n", encoding="utf-8")

import psycopg


def _database_dsn() -> str:
    return "postgresql://constructor:constructor@127.0.0.1:5435/constructor"


def _local_id(fio: str, login: str) -> str:
    material = f"{fio.casefold()}\n{login.casefold()}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:32].upper()


def _parse(path: Path) -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("FIO"):
            continue
        parts = raw.rstrip("\r\n").split("\t")
        if len(parts) < 4:
            raise SystemExit(f"{path}:{line_no}: expected 4 columns, got {len(parts)}")
        fio, login, digest, digest_upper = (part.strip() for part in parts[:4])
        if not fio or not login:
            raise SystemExit(f"{path}:{line_no}: empty FIO or login")
        if len(digest) != 40 or len(digest_upper) != 40:
            raise SystemExit(f"{path}:{line_no}: hash must be 40 hex characters")
        rows.append((fio, login, digest.lower(), digest_upper.lower()))
    return rows


def main() -> None:
    if len(sys.argv) > 1:
        sources = [Path(arg) for arg in sys.argv[1:]]
    else:
        sources = sorted(BACKEND_ROOT.glob("tmp_onec_users_*.tsv"))
    if not sources:
        raise SystemExit("no tmp_onec_users_*.tsv files")
    rows: list[tuple[str, str, str, str]] = []
    for source in sources:
        rows.extend(_parse(source))
    inserted = 0
    updated = 0
    with psycopg.connect(_database_dsn(), connect_timeout=8) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR(512) NULL;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS onec_login VARCHAR(512) NOT NULL DEFAULT '';
                ALTER TABLE users ADD COLUMN IF NOT EXISTS password_sha1 VARCHAR(40) NULL;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS password_sha1_upper VARCHAR(40) NULL;
                """
            )
            for fio, login, digest, digest_upper in rows:
                cur.execute(
                    """
                    SELECT id FROM users
                    WHERE fio = %s
                    ORDER BY updated_at DESC NULLS LAST
                    LIMIT 1
                    """,
                    (fio,),
                )
                found = cur.fetchone()
                if found is None and login.casefold() != fio.casefold():
                    cur.execute(
                        """
                        SELECT id FROM users
                        WHERE onec_login = %s
                        ORDER BY updated_at DESC NULLS LAST
                        LIMIT 1
                        """,
                        (login,),
                    )
                    found = cur.fetchone()
                if found is not None:
                    cur.execute(
                        """
                        UPDATE users
                        SET onec_login = %s,
                            password_sha1 = %s,
                            password_sha1_upper = %s,
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (login, digest, digest_upper, found[0]),
                    )
                    updated += 1
                    continue
                user_id = _local_id(fio, login)
                cur.execute("SELECT fio FROM users WHERE id = %s", (user_id,))
                occupied = cur.fetchone()
                if occupied is not None and occupied[0] != fio:
                    user_id = hashlib.sha256(f"{user_id}\n{login}".encode("utf-8")).hexdigest()[:32].upper()
                cur.execute(
                    """
                    INSERT INTO users (
                        id, fio, department, position, activity_status, is_support,
                        onec_login, password_sha1, password_sha1_upper
                    )
                    VALUES (%s, %s, '', '', 'online', FALSE, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        fio = EXCLUDED.fio,
                        onec_login = EXCLUDED.onec_login,
                        password_sha1 = EXCLUDED.password_sha1,
                        password_sha1_upper = EXCLUDED.password_sha1_upper,
                        updated_at = NOW()
                    """,
                    (user_id, fio, login, digest, digest_upper),
                )
                inserted += 1
        conn.commit()
    message = f"rows={len(rows)} updated={updated} inserted={inserted}\n"
    STATUS.write_text(message, encoding="utf-8")
    print(message, flush=True)


if __name__ == "__main__":
    main()
