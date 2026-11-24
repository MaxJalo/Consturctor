from __future__ import annotations

from app.services.name_mail_resolver import (
    discover_name_mail_slug,
    guess_name_mail_slugs,
    latin_slug_from_login,
    resolve_name_mail_for_user,
)


def test_latin_slug_from_cyrillic_login() -> None:
    assert latin_slug_from_login("Жалыбин М.Д.") == ""
    assert latin_slug_from_login("m.zhalybin") == "m.zhalybin"
    assert latin_slug_from_login("M.ZHALYBIN@turbo-don.ru") == "m.zhalybin"


def test_guess_slugs_ilchenko() -> None:
    slugs = guess_name_mail_slugs("Ильченко Екатерина Александровна")
    assert "e.ilchenko" in slugs
    assert "ilchenko" in slugs


def test_discover_uses_probe(monkeypatch, tmp_path) -> None:
    from app.services import name_mail_resolver as resolver

    monkeypatch.setattr(resolver, "_cache_path", lambda: tmp_path / "slugs.json")
    resolver._DISCOVER_CACHE.pop(
        resolver._fio_cache_key("Ильченко Екатерина Александровна"),
        None,
    )
    calls: list[str] = []

    def probe(email: str, _password: str) -> bool:
        calls.append(email)
        return email == "e.ilchenko@turbo-don.ru"

    slug = discover_name_mail_slug(
        "Ильченко Екатерина Александровна",
        "secret",
        login_probe=probe,
    )
    assert slug == "e.ilchenko"
    assert calls


def test_resolve_returns_cached_slug_without_password(monkeypatch, tmp_path) -> None:
    from app.services import name_mail_resolver as resolver

    monkeypatch.setattr(resolver, "_cache_path", lambda: tmp_path / "slugs.json")
    key = resolver._fio_cache_key("Иванов Иван")
    resolver._DISCOVER_CACHE[key] = ("i.ivanov", resolver.time.monotonic())

    def boom(*_args, **_kwargs):
        raise AssertionError("cached slug must not probe TurboProject")

    monkeypatch.setattr(resolver, "discover_name_mail_slug", boom)
    slug = resolve_name_mail_for_user(
        fio="Иванов Иван",
        erp_name="Иванов Иван",
        password="",
    )
    assert slug == "i.ivanov"
    resolver._DISCOVER_CACHE.pop(key, None)


def test_resolve_prefers_v8users_latin_name() -> None:
    slug = resolve_name_mail_for_user(
        fio="Иванов Иван",
        erp_name="i.ivanov",
        password="x",
        login_probe=lambda _e, _p: True,
    )
    assert slug == "i.ivanov"
