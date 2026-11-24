from datetime import datetime

from app.tools.ac.com_backed_tools import (
    OutlookCreateEventComTool,
    OutlookReadCalendarComTool,
)

from app.tools.ac.workers.outlook_com_actions import (
    _attach_attendees,
    _calendar_access_hint,
    _calendar_read_targets,
    _compute_free_slots,
    _folder_matches_person,
    _is_public_meetings_label,
    _iter_outlook_explorers,
    _meeting_specs,
    _open_shared_calendar,
    _people_from_input,
    _people_names,
    _resolve_person_calendar_folder,
    _wall_clock_shift,
    event_involves_person,
    stamp_ai_agent_meeting,
)


class _DummyWorker:
    def execute(self, task):
        return None


def test_calendar_read_targets_do_not_prepend_profile_owner() -> None:
    amural = "Амураль Игорь Борисович"
    ilchenko = "Ильченко Екатерина Александровна"
    assert _calendar_read_targets([amural], [], ilchenko, include_own=False) == [amural]
    assert _calendar_read_targets([amural], [], ilchenko, include_own=True) == [amural, ilchenko]
    # На компьютере Мангасаряна его календарь уже в списке — второй раз не добавляем.
    assert _calendar_read_targets([amural], [], amural, include_own=True) == [amural]
    # Без явного списка по-прежнему читается календарь профиля.
    assert _calendar_read_targets([], [], ilchenko, include_own=False) == [ilchenko]


def test_wall_clock_shift_adds_moscow_offset_back() -> None:
    wanted = datetime(2026, 10, 13, 13, 0)
    observed = datetime(2026, 10, 13, 10, 0)
    shift = _wall_clock_shift(wanted, observed)
    assert shift is not None
    assert int(shift.total_seconds()) == 3 * 3600
    assert _wall_clock_shift(wanted, wanted) is None
    assert _wall_clock_shift(wanted, datetime(2026, 10, 14, 13, 0)) is None


def test_outlook_com_timeout_allows_slow_calendar() -> None:
    worker = _DummyWorker()
    assert OutlookReadCalendarComTool(worker).definition.timeout_seconds >= 180
    assert OutlookCreateEventComTool(worker).definition.timeout_seconds >= 180


def test_outlook_create_runs_in_gui_process() -> None:
    from app.tools.ac.dispatch import build_registry
    from app.tools.ac.workers.outlook_com_worker import OutlookComWorker

    registry = build_registry()
    create = registry.get("outlook.create_event")
    read = registry.get("outlook.read_calendar")
    assert isinstance(create._worker, OutlookComWorker)
    assert isinstance(read._worker, OutlookComWorker)


class _FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2

    def __init__(self, values: dict[str, int] | None) -> None:
        self.values = values

    def OpenKey(self, _root, _path, _reserved, _access):  # noqa: N802
        if self.values is None:
            raise OSError("no key")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def QueryValueEx(self, _key, name):  # noqa: N802
        if name not in self.values:
            raise OSError(name)
        return self.values[name], 4

    def DeleteValue(self, _key, name):  # noqa: N802
        del self.values[name]


def test_deny_policy_written_by_app_is_removed() -> None:
    from app.tools.ac.workers.outlook_com_actions import _remove_deny_policy

    prompts = ("PromptOOMSend", "PromptOOMAddressBookAccess")
    fake = _FakeWinreg({"AdminSecurityMode": 3, "PromptOOMSend": 2, "PromptOOMAddressBookAccess": 2})
    _remove_deny_policy(fake, "16.0", prompts)
    assert fake.values == {}


def test_admin_outlook_policy_is_kept() -> None:
    from app.tools.ac.workers.outlook_com_actions import _remove_deny_policy

    prompts = ("PromptOOMSend", "PromptOOMAddressBookAccess")
    admin = {"AdminSecurityMode": 3, "PromptOOMSend": 1, "PromptOOMAddressBookAccess": 2}
    fake = _FakeWinreg(dict(admin))
    _remove_deny_policy(fake, "16.0", prompts)
    assert fake.values == admin
    _remove_deny_policy(_FakeWinreg(None), "16.0", prompts)


