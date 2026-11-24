from app.services import assignment_docflow_tasks as mod


def _patch(monkeypatch, *, fail_users=()):
    tried: list[str] = []

    def fake_load_config(*, username, password, **_):
        tried.append(username)
        if username in fail_users:
            raise RuntimeError("HTTP 401: Документооборот отклонил Basic-учётку")
        return username

    monkeypatch.setattr("app.tools.onec.dok_soap.load_config", fake_load_config)
    monkeypatch.setattr(mod, "_rows_for", lambda config, refs: {ref: [{"by": config}] for ref in refs})
    return tried


def test_without_session_password_reads_as_service_account(monkeypatch):
    tried = _patch(monkeypatch)
    monkeypatch.setattr(mod, "_service_login", lambda: ("Робот", "secret"))
    rows, error = mod._session_rows({"fio": "", "password": ""}, ["ref-1"])
    assert error == ""
    assert rows["ref-1"][0]["by"] == "Робот"
    assert tried == ["Робот"]


def test_rejected_session_falls_back_to_service_account(monkeypatch):
    tried = _patch(monkeypatch, fail_users={"Ильченко"})
    monkeypatch.setattr(mod, "_service_login", lambda: ("Робот", "secret"))
    monkeypatch.setattr(
        "app.tools.onec.docflow_inbox_fetch._soap_login_attempts",
        lambda args: [("Ильченко", "pwd")],
    )
    rows, error = mod._session_rows({"fio": "Ильченко", "password": "pwd"}, ["ref-1"])
    assert error == "" and rows["ref-1"][0]["by"] == "Робот"
    assert tried == ["Ильченко", "Робот"]


def test_empty_session_falls_back_to_service_history(monkeypatch):
    tried: list[str] = []

    def fake_load_config(*, username, password, **_):
        tried.append(username)
        return username

    def fake_rows(config, refs):
        if config == "Ильченко":
            return {ref: [] for ref in refs}
        return {ref: [{"id": "e1", "by": config}] for ref in refs}

    monkeypatch.setattr("app.tools.onec.dok_soap.load_config", fake_load_config)
    monkeypatch.setattr(mod, "_rows_for", fake_rows)
    monkeypatch.setattr(mod, "_service_login", lambda: ("Робот", "secret"))
    monkeypatch.setattr(
        "app.tools.onec.docflow_inbox_fetch._soap_login_attempts",
        lambda args: [("Ильченко", "pwd")],
    )

    rows, error = mod._session_rows({"fio": "Ильченко", "password": "pwd"}, ["ref-1"])

    assert error == ""
    assert rows["ref-1"][0]["id"] == "e1"
    assert tried == ["Ильченко", "Робот"]


def test_execution_task_is_taken_from_the_docflow_card(monkeypatch):
    erp = "65d190fa-dc30-11f1-98c0-6cb31113810c"
    card = "65d19140-dc30-11f1-98c0-6cb31113810c"
    asked: list[str] = []

    def fake_rows(_args, refs):
        asked.extend(refs)
        return ({card: [{"id": "task-1"}]} if card in refs else {refs[0]: []}), ""

    monkeypatch.setattr(mod, "_execution_ready", {})
    monkeypatch.setattr(mod, "_session_rows", fake_rows)
    monkeypatch.setattr(mod, "build_tasks", lambda rows: (rows, []))
    monkeypatch.setattr(mod, "open_execution_id", lambda tasks, _fio: str(tasks[0]["id"]) if tasks else "")
    monkeypatch.setattr(mod, "assignment_has_number", lambda _ref, number: number == "АСТ00-00124")
    monkeypatch.setattr(mod, "document_ref_for_number", lambda number: card if number == "АСТ00-00124" else "")

    assert mod.open_execution_task_id(erp, "Карташова Анастасия Эдуардовна", number="АСТ00-00124") == "task-1"
    assert asked == [erp, card]


