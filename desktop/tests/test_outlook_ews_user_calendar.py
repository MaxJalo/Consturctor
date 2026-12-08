from datetime import datetime, timedelta

import pytest

from app.tools.ac.com_backed_tools import OutlookReadCalendarComTool, OutlookSearchMailComTool
from app.tools.ac.outlook_ews_calendar_tool import (
    OutlookEwsUserCalendarTool,
    OutlookEwsUserCreateEventTool,
    OutlookEwsUserSearchMailTool,
)
from app.tools.ac.workers.outlook_ews_user import (
    COMPANY_CALENDAR,
    MOSCOW,
    OutlookEwsUserError,
    _sspi_user_from_target,
    create_user_event,
    entry_id_from_ews,
    fetch_user_message,
    mark_user_message,
    read_tab_calendars,
    read_user_calendar,
    search_directory,
    search_user_mail,
    update_user_event,
)
from app.tools.hitl import needs_confirmation

TYPES = "http://schemas.microsoft.com/exchange/services/2006/types"
MESSAGES = "http://schemas.microsoft.com/exchange/services/2006/messages"
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"


def _envelope(body: str) -> str:
    return (
        f'<soap:Envelope xmlns:soap="{SOAP}" xmlns:t="{TYPES}" xmlns:m="{MESSAGES}">'
        f"<soap:Body>{body}</soap:Body></soap:Envelope>"
    )


RESOLVE = _envelope(
    f"""
    <m:ResolveNamesResponse>
      <m:ResponseMessages>
        <m:ResolveNamesResponseMessage ResponseClass="Success">
          <m:ResponseCode>NoError</m:ResponseCode>
          <m:ResolutionSet TotalItemsInView="1">
            <t:Resolution>
              <t:Mailbox>
                <t:Name>Карташова Анастасия Эдуардовна</t:Name>
                <t:EmailAddress>sktb_razvitie10@turbo-don.ru</t:EmailAddress>
              </t:Mailbox>
            </t:Resolution>
          </m:ResolutionSet>
        </m:ResolveNamesResponseMessage>
      </m:ResponseMessages>
    </m:ResolveNamesResponse>
    """
)

OWN = _envelope(
    f"""
    <m:FindItemResponse>
      <m:ResponseMessages>
        <m:FindItemResponseMessage ResponseClass="Success">
          <m:ResponseCode>NoError</m:ResponseCode>
          <m:RootFolder TotalItemsInView="1">
            <t:Items>
              <t:CalendarItem>
                <t:ItemId Id="ews-1" ChangeKey="ck-1"/>
                <t:Subject>Планёрка</t:Subject>
                <t:Start>2026-10-30T05:15:00Z</t:Start>
                <t:End>2026-10-30T06:00:00Z</t:End>
                <t:Location>переговорная</t:Location>
                <t:IsAllDayEvent>false</t:IsAllDayEvent>
                <t:IsCancelled>false</t:IsCancelled>
                <t:Organizer><t:Mailbox><t:Name>Иванов</t:Name></t:Mailbox></t:Organizer>
                <t:DisplayTo>Петров; Сидоров</t:DisplayTo>
              </t:CalendarItem>
            </t:Items>
          </m:RootFolder>
        </m:FindItemResponseMessage>
      </m:ResponseMessages>
    </m:FindItemResponse>
    """
)

DENIED = _envelope(
    """
    <m:FindItemResponse>
      <m:ResponseMessages>
        <m:FindItemResponseMessage ResponseClass="Error">
          <m:MessageText>Нет доступа к ящику</m:MessageText>
          <m:ResponseCode>ErrorAccessDenied</m:ResponseCode>
        </m:FindItemResponseMessage>
      </m:ResponseMessages>
    </m:FindItemResponse>
    """
)


def _post(xml: str) -> str:
    if "ResolveNames" in xml:
        return RESOLVE
    if "ErrorAccess" in xml:
        return DENIED
    return OWN