def test_outgoing_letter_body_is_content_not_subject() -> None:
    import pytest

    from app.tools.ac.workers.outlook_com_actions import _outgoing_letter_fields
    from app.tools.ac.workers.outlook_com_errors import OutlookAccessError

    _to, subject, body = _outgoing_letter_fields(
        {
            "to": "a@b.ru",
            "subject": "ПРОВЕРКА ОТПРАВКИ ИСХОДЯШКИ",
            "body": "Текст из содержания исходящей",
        }
    )
    assert subject == "ПРОВЕРКА ОТПРАВКИ ИСХОДЯШКИ"
    assert body == "Текст из содержания исходящей"
    with pytest.raises(OutlookAccessError, match="содержание"):
        _outgoing_letter_fields({"to": "a@b.ru", "subject": "Тема", "body": "  "})


def test_sent_mail_matches_display_name_when_recent() -> None:
    from app.tools.ac.workers.outlook_com_actions import _sent_mail_matches

    assert _sent_mail_matches(
        "Проверка отправки",
        "sktb_razvitie9@turbo-don.ru",
        "Проверка отправки",
        "Мангасарян Давид Каренович",
        recent=True,
    )
    assert not _sent_mail_matches(
        "Проверка отправки",
        "sktb_razvitie9@turbo-don.ru",
        "Проверка отправки",
        "Мангасарян Давид Каренович",
        recent=False,
    )
    assert _sent_mail_matches(
        "Проверка отправки",
        "sktb_razvitie9@turbo-don.ru",
        "Проверка отправки",
        "Мангасарян Давид Каренович <sktb_razvitie9@turbo-don.ru>",
        recent=False,
    )
    assert not _sent_mail_matches(
        "Другая тема",
        "sktb_razvitie9@turbo-don.ru",
        "Проверка отправки",
        "sktb_razvitie9@turbo-don.ru",
        recent=True,
    )


def test_send_outgoing_letter_requires_email() -> None:
    import pytest

    from app.tools.ac.workers.outlook_com_actions import send_outgoing_letter
    from app.tools.ac.workers.outlook_com_errors import OutlookAccessError

    with pytest.raises(OutlookAccessError, match="email"):
        send_outgoing_letter({"to": "не адрес", "subject": "Тема", "body": "Текст"})


def test_outgoing_letter_signature_keeps_company_and_phones() -> None:
    from app.tools.ac.workers.outlook_com_actions import _signature_lines

    lines = _signature_lines(
        {
            "fio": "Жалыбин Максим Дмитриевич",
            "position": "Инженер",
            "work_phone": "200",
            "mobile_phone": "900",
        },
        "testii@turbo-don.ru",
    )
    assert lines[0] == "С уважением,"
    assert "ГК «Турбулентность-ДОН»" in lines
    assert "1-ый километр Новошахтинского шоссе, база «Спектр», стр. 6/8" in lines
    assert "testii@turbo-don.ru" in lines
    assert "раб. тел: 200" in lines
    assert "тел. моб.: 900" in lines


def test_send_outgoing_letter_is_routed() -> None:
    from app.tools.ac.dispatch import build_registry
    from app.tools.ac.workers.models import WorkerTask
    from app.tools.ac.workers.outlook_com_worker import OutlookComWorker

    registry = build_registry()
    assert registry.has_tool("outlook.send_outgoing_letter")
    result = OutlookComWorker(allow_direct_com_calls=False).execute(
        WorkerTask(
            task_id="outgoing-letter",
            tool_name="outlook.send_outgoing_letter",
            input_data={"to": "a@b.c", "subject": "Тема", "body": "Текст"},
        )
    )
    assert result.ok is False
    assert result.error_type == "DIRECT_COM_CALL_DISABLED"


def test_outlook_mail_panel_tools_registered() -> None:
    from app.tools.ac.dispatch import build_registry

    registry = build_registry()
    for name in (
        "outlook.fetch_message",
        "outlook.save_attachment",
        "outlook.save_message",
        "onec.register_incoming_from_mail",
        "outlook.display_message",
        "outlook.mark_read",
    ):
        assert registry.has_tool(name), name


def test_outlook_save_failure_is_retried() -> None:
    from app.tools.ac.workers.outlook_com_actions import _is_transient_com_error

    err = Exception("placeholder")
    err.args = (
        -2147352567,
        "Ошибка.",
        (4096, "Microsoft Outlook", "Не выполнено.", None, 0, -2147467263),
        None,
    )
    assert _is_transient_com_error(err)