def test_execution_search_asks_both_even_when_assignment_has_a_task(monkeypatch):
    erp = "65d190fa-dc30-11f1-98c0-6cb31113810c"
    card = "65d19140-dc30-11f1-98c0-6cb31113810c"
    asked: list[list[str]] = []

    def fake_rows(_args, refs):
        asked.append(list(refs))
        return {erp: [{"id": "on-erp"}], card: [{"id": "on-card"}]}, ""

    monkeypatch.setattr(mod, "_execution_ready", {})
    monkeypatch.setattr(mod, "_session_rows", fake_rows)
    monkeypatch.setattr(mod, "build_tasks", lambda rows: (rows, []))
    monkeypatch.setattr(mod, "open_execution_id", lambda tasks, _fio: str(tasks[0]["id"]) if tasks else "")
    monkeypatch.setattr(mod, "assignment_has_number", lambda _ref, _number: True)
    monkeypatch.setattr(mod, "document_ref_for_number", lambda _number: card)

    assert mod.open_execution_task_id(erp, "Карташова Анастасия Эдуардовна", number="АСТ00-00124") == "on-erp"
    assert asked == [[erp, card]]


def test_deleted_assignment_does_not_take_tasks_of_the_same_number(monkeypatch):
    erp = "0d183b3a-dc29-11f1-98c0-6cb31113810c"
    asked: list[list[str]] = []

    def fake_rows(_args, refs):
        asked.append(list(refs))
        return {refs[0]: []}, ""

    monkeypatch.setattr(mod, "_execution_ready", {})
    monkeypatch.setattr(mod, "_session_rows", fake_rows)
    monkeypatch.setattr(mod, "build_tasks", lambda rows: (rows, []))
    monkeypatch.setattr(mod, "open_execution_id", lambda tasks, _fio: str(tasks[0]["id"]) if tasks else "")
    monkeypatch.setattr(mod, "assignment_has_number", lambda _ref, _number: False)
    monkeypatch.setattr(mod, "document_ref_for_number", lambda _number: "65d19140-dc30-11f1-98c0-6cb31113810c")

    assert mod.open_execution_task_id(erp, "Карташова Анастасия Эдуардовна", number="АСТ00-00124") == ""
    assert asked == [[erp]]


def test_execution_task_comes_from_dump_when_session_has_no_password(monkeypatch):
    erp = "c345014e-e32c-11f1-98ca-6cb31113810e"
    monkeypatch.setattr(mod, "_execution_ready", {})
    monkeypatch.setattr(mod, "_session_rows", lambda *_args, **_kwargs: ({}, "нет пароля 1С сеанса"))
    monkeypatch.setattr(mod, "assignment_has_number", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(mod, "document_ref_for_number", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        mod,
        "_dump_rows_for_number",
        lambda number, subjects: [
            {
                "id": "c3450513-e32c-11f1-98ca-6cb31113810e",
                "step": "Исполнить",
                "name": 'Предоставить отчет ("Поручения (ТД) АСТ00-00127")',
                "performer": "Карташова Анастасия Эдуардовна",
                "executed": False,
                "number": "",
                "description": "Предоставить отчет о работе приложения Оркестратор",
                "target_id": "c34502c7-e32c-11f1-98ca-6cb31113810e",
                "begin": "2026-11-18T11:48:12",
            }
        ]
        if number == "АСТ00-00127"
        else [],
    )

    assert (
        mod.open_execution_task_id(erp, "Карташова Анастасия Эдуардовна", number="АСТ00-00127")
        == "c3450513-e32c-11f1-98ca-6cb31113810e"
    )
    matches = mod.open_execution_matches(erp, "Карташова Анастасия Эдуардовна", number="АСТ00-00127")
    assert matches[0]["id"] == "c3450513-e32c-11f1-98ca-6cb31113810e"
    assert "Предоставить отчет" in matches[0]["text"]


def test_no_password_and_no_service_account_keeps_old_error(monkeypatch):
    _patch(monkeypatch)
    monkeypatch.setattr(mod, "_service_login", lambda: ("", ""))
    rows, error = mod._session_rows({"fio": "", "password": ""}, ["ref-1"])
    assert rows == {} and error == "нет пароля 1С сеанса"