def test_reads_own_calendar_in_moscow_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME", "a.komarkova")
    monkeypatch.setenv("USERDOMAIN", "TURBO-DON")
    result = read_user_calendar({"date": "2026-10-30"}, post=_post)
    assert result["source"] == "outlook_ews_user"
    assert result["account"] == "TURBO-DON\\a.komarkova"
    assert result["mailbox"] == "sktb_razvitie10@turbo-don.ru"
    assert result["display_name"] == "Карташова Анастасия Эдуардовна"
    assert result["calendar"] == "sktb_razvitie10@turbo-don.ru"
    assert result["count"] == 1
    event = result["events"][0]
    assert event["subject"] == "Планёрка"
    assert event["start"] == "2026-10-30T08:15:00"
    assert event["end"] == "2026-10-30T09:00:00"
    assert event["location"] == "переговорная"
    assert event["organizer"] == "Иванов"
    assert event["required_attendees"] == ["Петров", "Сидоров"]
    assert event["item_id"] == "ews-1"
    assert event["entry_id"] == "ews-1"
    assert result["range_start"] == "2026-10-30T00:00:00"
    assert result["range_end"] == "2026-10-31T00:00:00"
    assert "free_slots" in result
    assert result["calendars"][0]["count"] == 1


def test_meetings_alias_opens_company_calendar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME", "a.komarkova")
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return _post(xml)

    result = read_user_calendar({"mailbox": "Совещания", "date": "2026-10-30"}, post=post)
    assert result["calendar"] == COMPANY_CALENDAR
    assert any(COMPANY_CALENDAR in xml for xml in seen)


def test_access_denied_is_an_error() -> None:
    def post(xml: str) -> str:
        if "ResolveNames" in xml:
            return RESOLVE
        return DENIED

    with pytest.raises(OutlookEwsUserError, match="Нет доступа"):
        read_user_calendar({"date": "2026-10-30"}, post=post)


def test_rejects_a_long_range() -> None:
    start = datetime.now(MOSCOW).date()
    end = start + timedelta(days=70)
    with pytest.raises(OutlookEwsUserError, match="62"):
        read_user_calendar(
            {"date_from": start.isoformat(), "date_to": end.isoformat()},
            post=_post,
        )


def test_days_forward_builds_a_window() -> None:
    from app.tools.ac.workers.outlook_ews_user import _date_window

    start_at, end_at = _date_window({"days_forward": 7})
    assert (end_at - start_at).days == 7


def test_people_filter_opens_meetings_mailbox() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return _post(xml)

    result = read_user_calendar(
        {"date": "2026-10-30", "people": ["Петров"]},
        post=post,
    )
    assert any(COMPANY_CALENDAR in xml for xml in seen)
    assert result["count"] == 1
    assert result["events"][0]["required_attendees"] == ["Петров", "Сидоров"]
    empty = read_user_calendar(
        {"date": "2026-10-30", "people": ["НетТакогоУчастника"]},
        post=post,
    )
    assert empty["count"] == 0


def test_classic_read_calendar_is_local_ews_wrapper() -> None:
    from app.tools.ac.com_backed_tools import OutlookReadCalendarComTool
    from app.tools.ac.tooling import ToolExecutionMode

    tool = OutlookReadCalendarComTool()
    assert tool.definition.name == "outlook.read_calendar"
    assert tool.definition.execution_mode == ToolExecutionMode.LOCAL
    assert "62" in (tool.definition.description or "")


def test_tool_returns_the_ews_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.tools.ac.outlook_ews_calendar_tool.read_user_calendar",
        lambda data: {"ok": True, "source": "outlook_ews_user", "count": 0, "events": []},
    )
    result = OutlookEwsUserCalendarTool().execute({"date": "2026-10-30"})
    assert result.ok
    assert result.output_data["source"] == "outlook_ews_user"
    assert result.output_data["count"] == 0