def test_people_names_from_string_and_list() -> None:
    assert _people_names("Иванов Иван; Петров П.П.") == ["Иванов Иван", "Петров П.П."]
    assert _people_from_input(
        {"attendees": [{"fio": "Сидоров"}, "a@turbo-don.ru"], "people": "Сидоров"}
    ) == ["Сидоров", "a@turbo-don.ru"]


def test_meeting_specs_keep_attendees_and_organizer() -> None:
    specs = _meeting_specs(
        {
            "subject": "Планерка",
            "start": "2026-09-07T10:00:00",
            "duration_minutes": 45,
            "attendees": ["Мангасарян Давид Каренович", "Уставицкий А. А."],
            "organizer": "Ильченко Екатерина Александровна",
        }
    )
    assert len(specs) == 1
    assert specs[0]["attendees"] == [
        "Мангасарян Давид Каренович",
        "Уставицкий А. А.",
        "Совещания <calendar@turbo-don.ru>",
    ]
    again = _meeting_specs(
        {
            "subject": "Планерка",
            "start": "2026-09-07T10:00:00",
            "attendees": ["Совещания <calendar@turbo-don.ru>"],
        }
    )
    assert again[0]["attendees"] == ["Совещания <calendar@turbo-don.ru>"]
    assert specs[0]["organizer"] == "Ильченко Екатерина Александровна"
    assert specs[0]["send_invites"] is True
    assert specs[0]["recurrence_kind"] == ""
    assert specs[0]["work_week"] is False


def test_participants_body_lists_mail_and_planner() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        compose_participants_body,
        meeting_planner_line,
        short_person_name,
    )

    assert short_person_name("Жалыбин Максим Дмитриевич") == "Жалыбин М.Д."
    planner = meeting_planner_line("Жалыбин Максим Дмитриевич", "Инженер")
    lines = [
        "Ясыров Богдан Джумазаевич <sktb_razvitie1@turbo-don.ru>",
        "Жалыбин Максим Дмитриевич <npo_ii4@turbo-don.ru>",
    ]
    text = compose_participants_body(lines, planner, "")
    assert text == (
        "Участники\n"
        "\n"
        "Ясыров Богдан Джумазаевич <sktb_razvitie1@turbo-don.ru>;\n"
        "Жалыбин Максим Дмитриевич <npo_ii4@turbo-don.ru>\n"
        "\n"
        "запланировал(а) Жалыбин М.Д. Инженер"
    )
    again = compose_participants_body(lines, planner, text + "\n\nПовестка")
    assert again.count("Участники") == 1
    assert again.endswith("Повестка")


def test_workweek_moves_one_meeting_and_keeps_series_day() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        _meeting_span,
        first_monthly_start,
        nearest_workday,
        outlook_weekday_mask,
    )

    saturday = datetime(2026, 10, 17, 13, 0)
    sunday = datetime(2026, 10, 18, 13, 0)
    assert nearest_workday(saturday) == datetime(2026, 10, 16, 13, 0)
    assert nearest_workday(sunday) == datetime(2026, 10, 19, 13, 0)
    assert outlook_weekday_mask(0) == 2
    assert outlook_weekday_mask(5) == 64

    one_start, one_end = _meeting_span(
        {
            "start": saturday,
            "end": datetime(2026, 10, 17, 14, 0),
            "recurrence_kind": "",
            "work_week": True,
        }
    )
    assert one_start == datetime(2026, 10, 16, 13, 0)
    assert one_end == datetime(2026, 10, 16, 14, 0)

    series_start, _series_end = _meeting_span(
        {
            "start": saturday,
            "end": datetime(2026, 10, 17, 14, 0),
            "recurrence_kind": "weekly",
            "work_week": True,
        }
    )
    assert series_start == saturday
    assert first_monthly_start(datetime(2026, 10, 13, 13, 0), 15) == datetime(2026, 10, 15, 13, 0)
    assert first_monthly_start(datetime(2026, 2, 1, 9, 0), 31) == datetime(2026, 3, 31, 9, 0)


