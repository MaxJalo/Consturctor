import os

from app.envfile import decode_env_bytes, load_env_file, read_env_text, write_env_text


def test_empty_bytes():
    assert decode_env_bytes(b"") == ""


def test_utf8_with_bom():
    assert decode_env_bytes("\ufeffERP_LOGIN=Иванов".encode("utf-8")) == "ERP_LOGIN=Иванов"


def test_utf8_without_bom():
    assert decode_env_bytes("ERP_LOGIN=Иванов".encode("utf-8")) == "ERP_LOGIN=Иванов"


def test_windows_1251_from_notepad():
    assert decode_env_bytes("ERP_LOGIN=Иванов".encode("cp1251")) == "ERP_LOGIN=Иванов"


def test_written_file_has_bom_and_reads_back(tmp_path):
    path = tmp_path / ".env"
    write_env_text(path, "ERP_LOGIN=Иванов Иван\n")
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert read_env_text(path) == "ERP_LOGIN=Иванов Иван\n"


def test_missing_file_is_not_loaded(tmp_path):
    assert load_env_file(tmp_path / "нет.env") is False


def test_cp1251_file_is_loaded_into_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("ORCH_TEST_FIO", raising=False)
    path = tmp_path / ".env"
    path.write_bytes("ORCH_TEST_FIO=Петров Пётр\n".encode("cp1251"))
    assert load_env_file(path) is True
    assert os.environ["ORCH_TEST_FIO"] == "Петров Пётр"


def test_override_replaces_existing_value(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCH_TEST_URL", "http://old")
    path = tmp_path / ".env"
    path.write_text("ORCH_TEST_URL=http://new\n", encoding="utf-8")
    load_env_file(path)
    assert os.environ["ORCH_TEST_URL"] == "http://old"
    load_env_file(path, override=True)
    assert os.environ["ORCH_TEST_URL"] == "http://new"