def test_read_does_not_ask_for_confirmation() -> None:
    assert needs_confirmation("outlook.ews_user_calendar") is False
    assert needs_confirmation("outlook.ews_user_search_mail") is False
    assert needs_confirmation("outlook.ews_user_fetch_message") is False
    assert needs_confirmation("outlook.ews_user_create_event") is True


CREATED = _envelope(
    """
    <m:CreateItemResponse><m:ResponseMessages>
      <m:CreateItemResponseMessage ResponseClass="Success">
        <m:ResponseCode>NoError</m:ResponseCode>
        <m:Items><t:CalendarItem><t:ItemId Id="id-1" ChangeKey="ck-1"/></t:CalendarItem></m:Items>
      </m:CreateItemResponseMessage>
    </m:ResponseMessages></m:CreateItemResponse>
    """
)

MAIL_LIST = _envelope(
    """
    <m:FindItemResponse><m:ResponseMessages>
      <m:FindItemResponseMessage ResponseClass="Success">
        <m:ResponseCode>NoError</m:ResponseCode>
        <m:RootFolder><t:Items>
          <t:Message>
            <t:ItemId Id="mail-1" ChangeKey="mck-1"/>
            <t:Subject>Опрос</t:Subject>
            <t:DateTimeReceived>2026-10-30T10:49:51Z</t:DateTimeReceived>
            <t:IsRead>false</t:IsRead>
            <t:HasAttachments>false</t:HasAttachments>
          </t:Message>
        </t:Items></m:RootFolder>
      </m:FindItemResponseMessage>
    </m:ResponseMessages></m:FindItemResponse>
    """
)

MAIL_BODY = _envelope(
    """
    <m:GetItemResponse><m:ResponseMessages>
      <m:GetItemResponseMessage ResponseClass="Success">
        <m:ResponseCode>NoError</m:ResponseCode>
        <m:Items><t:Message>
          <t:ItemId Id="mail-1" ChangeKey="mck-1"/>
          <t:Subject>Опрос</t:Subject>
          <t:Body BodyType="Text">Текст письма</t:Body>
          <t:From><t:Mailbox><t:Name>Иванов</t:Name><t:EmailAddress>ivanov@turbo-don.ru</t:EmailAddress></t:Mailbox></t:From>
        </t:Message></m:Items>
      </m:GetItemResponseMessage>
    </m:ResponseMessages></m:GetItemResponse>
    """
)


def test_create_keeps_invites_off_until_asked() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return CREATED

    quiet = create_user_event(
        {"subject": "probe", "start": "2026-10-30T23:10:00", "attendees": ["a@turbo-don.ru"]},
        post=post,
    )
    assert quiet["send_invites"] is False
    assert "SendToNone" in seen[-1]
    assert "a@turbo-don.ru" in seen[-1]
    loud = create_user_event(
        {
            "subject": "probe",
            "start": "2026-10-30T23:10:00",
            "attendees": ["a@turbo-don.ru"],
            "send_invites": True,
        },
        post=post,
    )
    assert loud["send_invites"] is True
    assert "SendToAllAndSaveCopy" in seen[-1]


def test_entry_id_from_ews_converts_exchange_id() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return _envelope(
            """
            <m:ConvertIdResponse><m:ResponseMessages>
              <m:ConvertIdResponseMessage ResponseClass="Success">
                <m:ResponseCode>NoError</m:ResponseCode>
                <m:AlternateId Format="HexEntryId" Id="00000000ABCD1234" Mailbox="a@turbo-don.ru"/>
              </m:ConvertIdResponseMessage>
            </m:ResponseMessages></m:ConvertIdResponse>
            """
        )

    assert entry_id_from_ews("AAMkAGmail", mailbox="a@turbo-don.ru", post=post) == "00000000ABCD1234"
    assert "ConvertId" in seen[-1]
    assert "AAMkAGmail" in seen[-1]
    assert entry_id_from_ews("00000000ABCD1234", post=post) == "00000000ABCD1234"
    assert len(seen) == 1