def test_attach_attendees_marks_meeting() -> None:
    class _Recipients:
        def __init__(self) -> None:
            self.added: list[str] = []

        def Add(self, name: str):
            self.added.append(name)
            return type("R", (), {"Type": 0})()

        def ResolveAll(self) -> bool:
            return True

    appt = type("A", (), {})()
    appt.MeetingStatus = 0
    appt.Recipients = _Recipients()
    added = _attach_attendees(appt, ["Иванов", "Петров"])
    assert added == ["Иванов", "Петров"]
    assert appt.MeetingStatus == 1
    assert appt.Recipients.added == ["Иванов", "Петров"]


def test_public_meetings_label() -> None:
    assert _is_public_meetings_label("Совещания")
    assert _is_public_meetings_label("Совещания - Календарь")
    assert not _is_public_meetings_label("Календарь")


def test_event_involves_person_filters_attendees() -> None:
    event = {
        "own_calendar": False,
        "organizer": "Секретарь",
        "required_attendees": "Амураль Игорь Борисович; Ильченко Е.А.",
        "optional_attendees": "",
        "subject": "Совет директоров",
        "calendar_owner": "Совещания",
    }
    assert event_involves_person(event, "Амураль Игорь Борисович")
    assert not event_involves_person(event, "Жалыбин Максим Дмитриевич")


def test_event_involves_person_by_location_when_attendees_empty() -> None:
    event = {
        "own_calendar": False,
        "organizer": "",
        "required_attendees": "",
        "optional_attendees": "",
        "subject": "Ежедневное совещание с директором по персоналу РК",
        "location": "на уровне ПСД Амураль И.Б. в его кабинете",
        "calendar_owner": "Совещания",
    }
    assert event_involves_person(event, "Амураль Игорь Борисович")
    assert not event_involves_person(event, "Жалыбин Максим Дмитриевич")
    cabinet = dict(event, location="в кабинете ПСД Амураль И.Б.")
    assert event_involves_person(cabinet, "Амураль Игорь Борисович")


def test_folder_matches_person_by_lastname() -> None:
    assert _folder_matches_person("Календарь — Жалыбин Максим", "Жалыбин Максим Дмитриевич")
    assert _folder_matches_person("Жалыбин Максим Дмитриевич", "Жалыбин М.Д.")
    assert not _folder_matches_person("Календарь", "Жалыбин Максим Дмитриевич")
    assert not _folder_matches_person("Комарькова Анастасия", "Жалыбин Максим Дмитриевич")


def test_resolve_person_calendar_uses_visible_not_own() -> None:
    shared = object()
    own = object()

    class _Ns:
        pass

    def fake_own(_namespace):
        return own

    def fake_visible(_outlook, _namespace, _own_name=""):
        return [
            ("Комарькова Анастасия Эдуардовна", own, True),
            ("Календарь — Жалыбин", shared, False),
        ]

    def fail_shared(_namespace, _person):
        raise AssertionError("shared should not be called when visible matches")

    import app.tools.ac.workers.outlook_com_actions as actions

    original_own = actions._own_calendar_folder
    original_visible = actions._iter_visible_calendar_folders
    original_shared = actions._open_shared_calendar
    actions._own_calendar_folder = fake_own
    actions._iter_visible_calendar_folders = fake_visible
    actions._open_shared_calendar = fail_shared
    try:
        folder, status = _resolve_person_calendar_folder(
            object(),
            _Ns(),
            "Жалыбин Максим Дмитриевич",
            "Комарькова Анастасия Эдуардовна",
        )
    finally:
        actions._own_calendar_folder = original_own
        actions._iter_visible_calendar_folders = original_visible
        actions._open_shared_calendar = original_shared
    assert folder is shared
    assert status == "visible"


