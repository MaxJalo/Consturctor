from app.config import settings
from app.services.edo_url import edo_navigation_url, https_edo, session_web_url, task_web_url

_TASK = "1d3729cc-b5b3-11f1-9889-6cb31113810c"
_REF = "98896cb31113810c11f1b5b31d3729cc"


def test_https_edo_rejects_plain_http(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "http://ok6:8443/home")
    assert https_edo() == ""
    assert edo_navigation_url("Документ.Письмо", _TASK) == ""


def test_navigation_uses_https_edo(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "https://ok6:8443/home/")
    url = edo_navigation_url("Задача.ЗадачаИсполнителя", _TASK)
    assert url.startswith("https://ok6:8443/home/#e1cib/data/")
    assert url.endswith(f"?ref={_REF}")


def test_session_web_url_rejects_local_http_by_default(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "")
    monkeypatch.setattr(settings, "sed_allow_local_http", False)
    monkeypatch.setattr(settings, "sed_web_url", "http://127.0.0.1:8000")
    assert session_web_url() == ""


def test_session_web_url_allows_local_http_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "")
    monkeypatch.setattr(settings, "sed_allow_local_http", True)
    monkeypatch.setattr(settings, "sed_web_url", "http://127.0.0.1:8000/")
    assert session_web_url() == "http://127.0.0.1:8000"
    monkeypatch.setattr(settings, "sed_web_url", "http://192.168.1.157:8000")
    assert session_web_url() == ""


def test_session_web_url_prefers_https(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "https://ok6:8443/home/")
    monkeypatch.setattr(settings, "sed_allow_local_http", True)
    monkeypatch.setattr(settings, "sed_web_url", "http://127.0.0.1:8000")
    assert session_web_url() == "https://ok6:8443/home"


def test_task_link_stays_on_http_without_edo(monkeypatch) -> None:
    monkeypatch.setattr(settings, "https_edo", "")
    url = task_web_url(_TASK, "192.168.2.229", 81, "/doc")
    assert url.startswith("http://192.168.2.229:81/doc/#e1cib/data/")
    assert url.endswith(f"?ref={_REF}")