def test_search_and_fetch_mail() -> None:
    def post(xml: str) -> str:
        if "FindItem" in xml:
            assert "опрос" in xml
            return MAIL_LIST
        return MAIL_BODY

    found = search_user_mail({"query": "опрос", "date": "2026-10-30"}, post=post)
    assert found["count"] == 1
    assert found["messages"][0]["subject"] == "Опрос"
    assert found["messages"][0]["received"] == "2026-10-30T13:49:51"
    assert found["messages"][0]["unread"] is True
    letter = fetch_user_message({"item_id": "mail-1"}, post=post)
    assert letter["from_email"] == "ivanov@turbo-don.ru"
    assert letter["from_name"] == "Иванов"
    assert letter["sender"] == "Иванов"
    assert letter["entry_id"] == "mail-1"
    assert letter["body"] == "Текст письма"


def test_search_all_reads_inbox_and_sent_once_each() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        if "FindItem" in xml:
            return MAIL_LIST
        return RESOLVE

    found = search_user_mail({"folder": "All", "date": "2026-10-30"}, post=post)
    assert any('Id="inbox"' in xml for xml in seen)
    assert any('Id="sentitems"' in xml for xml in seen)
    assert found["count"] == 1
    assert found["messages"][0]["entry_id"] == "mail-1"
    assert found["messages"][0]["direction"] == "inbox"


def test_search_all_keeps_sent_when_inbox_fills_the_page() -> None:
    def post(xml: str) -> str:
        item_id = "sent-1" if 'Id="sentitems"' in xml else "inbox-1"
        subject = "Исходящее" if item_id == "sent-1" else "Входящее"
        sent = "2026-08-14T08:00:00Z" if item_id == "sent-1" else "2026-11-02T08:00:00Z"
        return _envelope(
            f"""
            <m:FindItemResponse><m:ResponseMessages>
              <m:FindItemResponseMessage ResponseClass="Success">
                <m:ResponseCode>NoError</m:ResponseCode>
                <m:RootFolder><t:Items>
                  <t:Message>
                    <t:ItemId Id="{item_id}" ChangeKey="ck"/>
                    <t:Subject>{subject}</t:Subject>
                    <t:DateTimeReceived>{sent}</t:DateTimeReceived>
                    <t:DateTimeSent>{sent}</t:DateTimeSent>
                  </t:Message>
                </t:Items></m:RootFolder>
              </m:FindItemResponseMessage>
            </m:ResponseMessages></m:FindItemResponse>
            """
        )

    found = search_user_mail(
        {"folder": "All", "date_from": "2026-07-01", "date_to": "2026-11-30", "max_results": 1},
        post=post,
    )
    directions = {row["direction"] for row in found["messages"]}
    assert directions == {"inbox", "sent"}
    assert found["count"] == 2


def test_tab_calendar_uses_screen_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME", "a.komarkova")
    result = read_tab_calendars({"date": "2026-10-30"}, post=_post)
    event = result["events"][0]
    assert event["entry_id"] == "ews-1"
    assert event["required_attendees"] == "Петров; Сидоров"
    assert event["own_calendar"] is True
    assert event["start"] == "2026-10-30T08:15:00"


def test_weekly_recurrence_goes_into_the_request() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return CREATED

    create_user_event(
        {
            "subject": "probe",
            "start": "2026-10-30T10:00:00",
            "end": "2026-10-30T11:00:00",
            "recurrence": {"kind": "weekly"},
        },
        post=post,
    )
    assert "WeeklyRecurrence" in seen[0]
    assert "Friday" in seen[0]