def test_resolve_person_calendar_does_not_fallback_to_own() -> None:
    own = object()

    class _Ns:
        pass

    def fake_own(_namespace):
        return own

    def fake_visible(_outlook, _namespace, _own_name=""):
        return [("Комарькова Анастасия Эдуардовна", own, True)]

    def fake_shared(_namespace, _person):
        return None, "denied"

    import app.tools.ac.workers.outlook_com_actions as actions

    original_own = actions._own_calendar_folder
    original_visible = actions._iter_visible_calendar_folders
    original_shared = actions._open_shared_calendar
    actions._own_calendar_folder = fake_own
    actions._iter_visible_calendar_folders = fake_visible
    actions._open_shared_calendar = fake_shared
    try:
        folder, status = _resolve_person_calendar_folder(
            object(),
            _Ns(),
            "Жалыбин Максим Дмитриевич",
            "Ильченко Екатерина Александровна",
        )
    finally:
        actions._own_calendar_folder = original_own
        actions._iter_visible_calendar_folders = original_visible
        actions._open_shared_calendar = original_shared
    assert folder is None
    assert status == "denied"


def test_iter_outlook_explorers_uses_collection_when_active_missing() -> None:
    second = object()

    class _Explorers:
        Count = 1

        def Item(self, index: int):
            assert index == 1
            return second

    class _Outlook:
        def ActiveExplorer(self):
            return None

        Explorers = _Explorers()

    assert list(_iter_outlook_explorers(_Outlook())) == [second]


def test_unreadable_calendar_has_access_hint() -> None:
    assert _calendar_access_hint("unreadable")
    assert not _calendar_access_hint("shared")


def test_person_lookup_queries_expand_initials() -> None:
    from app.tools.ac.workers.outlook_com_actions import _person_lookup_queries

    queries = _person_lookup_queries("Комарькова А.Э.")
    assert queries[0] == "Комарькова А.Э."
    assert "Комарькова А" in queries
    assert "Комарькова" in queries


def test_open_shared_calendar_unresolved() -> None:
    class _Recipient:
        Resolved = False

        def Resolve(self) -> bool:
            return False

    class _Ns:
        def CreateRecipient(self, _name: str):
            return _Recipient()

    folder, status = _open_shared_calendar(_Ns(), "Неизвестный")
    assert folder is None
    assert status == "unresolved"


def test_stamp_ai_agent_meeting_adds_prefix_and_footer() -> None:
    subject, body = stamp_ai_agent_meeting("Серия совещаний", "План на неделю")
    assert subject.startswith("[ИИ-агент]")
    assert "Серия совещаний" in subject
    assert "Создано ИИ-агентом Constructor." in body


def test_stamp_ai_agent_meeting_is_idempotent() -> None:
    subject, body = stamp_ai_agent_meeting("[ИИ-агент] Уже помечено", "Создано ИИ-агентом Constructor.")
    assert subject.count("[ИИ-агент]") == 1
    assert body.count("Создано ИИ-агентом Constructor.") == 1


def test_verify_save_requires_entry_id() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        OutlookAccessError,
        _verify_saved_appointment,
    )

    class _Appt:
        EntryID = ""

    try:
        _verify_saved_appointment(object(), _Appt())
    except OutlookAccessError as exc:
        assert "не вернул идентификатор" in str(exc).casefold() or "идентификатор" in str(exc).casefold()
        return
    raise AssertionError("empty EntryID must fail verification")


def test_verify_save_requires_readable_item() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        OutlookAccessError,
        _verify_saved_appointment,
    )

    class _Appt:
        EntryID = "entry-1"

    class _Ns:
        def GetItemFromID(self, _entry_id):
            return None

    class _Outlook:
        def GetNamespace(self, _kind):
            return _Ns()

    try:
        _verify_saved_appointment(_Outlook(), _Appt())
    except OutlookAccessError:
        return
    raise AssertionError("missing calendar item after Save must fail")


def test_com_worker_cancel_kills_process() -> None:
    from app.tools.ac.workers.subprocess_com_worker import SubprocessComWorker

    worker = SubprocessComWorker()

    class _Proc:
        def __init__(self) -> None:
            self.killed = False

        def poll(self):
            return None

        def kill(self) -> None:
            self.killed = True

    proc = _Proc()
    worker._process = proc  # type: ignore[assignment]
    assert worker.cancel() is True
    assert proc.killed is True
    assert worker._cancelled is True


def test_calendar_default_range_is_a_year() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        DEFAULT_CALENDAR_MAX_RESULTS,
        DEFAULT_DAYS_FORWARD,
        MAX_CALENDAR_RESULTS,
    )

    assert DEFAULT_DAYS_FORWARD >= 365
    assert DEFAULT_CALENDAR_MAX_RESULTS > 50
    assert MAX_CALENDAR_RESULTS > 50


