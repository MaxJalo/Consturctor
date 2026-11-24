"""TasksII не подменяет пустой отбор по человеку всем ответом HTTP."""

from __future__ import annotations


def test_http_tasks_keep_only_the_named_user(monkeypatch) -> None:
    from app.tools.onec import docflow_http_tasks, dok_http

    monkeypatch.setattr(docflow_http_tasks, "dok_http_base_url", lambda: "http://dok/hs/dterp")
    monkeypatch.setattr(docflow_http_tasks, "dok_http_auth", lambda _args=None: ("user", "secret"))
    monkeypatch.setattr(dok_http, "set_request_auth", lambda *_args: None)
    monkeypatch.setattr(dok_http, "clear_request_auth", lambda: None)
    monkeypatch.setattr(
        dok_http,
        "fetch_user_document_executions",
        lambda *_args, **_kwargs: [
            {"Исполнитель": "Карташова Анастасия Эдуардовна", "Description": "Моя"},
            {"Исполнитель": "Иванов Иван Иванович", "Description": "Чужая"},
        ],
    )

    rows, warning = docflow_http_tasks.fetch_document_executor_tasks_http(
        user_ref="82FBCC3C",
        fio="Карташова Анастасия Эдуардовна",
        only_open=False,
        limit=10,
    )

    assert warning == ""
    assert [row["title"] for row in rows] == ["Моя"]


def test_http_tasks_do_not_return_the_whole_list_when_nobody_matches(monkeypatch) -> None:
    from app.tools.onec import docflow_http_tasks, dok_http

    monkeypatch.setattr(docflow_http_tasks, "dok_http_base_url", lambda: "http://dok/hs/dterp")
    monkeypatch.setattr(docflow_http_tasks, "dok_http_auth", lambda _args=None: ("user", "secret"))
    monkeypatch.setattr(dok_http, "set_request_auth", lambda *_args: None)
    monkeypatch.setattr(dok_http, "clear_request_auth", lambda: None)
    monkeypatch.setattr(
        dok_http,
        "fetch_user_document_executions",
        lambda *_args, **_kwargs: [
            {"Description": "Без колонки исполнителя"},
            {"Исполнитель": "Иванов Иван Иванович", "Description": "Чужая"},
        ],
    )

    rows, warning = docflow_http_tasks.fetch_document_executor_tasks_http(
        user_ref="82FBCC3C",
        fio="Карташова Анастасия Эдуардовна",
        only_open=False,
        limit=10,
    )

    assert rows == []
    assert warning == ""