def test_mark_read_uses_exchange_id() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        return _envelope(
            """
            <m:UpdateItemResponse><m:ResponseMessages>
              <m:UpdateItemResponseMessage ResponseClass="Success">
                <m:ResponseCode>NoError</m:ResponseCode>
              </m:UpdateItemResponseMessage>
            </m:ResponseMessages></m:UpdateItemResponse>
            """
        )

    result = mark_user_message(
        {"entry_id": "mail-1", "change_key": "mck-1", "unread": False},
        post=post,
    )
    assert result["unread"] is False
    assert "message:IsRead" in seen[0]
    assert ">true<" in seen[0]


def test_search_directory_returns_ambiguous_outlook_names() -> None:
    def post(xml: str) -> str:
        assert "ResolveNames" in xml
        assert "Ильч" in xml
        return _envelope(
            """
            <m:ResolveNamesResponse><m:ResponseMessages>
              <m:ResolveNamesResponseMessage ResponseClass="Warning">
                <m:ResponseCode>ErrorNameResolutionMultipleResults</m:ResponseCode>
                <m:ResolutionSet>
                  <t:Resolution><t:Mailbox>
                    <t:Name>Ильченко Екатерина Александровна</t:Name>
                    <t:EmailAddress>e.ilchenko@turbo-don.ru</t:EmailAddress>
                  </t:Mailbox></t:Resolution>
                  <t:Resolution><t:Mailbox>
                    <t:Name>Ильин Пётр</t:Name>
                    <t:EmailAddress>p.ilin@turbo-don.ru</t:EmailAddress>
                  </t:Mailbox></t:Resolution>
                </m:ResolutionSet>
              </m:ResolveNamesResponseMessage>
            </m:ResponseMessages></m:ResolveNamesResponse>
            """
        )

    found = search_directory("Ильч", post=post)
    assert [item["name"] for item in found] == [
        "Ильин Пётр",
        "Ильченко Екатерина Александровна",
    ]
    assert search_directory("И") == []