class _CountHangItems:
    def __init__(self, rows: list) -> None:
        self._rows = rows
        self._index = -1
        self.count_calls = 0

    @property
    def Count(self) -> int:
        self.count_calls += 1
        raise AssertionError("Count must not be used for recurring calendar items")

    def GetFirst(self):
        self._index = 0
        return self._rows[0] if self._rows else None

    def GetNext(self):
        self._index += 1
        if 0 <= self._index < len(self._rows):
            return self._rows[self._index]
        return None

    def __iter__(self):
        raise AssertionError("for-in must not walk Outlook Items")


class _Event:
    def __init__(self, start: datetime, subject: str = "Meeting") -> None:
        self.Start = start
        self.End = start.replace(hour=start.hour + 1) if start.hour < 23 else start
        self.EntryID = "id-1"
        self.Subject = subject
        self.Location = "Room"
        self.Body = "X" * 400

    def __getattr__(self, name: str):
        if name == "PropertyAccessor":
            raise RuntimeError("no accessor in unit test")
        raise AttributeError(name)


def test_calendar_stops_once_start_passes_the_window() -> None:
    from app.tools.ac.workers.outlook_com_actions import _collect_calendar_events

    items = _CountHangItems(
        [
            _Event(datetime(2026, 8, 1, 9, 0), "old"),
            _Event(datetime(2026, 8, 20, 10, 0), "in"),
            _Event(datetime(2026, 9, 1, 10, 0), "late"),
            _Event(datetime(2026, 10, 1, 10, 0), "later"),
        ]
    )
    events, scanned = _collect_calendar_events(
        items,
        datetime(2026, 8, 20),
        datetime(2026, 8, 21),
        10,
        20,
        stop_at_end=True,
    )
    assert [item["subject"] for item in events] == ["in"]
    assert scanned == 3


def test_calendar_iterates_without_count() -> None:
    from app.tools.ac.workers.outlook_com_actions import _collect_calendar_events

    start = datetime(2026, 8, 20, 10, 0, 0)
    items = _CountHangItems([_Event(start)])
    events, scanned = _collect_calendar_events(
        items, datetime(2026, 8, 20), datetime(2026, 8, 21), 10, 20
    )
    assert scanned == 1
    assert events[0]["subject"] == "Meeting"
    assert events[0]["body_preview"] == ""
    assert items.count_calls == 0


def test_calendar_reads_all_day_flag() -> None:
    from app.tools.ac.workers.outlook_com_actions import _collect_calendar_events

    start = datetime(2026, 10, 21, 0, 0, 0)
    event = _Event(start, "Встречи на весь день")
    event.End = datetime(2026, 10, 22, 0, 0, 0)
    event.AllDayEvent = True
    events, scanned = _collect_calendar_events(
        _CountHangItems([event]),
        datetime(2026, 10, 21),
        datetime(2026, 10, 22),
        10,
        20,
    )
    assert scanned == 1
    assert events[0]["all_day"] is True
    assert events[0]["subject"] == "Встречи на весь день"


def test_free_slots_ignore_all_day_reminders() -> None:
    start = datetime(2026, 10, 21, 0, 0, 0)
    end = datetime(2026, 10, 22, 0, 0, 0)
    slots = _compute_free_slots(
        [
            {
                "start": "2026-10-21 00:00:00",
                "end": "2026-10-22 00:00:00",
                "all_day": True,
            }
        ],
        start,
        end,
    )
    assert slots[0]["start"].startswith("2026-10-21T09:00")
    assert slots[-1]["end"].startswith("2026-10-21T18:00")


def test_calendar_body_is_opt_in() -> None:
    from app.tools.ac.workers.outlook_com_actions import _collect_calendar_events

    start = datetime(2026, 8, 20, 10, 0, 0)
    items = _CountHangItems([_Event(start)])
    events, _scanned = _collect_calendar_events(
        items,
        datetime(2026, 8, 20),
        datetime(2026, 8, 21),
        10,
        20,
        include_body=True,
    )
    assert events[0]["body_preview"]


