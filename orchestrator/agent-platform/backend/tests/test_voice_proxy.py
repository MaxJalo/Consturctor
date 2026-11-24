from app.api.voice import gemini_proxy


def test_happ_socks_scheme_becomes_socks5h() -> None:
    proxies = {
        "socks": "socks://127.0.0.1:10808",
        "https": "socks4://127.0.0.1:10808",
        "http": "socks4://127.0.0.1:10808",
    }
    assert gemini_proxy(proxies) == "socks5h://127.0.0.1:10808"


def test_loopback_socks4_from_windows_registry_becomes_socks5h() -> None:
    assert gemini_proxy({"https": "socks4://127.0.0.1:10808"}) == "socks5h://127.0.0.1:10808"


def test_remote_socks4_stays_socks4() -> None:
    assert gemini_proxy({"https": "socks4://proxy.example:1080"}) == "socks4://proxy.example:1080"


def test_socks_key_written_as_http_matches_websockets() -> None:
    assert gemini_proxy({"socks": "http://127.0.0.1:1080"}) == "socks5h://127.0.0.1:1080"


def test_plain_http_proxy_is_kept() -> None:
    assert gemini_proxy({"https": "http://127.0.0.1:8080"}) == "http://127.0.0.1:8080"


def test_bypass_skips_system_proxy() -> None:
    assert gemini_proxy({"socks": "socks://127.0.0.1:10808"}, bypass=True) is None
