from app.clients import erp_sql


def test_driver17_omits_encrypt_no(monkeypatch) -> None:
    monkeypatch.setattr(erp_sql.settings, "erp_sql_driver", "ODBC Driver 17 for SQL Server")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_server", "ii1")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_database", "erp_pm")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_encrypt", "no")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_timeout", 45)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_trusted_connection", True)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_user", "")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_password", "")

    dsn = erp_sql._build_connection_string()

    assert "Encrypt=" not in dsn
    assert "Connection Timeout=45" in dsn
    assert "Trusted_Connection=yes" in dsn
    assert "PWD=" not in dsn


def test_driver18_keeps_encrypt(monkeypatch) -> None:
    monkeypatch.setattr(erp_sql, "_resolve_odbc_driver", lambda: "ODBC Driver 18 for SQL Server")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_driver", "ODBC Driver 18 for SQL Server")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_server", "ii1")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_database", "erp_pm")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_encrypt", "no")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_timeout", 45)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_trusted_connection", True)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_user", "")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_password", "")

    dsn = erp_sql._build_connection_string()

    assert "Encrypt=no" in dsn
    assert "TrustServerCertificate=yes" in dsn
    assert "Connection Timeout=45" in dsn


def _pin_driver(monkeypatch, driver: str) -> None:
    monkeypatch.setattr(erp_sql, "_resolve_odbc_driver", lambda: driver)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_server", "ii1")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_database", "erp_pm")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_encrypt", "no")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_timeout", 45)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_trusted_connection", True)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_user", "")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_password", "")


def test_hostname_skips_named_pipes(monkeypatch) -> None:
    _pin_driver(monkeypatch, "ODBC Driver 18 for SQL Server")

    dsn = erp_sql._build_connection_string()

    assert "SERVER=tcp:ii1,1433" in dsn
    assert "MultiSubnetFailover" not in dsn


def test_local_and_ip_do_not_race_addresses(monkeypatch) -> None:
    _pin_driver(monkeypatch, "ODBC Driver 17 for SQL Server")

    local = erp_sql._build_connection_string(server="(local)")
    ip = erp_sql._build_connection_string(server="192.168.1.157", timeout=5)

    assert "SERVER=(local)" in local
    assert "tcp:" not in local
    assert "SERVER=tcp:192.168.1.157,1433" in ip
    assert "Connection Timeout=5" in ip


def test_legacy_driver_also_uses_tcp(monkeypatch) -> None:
    _pin_driver(monkeypatch, "SQL Server")

    dsn = erp_sql._build_connection_string(server="ii1")

    assert "SERVER=tcp:ii1,1433" in dsn
    assert "MultiSubnetFailover" not in dsn


def test_windows_auth_does_not_try_the_raw_ip(monkeypatch) -> None:
    monkeypatch.setattr(erp_sql.settings, "erp_sql_server", "ii1")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_trusted_connection", True)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_user", "")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_password", "")
    monkeypatch.setattr(erp_sql, "_this_host_is", lambda _server: False)
    monkeypatch.setattr(erp_sql, "_preferred_sql_server", None)

    assert erp_sql._sql_server_candidates() == ["ii1"]


def test_sql_auth_keeps_a_short_ip_fallback(monkeypatch) -> None:
    monkeypatch.setattr(erp_sql.settings, "erp_sql_server", "ii1")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_trusted_connection", False)
    monkeypatch.setattr(erp_sql.settings, "erp_sql_user", "reader")
    monkeypatch.setattr(erp_sql.settings, "erp_sql_password", "secret")
    monkeypatch.setattr(erp_sql, "_this_host_is", lambda _server: False)
    monkeypatch.setattr(erp_sql, "_preferred_sql_server", None)

    assert erp_sql._sql_server_candidates() == ["ii1", "192.168.1.157"]
    assert erp_sql._connect_budget("192.168.1.157", 45) == 5
    assert erp_sql._connect_budget("ii1", 45) == 45