def test_month_windows_split_year() -> None:
    from app.tools.ac.workers.outlook_com_actions import _month_windows

    windows = _month_windows(datetime(2026, 8, 1), datetime(2026, 10, 1))
    assert len(windows) == 2
    assert windows[0][0] == datetime(2026, 8, 1)
    assert windows[0][1] == datetime(2026, 9, 1)
    assert windows[1][1] == datetime(2026, 10, 1)


def test_free_slots_skip_busy_work_hours() -> None:
    start = datetime(2026, 8, 20, 0, 0, 0)  # Thursday
    end = datetime(2026, 8, 21, 0, 0, 0)
    events = [
        {"start": "2026-08-20 10:00:00", "end": "2026-08-20 11:00:00"},
    ]
    slots = _compute_free_slots(events, start, end)
    assert slots[0]["start"].startswith("2026-08-20T09:00")
    assert any(item["start"].startswith("2026-08-20T11:00") for item in slots)
    assert all(not (item["start"] <= "2026-08-20T10:00" < item["end"]) for item in slots)


def test_event_involves_person_keeps_own_calendar_without_attendees() -> None:
    from app.tools.ac.workers.outlook_com_actions import event_involves_person

    assert event_involves_person(
        {
            "own_calendar": True,
            "calendar_owner": "Календарь",
            "organizer": "",
            "required_attendees": "",
            "subject": "Планерка",
        },
        "Комаркова Анна Владимировна",
    )


def test_event_involves_person_by_organizer_and_attendees() -> None:
    from app.tools.ac.workers.outlook_com_actions import event_involves_person

    ilchenko = "Ильченко Екатерина Александровна"
    assert event_involves_person(
        {"organizer": "Ильченко Екатерина Александровна", "required_attendees": ""},
        ilchenko,
    )
    assert event_involves_person(
        {
            "organizer": "Донцова Анна Егоровна",
            "required_attendees": "Ильченко Е.А.; Мангасарян Д.К.",
        },
        ilchenko,
    )
    assert event_involves_person(
        {"subject": "Планерка с Ильченко Екатериной", "organizer": "Донцова"},
        ilchenko,
    )
    assert not event_involves_person(
        {
            "organizer": "Мангасарян Давид Каренович",
            "required_attendees": "Уставицкий А. А.",
            "subject": "Планерное совещание",
        },
        ilchenko,
    )


def test_same_calendar_person_matches_partial_fio() -> None:
    from app.tools.ac.workers.outlook_com_actions import _same_calendar_person

    assert _same_calendar_person(
        "Ильченко Екатерина Александровна",
        "Ильченко Екатерина Александровна",
    )
    assert _same_calendar_person("Ильченко Екатерина Александровна", "Ильченко Е. А.")
    assert not _same_calendar_person("Ильченко", "")


def test_restrict_filters_put_russian_locale_first() -> None:
    from app.tools.ac.workers.outlook_com_actions import restrict_filter_strings

    filters = restrict_filter_strings(datetime(2026, 8, 31, 0, 0), datetime(2026, 9, 7, 0, 0))
    assert filters[0] == "[Start] >= '31.08.2026 00:00' AND [Start] <= '07.09.2026 00:00'"
    assert any("08/31/2026" in item for item in filters)


def test_iso_com_datetime_normalizes_naive_and_text() -> None:
    from datetime import timezone

    from app.tools.ac.workers.outlook_com_actions import _iso_com_datetime

    assert _iso_com_datetime(datetime(2026, 9, 3, 14, 0, 0)) == "2026-09-03T14:00:00"
    assert _iso_com_datetime("2026-09-03 14:00:00") == "2026-09-03T14:00:00"
    # pywintypes often tags a local ReceivedTime as UTC; keep the wall-clock.
    assert (
        _iso_com_datetime(datetime(2026, 9, 16, 9, 38, 0, tzinfo=timezone.utc))
        == "2026-09-16T09:38:00"
    )


