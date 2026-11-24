import hashlib

from app.services.local_passwords import verify_sha1_passwords


def test_sha1_pair_accepts_utf8_password() -> None:
    password = "Secret"
    digest = hashlib.sha1(password.encode("utf-8")).hexdigest()
    upper = hashlib.sha1(password.upper().encode("utf-8")).hexdigest()
    assert verify_sha1_passwords(digest, upper, password)
    assert verify_sha1_passwords(digest, upper, password.upper())
    assert not verify_sha1_passwords(digest, upper, "other")