def test_hidden_calendar_folder_falls_back_to_availability(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME", "a.komarkova")

    def post(xml: str) -> str:
        if "ResolveNames" in xml:
            if "Амураль" in xml:
                return _envelope(
                    """
                    <m:ResolveNamesResponse><m:ResponseMessages>
                      <m:ResolveNamesResponseMessage ResponseClass="Success">
                        <m:ResponseCode>NoError</m:ResponseCode>
                        <m:ResolutionSet><t:Resolution><t:Mailbox>
                          <t:Name>gd</t:Name>
                          <t:EmailAddress>gd@turbo-don.ru</t:EmailAddress>
                        </t:Mailbox></t:Resolution></m:ResolutionSet>
                      </m:ResolveNamesResponseMessage>
                    </m:ResponseMessages></m:ResolveNamesResponse>
                    """
                )
            return RESOLVE
        if "GetUserAvailability" in xml:
            assert "gd@turbo-don.ru" in xml
            return _envelope(
                """
                <m:GetUserAvailabilityResponse><m:FreeBusyResponseArray>
                  <m:FreeBusyResponse>
                    <m:ResponseMessage ResponseClass="Success">
                      <m:ResponseCode>NoError</m:ResponseCode>
                    </m:ResponseMessage>
                    <m:FreeBusyView><t:CalendarEventArray>
                      <t:CalendarEvent>
                        <t:StartTime>2026-11-02T00:00:00</t:StartTime>
                        <t:EndTime>2026-11-03T00:00:00</t:EndTime>
                        <t:BusyType>Free</t:BusyType>
                      </t:CalendarEvent>
                      <t:CalendarEvent>
                        <t:StartTime>2026-11-03T08:30:00</t:StartTime>
                        <t:EndTime>2026-11-03T09:00:00</t:EndTime>
                        <t:BusyType>Tentative</t:BusyType>
                      </t:CalendarEvent>
                    </t:CalendarEventArray></m:FreeBusyView>
                  </m:FreeBusyResponse>
                </m:FreeBusyResponseArray></m:GetUserAvailabilityResponse>
                """
            )
        return _envelope(
            """
            <m:FindItemResponse><m:ResponseMessages>
              <m:FindItemResponseMessage ResponseClass="Error">
                <m:MessageText>Не удается найти указанную папку в хранилище.</m:MessageText>
                <m:ResponseCode>ErrorFolderNotFound</m:ResponseCode>
              </m:FindItemResponseMessage>
            </m:ResponseMessages></m:FindItemResponse>
            """
        )

    result = read_tab_calendars(
        {"date": "2026-11-03", "calendar_owners": ["Амураль Игорь Борисович"]},
        post=post,
    )
    assert result["calendars"] == [{"person": "Амураль Игорь Борисович", "count": 1}]
    assert result["events"][0]["subject"] == "Под вопросом"
    assert result["events"][0]["start"] == "2026-11-03T08:30:00"
    assert result["events"][0]["end"] == "2026-11-03T09:00:00"
    assert result["events"][0]["calendar_owner"] == "Амураль Игорь Борисович"


def test_office_sspi_target_names_the_domain_account() -> None:
    prefix = "MicrosoftOffice15_Data:SSPI:"
    assert _sspi_user_from_target("MicrosoftOffice15_Data:SSPI:contoso\\user", prefix) == "contoso\\user"
    assert _sspi_user_from_target("MicrosoftOffice15_Data:live:cid=1", prefix) == ""


def _meeting_item(
    *,
    item_id: str = "occ-1",
    change_key: str = "ck-1",
    item_type: str = "Single",
    state: str = "1",
    uid: str = "uid-series",
    start: str = "2026-11-27T08:00:00Z",
    subject: str = "Рассмотрение концепции",
    organizer_name: str = "Лапина Арина",
    organizer_email: str = "lapina@turbo-don.ru",
) -> str:
    return (
        f'<t:CalendarItem><t:ItemId Id="{item_id}" ChangeKey="{change_key}"/>'
        f"<t:Subject>{subject}</t:Subject><t:Start>{start}</t:Start>"
        f"<t:CalendarItemType>{item_type}</t:CalendarItemType>"
        f"<t:AppointmentState>{state}</t:AppointmentState><t:UID>{uid}</t:UID>"
        "<t:Organizer><t:Mailbox>"
        f"<t:Name>{organizer_name}</t:Name>"
        f"<t:EmailAddress>{organizer_email}</t:EmailAddress>"
        "</t:Mailbox></t:Organizer></t:CalendarItem>"
    )


def _get_meeting(**kwargs: str) -> str:
    return _envelope(
        "<m:GetItemResponse><m:ResponseMessages>"
        '<m:GetItemResponseMessage ResponseClass="Success">'
        "<m:ResponseCode>NoError</m:ResponseCode><m:Items>"
        f"{_meeting_item(**kwargs)}</m:Items>"
        "</m:GetItemResponseMessage></m:ResponseMessages></m:GetItemResponse>"
    )


UPDATED = _envelope(
    """
    <m:UpdateItemResponse><m:ResponseMessages>
      <m:UpdateItemResponseMessage ResponseClass="Success">
        <m:ResponseCode>NoError</m:ResponseCode>
        <m:Items><t:CalendarItem><t:ItemId Id="saved-1" ChangeKey="ck-2"/></t:CalendarItem></m:Items>
      </m:UpdateItemResponseMessage>
    </m:ResponseMessages></m:UpdateItemResponse>
    """
)


def _edit_payload() -> dict:
    return {
        "item_id": "occ-1",
        "subject": "Рассмотрение концепции цифровизации КБ",
        "start": "2026-11-27T11:00:00",
        "end": "2026-11-27T12:00:00",
        "location": "кабинет зам директора",
        "body": "Участники",
        "attendees": ["petr.mitrovic@yandex.ru"],
        "send_invites": True,
    }


def test_update_single_meeting_keeps_timezone_and_sends_wall_time() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        if "<m:GetItem>" in xml:
            return _get_meeting()
        return UPDATED

    result = update_user_event(_edit_payload(), post=post)
    assert result["updated"] is True
    update = seen[-1]
    assert "Russian Standard Time" in update
    assert "<t:Start>2026-11-27T11:00:00</t:Start>" in update
    assert "<t:End>2026-11-27T12:00:00</t:End>" in update
    assert "+03:00" not in update
    assert "RequiredAttendees" in update
    assert 'Id="occ-1"' in update


def test_update_occurrence_writes_attendees_on_the_series() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        if "RecurringMasterItemId" in xml:
            return _get_meeting(item_id="master-1", change_key="mck-1", item_type="RecurringMaster")
        if "<m:GetItem>" in xml:
            return _get_meeting(item_type="Occurrence")
        return UPDATED

    update_user_event(_edit_payload(), post=post)
    updates = [xml for xml in seen if "<m:UpdateItem " in xml]
    assert len(updates) == 2
    occurrence = next(xml for xml in updates if 'Id="occ-1"' in xml)
    master = next(xml for xml in updates if 'Id="master-1"' in xml)
    assert "calendar:Start" in occurrence
    assert "RequiredAttendees" not in occurrence
    assert "RequiredAttendees" in master
    assert "calendar:Start" not in master
    assert "petr.mitrovic@yandex.ru" in master


def test_update_received_copy_targets_the_organizer_meeting() -> None:
    seen: list[str] = []

    def post(xml: str) -> str:
        seen.append(xml)
        if "<m:FindItem" in xml:
            return _envelope(
                "<m:FindItemResponse><m:ResponseMessages>"
                '<m:FindItemResponseMessage ResponseClass="Success">'
                "<m:ResponseCode>NoError</m:ResponseCode><m:RootFolder><t:Items>"
                f"{_meeting_item(item_id='org-1', change_key='ock-1', state='1')}"
                "</t:Items></m:RootFolder></m:FindItemResponseMessage>"
                "</m:ResponseMessages></m:FindItemResponse>"
            )
        if "<m:GetItem>" in xml:
            return _get_meeting(item_id="copy-1", state="3")
        return UPDATED

    payload = _edit_payload()
    payload["item_id"] = "copy-1"
    update_user_event(payload, post=post)
    update = next(xml for xml in seen if "<m:UpdateItem " in xml)
    assert 'Id="org-1"' in update
    assert 'Id="copy-1"' not in update
    assert "lapina@turbo-don.ru" in next(xml for xml in seen if "<m:FindItem" in xml)


def test_update_error_names_the_rejected_property() -> None:
    def post(xml: str) -> str:
        if "<m:GetItem>" in xml:
            return _get_meeting()
        return _envelope(
            """
            <m:UpdateItemResponse><m:ResponseMessages>
              <m:UpdateItemResponseMessage ResponseClass="Error">
                <m:MessageText>Операция Set недоступна для свойства.</m:MessageText>
                <m:ResponseCode>ErrorInvalidPropertySet</m:ResponseCode>
                <m:MessageXml><t:FieldURI FieldURI="calendar:RequiredAttendees"/></m:MessageXml>
              </m:UpdateItemResponseMessage>
            </m:ResponseMessages></m:UpdateItemResponse>
            """
        )

    with pytest.raises(OutlookEwsUserError, match=r"calendar:RequiredAttendees"):
        update_user_event(_edit_payload(), post=post)


def test_com_tools_stay_registered_as_classes() -> None:
    assert OutlookReadCalendarComTool.__name__
    assert OutlookSearchMailComTool.__name__
    assert OutlookEwsUserSearchMailTool().definition.name == "outlook.ews_user_search_mail"
    assert OutlookEwsUserCreateEventTool().definition.requires_human_approval is True
