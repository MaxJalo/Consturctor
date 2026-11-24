"""Local login passwords stored on public.users.password_hash.

Format: pbkdf2_sha256$<iterations>$<salt hex>$<digest hex>
1C password blobs stay in erp_pm and are not used here.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

_PREFIX = "pbkdf2_sha256"
_ITERATIONS = 200_000
_MAX_ITERATIONS = 2_000_000


def hash_password(password: str, *, iterations: int = _ITERATIONS) -> str:
    if not password:
        raise ValueError("empty password")
    if iterations < 1 or iterations > _MAX_ITERATIONS:
        raise ValueError("invalid iteration count")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt),
        iterations,
    ).hex()
    return f"{_PREFIX}${iterations}${salt}${digest}"


def is_managed_hash(stored: str | None) -> bool:
    return str(stored or "").startswith(f"{_PREFIX}$")


def _sha1_hex(text: str, encoding: str) -> str:
    return hashlib.sha1(text.encode(encoding)).hexdigest()


def verify_sha1_passwords(password_sha1: str | None, password_sha1_upper: str | None, password: str) -> bool:
    """1C export: SHA1(password) and SHA1(upper(password)), hex.

    The export does not say the byte encoding, so UTF-8 and UTF-16LE are both checked.
    """
    if not password:
        return False
    expected = {
        str(password_sha1 or "").strip().lower(),
        str(password_sha1_upper or "").strip().lower(),
    }
    expected.discard("")
    if not expected:
        return False
    digests: set[str] = set()
    for encoding in ("utf-8", "utf-16le"):
        digests.add(_sha1_hex(password, encoding))
        digests.add(_sha1_hex(password.upper(), encoding))
    return any(hmac.compare_digest(digest, item) for digest in digests for item in expected)


def verify_password(stored: str | None, password: str) -> bool:
    raw = str(stored or "").strip()
    parts = raw.split("$")
    if len(parts) != 4 or parts[0] != _PREFIX or not password:
        return False
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
    except ValueError:
        return False
    if iterations < 1 or iterations > _MAX_ITERATIONS or not salt or not parts[3]:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    ).hex()
    return hmac.compare_digest(digest, parts[3])