def test_collect_mail_messages_uses_iso_received_time() -> None:
    from datetime import timezone

    from app.tools.ac.workers.outlook_com_actions import _collect_mail_messages

    class _Message:
        Subject = "КП"
        Body = ""
        ReceivedTime = datetime(2026, 9, 16, 9, 38, 0, tzinfo=timezone.utc)
        EntryID = "e-mail-1"
        UnRead = True

    rows, scanned = _collect_mail_messages(
        [_Message()],
        folder_name="Inbox",
        date_attr="ReceivedTime",
        direction="inbox",
        query=None,
        start_at=datetime(2026, 9, 16, 0, 0, 0),
        end_at=datetime(2026, 9, 16, 23, 59, 59),
        max_results=10,
        max_scan_items=20,
    )
    assert scanned == 1
    assert rows[0]["datetime"] == "2026-09-16T09:38:00"
    assert rows[0]["received_at"] == "2026-09-16T09:38:00"


def test_collect_range_retries_restrict_when_us_filter_is_empty() -> None:
    from app.tools.ac.workers.outlook_com_actions import _collect_calendar_range

    class _Item:
        def __init__(self) -> None:
            self.EntryID = "e1"
            self.Subject = "Планерка"
            self.Start = datetime(2026, 9, 3, 10, 0, 0)
            self.End = datetime(2026, 9, 3, 11, 0, 0)
            self.Location = ""
            self.PropertyAccessor = type("A", (), {"GetProperty": staticmethod(lambda _s: "")})()

    class _Items:
        def Restrict(self, restriction: str):
            if "31.08.2026" in restriction:
                return [_Item()]
            return []

    events, scanned = _collect_calendar_range(
        _Items(),
        datetime(2026, 8, 31),
        datetime(2026, 9, 7),
        max_results=20,
        max_scan_items=50,
        include_body=False,
    )
    assert scanned >= 1
    assert events[0]["subject"] == "Планерка"
    assert events[0]["start"] == "2026-09-03T10:00:00"


def _mapi_not_found() -> Exception:
    return Exception(
        -2147352567,
        "Ошибка.",
        (4096, "Microsoft Outlook", "Ошибка операции клиента.", None, 0, -2147221233),
        None,
    )


def test_mapi_not_found_is_detected_from_nested_hresult() -> None:
    from app.tools.ac.workers.outlook_com_actions import (
        _is_mapi_not_found,
        _outlook_access_message,
    )

    exc = _mapi_not_found()
    assert _is_mapi_not_found(exc) is True
    text = _outlook_access_message("Ошибка доступа к Outlook Calendar", exc)
    assert "MAPI_E_NOT_FOUND" in text
    assert "программный доступ" not in text


def test_iter_outlook_items_stops_on_mapi_not_found() -> None:
    from app.tools.ac.workers.outlook_com_actions import _iter_outlook_items

    class _Items:
        def GetFirst(self):
            raise _mapi_not_found()

        def GetNext(self):
            raise AssertionError("GetNext should not run")

    assert list(_iter_outlook_items(_Items())) == []


def test_own_calendar_falls_back_to_store() -> None:
    from app.tools.ac.workers.outlook_com_actions import _own_calendar_folder

    calendar = object()

    class _Store:
        DisplayName = "Mailbox"

        def GetDefaultFolder(self, folder_id: int):
            assert folder_id == 9
            return calendar

    class _Namespace:
        Stores = [_Store()]

        def GetDefaultFolder(self, folder_id: int):
            raise _mapi_not_found()

    assert _own_calendar_folder(_Namespace()) is calendar


def test_own_calendar_logs_on_then_opens() -> None:
    from app.tools.ac.workers.outlook_com_actions import _own_calendar_folder

    calendar = object()

    class _Namespace:
        Stores = []
        Folders = []
        logged = False

        def GetDefaultFolder(self, folder_id: int):
            if self.logged:
                return calendar
            raise _mapi_not_found()

        def Logon(self, *_args, **_kwargs):
            self.logged = True

    assert _own_calendar_folder(_Namespace()) is calendar


def test_own_calendar_walks_appointment_folder() -> None:
    from app.tools.ac.workers.outlook_com_actions import _own_calendar_folder

    class _Cal:
        DefaultItemType = 1
        Name = "Календарь"
        EntryID = "cal"
        Folders = []

    class _Root:
        DefaultItemType = 0
        Name = "Mailbox"
        EntryID = "root"
        Folders = [_Cal()]

    class _Namespace:
        Stores = []
        Folders = [_Root()]

        def GetDefaultFolder(self, folder_id: int):
            raise _mapi_not_found()

    assert _own_calendar_folder(_Namespace()) is _Root.Folders[0]
