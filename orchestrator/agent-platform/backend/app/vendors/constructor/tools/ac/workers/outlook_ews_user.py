"""Календарь Exchange по EWS от имени текущего Windows-пользователя.

Запрос идёт на /EWS/Exchange.asmx с билетом сессии (Negotiate/NTLM).
Outlook и COM не используются.
"""

from __future__ import annotations

import base64
import ctypes
import html
import os
import re
import tempfile
from ctypes import wintypes
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree

from app.vendors.constructor.tools.ac.workers.outlook_signature import SIGNATURE_MEETING, append_outlook_signature

EWS_HOST = "mail.turbo-don.ru"
EWS_PATH = "/EWS/Exchange.asmx"
COMPANY_CALENDAR = "calendar@turbo-don.ru"
MOSCOW = timezone(timedelta(hours=3))
_TIME_ZONE_HEADER = (
    "<t:TimeZoneContext>"
    '<t:TimeZoneDefinition Id="Russian Standard Time"/>'
    "</t:TimeZoneContext>"
)
# Копия входящего приглашения: участникам Exchange запрещает Set темы, времени и состава.
_APPOINTMENT_RECEIVED = 2
_SERIES_OCCURRENCE = frozenset({"Occurrence", "Exception"})
_MEETING_META_FIELDS = (
    '<t:FieldURI FieldURI="item:Subject"/>'
    '<t:FieldURI FieldURI="calendar:Start"/>'
    '<t:FieldURI FieldURI="calendar:Organizer"/>'
    '<t:FieldURI FieldURI="calendar:CalendarItemType"/>'
    '<t:FieldURI FieldURI="calendar:AppointmentState"/>'
    '<t:FieldURI FieldURI="calendar:UID"/>'
)
MAX_RANGE_DAYS = 62
DEFAULT_MAX_RESULTS = 100
MAX_RESULTS = 200

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
TYPES = "http://schemas.microsoft.com/exchange/services/2006/types"
MESSAGES = "http://schemas.microsoft.com/exchange/services/2006/messages"

_MEETINGS_ALIASES = frozenset(
    {
        "совещания",
        "календарь совещания",
        "календарь совещаний",
        "company",
        "calendar",
        COMPANY_CALENDAR.casefold(),
    }
)

WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY = 4
WINHTTP_FLAG_SECURE = 0x00800000
WINHTTP_QUERY_STATUS_CODE = 19
WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
WINHTTP_OPTION_RESOLVE_TIMEOUT = 2
WINHTTP_OPTION_CONNECT_TIMEOUT = 3
WINHTTP_OPTION_SEND_TIMEOUT = 5
WINHTTP_OPTION_RECEIVE_TIMEOUT = 6
WINHTTP_OPTION_AUTOLOGON_POLICY = 77
WINHTTP_AUTOLOGON_SECURITY_LEVEL_LOW = 1
WINHTTP_OPTION_DECOMPRESSION = 118
WINHTTP_DECOMPRESSION_FLAG_ALL = 3
WINHTTP_AUTH_TARGET_SERVER = 0
WINHTTP_AUTH_SCHEME_NTLM = 0x00000002
WINHTTP_AUTH_SCHEME_NEGOTIATE = 0x00000010
ERROR_WINHTTP_RESEND_REQUEST = 12032

_WINHTTP: Any = None


class OutlookEwsUserError(RuntimeError):
    pass


def create_user_event(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Создать встречу в календаре текущего пользователя. Без участников приглашения не уходят."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    subject = " ".join(str(raw.get("subject") or "").split())
    if not subject:
        raise OutlookEwsUserError("Не указана тема встречи (subject)")
    start_at = _parse_moment(raw.get("start"), "начало встречи")
    if str(raw.get("end") or "").strip():
        end_at = _parse_moment(raw.get("end"), "окончание встречи")
    else:
        minutes = _clamp_int(raw.get("duration_minutes"), 60, 5, 24 * 60)
        end_at = start_at + timedelta(minutes=minutes)
    if end_at <= start_at:
        raise OutlookEwsUserError("Окончание встречи раньше начала")
    start_at, end_at, recurrence_xml = _schedule(raw, start_at, end_at)
    mailbox = _calendar_mailbox(
        raw.get("mailbox") or raw.get("folder") or raw.get("calendar") or raw.get("organizer"),
        sender,
    )
    attendees = _attendee_mailboxes(raw.get("attendees"), sender)
    send_invites = _truthy(raw.get("send_invites")) and bool(attendees)
    send_mode = "SendToAllAndSaveCopy" if send_invites else "SendToNone"
    location = " ".join(str(raw.get("location") or "").split())
    body = append_outlook_signature(str(raw.get("body") or "").strip(), SIGNATURE_MEETING)
    folder = "<t:DistinguishedFolderId Id=\"calendar\"/>"
    if mailbox:
        folder = (
            "<t:DistinguishedFolderId Id=\"calendar\">"
            f"<t:Mailbox><t:EmailAddress>{html.escape(mailbox)}</t:EmailAddress></t:Mailbox>"
            "</t:DistinguishedFolderId>"
        )
    people = ""
    if attendees:
        people = "<t:RequiredAttendees>" + "".join(
            "<t:Attendee><t:Mailbox>"
            f"<t:Name>{html.escape(person['name'])}</t:Name>"
            f"<t:EmailAddress>{html.escape(person['email'])}</t:EmailAddress>"
            "</t:Mailbox></t:Attendee>"
            for person in attendees
        ) + "</t:RequiredAttendees>"
    root = _call(
        sender,
        f'<m:CreateItem SendMeetingInvitations="{send_mode}">'
        f"<m:SavedItemFolderId>{folder}</m:SavedItemFolderId>"
        "<m:Items><t:CalendarItem>"
        f"<t:Subject>{html.escape(subject)}</t:Subject>"
        f"<t:Body BodyType=\"Text\">{html.escape(body)}</t:Body>"
        f"<t:Start>{_ews_stamp(start_at)}</t:Start>"
        f"<t:End>{_ews_stamp(end_at)}</t:End>"
        + (f"<t:Location>{html.escape(location)}</t:Location>" if location else "")
        + people
        + recurrence_xml
        + "<t:LegacyFreeBusyStatus>Busy</t:LegacyFreeBusyStatus>"
        "<t:ReminderIsSet>true</t:ReminderIsSet>"
        "<t:ReminderMinutesBeforeStart>15</t:ReminderMinutesBeforeStart>"
        "</t:CalendarItem></m:Items></m:CreateItem>",
    )
    item_id, change_key = _item_ref(root)
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "created": True,
        "item_id": item_id,
        "entry_id": item_id,
        "change_key": change_key,
        "subject": subject,
        "start": start_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "end": end_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "calendar": mailbox or "own",
        "send_invites": send_invites,
        "invites_sent": send_invites,
        "attendees": [person["email"] for person in attendees],
    }


def update_user_event(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Изменить встречу по item_id Exchange. Поля, которых нет во входе, не меняются.

    Календарь «Совещания» хранит копию приглашения, а сетка серии — одно вхождение.
    У таких элементов Exchange отвечает «Операция Set недоступна для свойства»:
    состав и повтор пишутся в серию организатора, время этого дня — во вхождение.
    """
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id встречи Exchange")
    instance: list[str] = []
    series: list[str] = []
    subject = raw.get("subject")
    if str(subject or "").strip():
        instance.append(_set_field("item:Subject", "Subject", " ".join(str(subject).split())))
    start_at = None
    end_at = None
    if str(raw.get("start") or "").strip():
        start_at = _parse_moment(raw.get("start"), "начало встречи")
    if str(raw.get("end") or "").strip():
        end_at = _parse_moment(raw.get("end"), "окончание встречи")
    recurrence_xml = ""
    if start_at and end_at:
        start_at, end_at, recurrence_xml = _schedule(raw, start_at, end_at)
    elif start_at or end_at:
        recurrence_xml = _recurrence_xml(*_recurrence_kind(raw), start_at or end_at)
    # Смещение в Start/End при правке Exchange читает как смену часового пояса, а он только для чтения.
    if start_at:
        instance.append(_set_field("calendar:Start", "Start", _ews_wall(start_at), escape=False))
    if end_at:
        instance.append(_set_field("calendar:End", "End", _ews_wall(end_at), escape=False))
    if recurrence_xml:
        series.append(
            "<t:SetItemField><t:FieldURI FieldURI=\"calendar:Recurrence\"/>"
            f"<t:CalendarItem>{recurrence_xml}</t:CalendarItem></t:SetItemField>"
        )
    if "location" in raw:
        instance.append(_set_field("calendar:Location", "Location", " ".join(str(raw.get("location") or "").split())))
    if "body" in raw:
        text = append_outlook_signature(str(raw.get("body") or "").strip(), SIGNATURE_MEETING)
        instance.append(
            "<t:SetItemField><t:FieldURI FieldURI=\"item:Body\"/>"
            f"<t:CalendarItem><t:Body BodyType=\"Text\">{html.escape(text)}</t:Body></t:CalendarItem>"
            "</t:SetItemField>"
        )
    if "attendees" in raw:
        series.append(_attendees_change(_attendee_mailboxes(raw.get("attendees"), sender)))
    if not instance and not series:
        raise OutlookEwsUserError("Нечего менять: передайте subject, start, end, location или body")
    if start_at and end_at and end_at <= start_at:
        raise OutlookEwsUserError("Окончание встречи раньше начала")
    meta = _writable_meeting(sender, item_id)
    send_mode = "SendToAllAndSaveCopy" if _truthy(raw.get("send_invites")) else "SendToNone"
    saved_id, saved_key = _save_meeting_changes(sender, meta, instance, series, send_mode)
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "updated": True,
        "item_id": saved_id,
        "change_key": saved_key,
    }


def delete_user_event(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Убрать встречу из календаря. По умолчанию она уходит в удалённые, без писем участникам."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id встречи Exchange")
    change_key = _ensure_change_key(sender, item_id, str(raw.get("change_key") or ""))
    delete_type = "HardDelete" if _truthy(raw.get("hard_delete")) else "MoveToDeletedItems"
    send_mode = "SendToAllAndSaveCopy" if _truthy(raw.get("send_cancellation")) else "SendToNone"
    _call(
        sender,
        f'<m:DeleteItem DeleteType="{delete_type}" SendMeetingCancellations="{send_mode}">'
        f"<m:ItemIds>{_item_id_xml(item_id, change_key)}</m:ItemIds></m:DeleteItem>",
    )
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "deleted": True,
        "item_id": item_id,
        "delete_type": delete_type,
    }


def search_user_mail(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Найти письма в ящике текущего пользователя. query — подстрока темы.

    Папка all читает входящие и отправленные. Ответ содержит и поля Exchange,
    и поля, которые уже ждёт вкладка: entry_id, sender, datetime, direction.
    """
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    max_results = _clamp_int(raw.get("max_results"), 20, 1, MAX_RESULTS)
    query = " ".join(str(raw.get("query") or "").split())
    start_at, end_at = _mail_window(raw)
    mailbox = _mail_mailbox(raw.get("mailbox") or raw.get("owner_fio"), sender)
    folders = _mail_folders(raw.get("folder"))
    messages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for folder, direction in folders:
        for item in _find_mail_items(sender, folder, mailbox, query, start_at, end_at, max_results):
            row = _mail_for_tab(_mail_row(item), folder=folder, direction=direction)
            item_id = str(row.get("item_id") or "")
            if item_id and item_id in seen:
                continue
            if item_id:
                seen.add(item_id)
            messages.append(row)
    messages.sort(key=lambda row: str(row.get("datetime") or ""), reverse=True)
    identity = _identity(sender)
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "folder": folders[0][0] if len(folders) == 1 else "all",
        "count": len(messages),
        "messages": messages,
        "mailbox": mailbox or identity.get("email") or "",
        "profile_mailbox": identity.get("email") or "",
        "mailbox_access": "ews",
        "warning": "",
        "offline": False,
        "range_start": start_at.strftime("%Y-%m-%dT%H:%M:%S") if start_at else "",
        "range_end": end_at.strftime("%Y-%m-%dT%H:%M:%S") if end_at else "",
    }


def fetch_user_message(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Прочитать письмо по item_id Exchange: тема, отправитель, текст."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id письма Exchange")
    change_key = str(raw.get("change_key") or "").strip()
    root = _call(
        sender,
        "<m:GetItem><m:ItemShape><t:BaseShape>Default</t:BaseShape>"
        "<t:AdditionalProperties>"
        '<t:FieldURI FieldURI="item:Body"/>'
        '<t:FieldURI FieldURI="item:TextBody"/>'
        '<t:FieldURI FieldURI="item:HasAttachments"/>'
        "</t:AdditionalProperties></m:ItemShape>"
        f"<m:ItemIds>{_item_id_xml(item_id, change_key)}</m:ItemIds></m:GetItem>",
    )
    items = _item_elements(root)
    item = items[0] if items else None
    if item is None:
        raise OutlookEwsUserError("Exchange не вернул письмо")
    row = _mail_row(item)
    text_node = item.find(_tag(TYPES, "TextBody"))
    html_node = item.find(_tag(TYPES, "Body"))
    plain = (text_node.text or "") if text_node is not None else ""
    markup = (html_node.text or "") if html_node is not None else ""
    if plain.strip():
        body = plain.strip()
        body_type = "Text"
    else:
        body = _html_to_text(markup)
        body_type = (html_node.get("BodyType") if html_node is not None else "") or ""
    if len(body) > 50000:
        body = body[:50000]
        row["body_truncated"] = True
    row["body"] = body
    row["body_type"] = body_type
    row["body_preview"] = " ".join(body.split())[:500]
    sender_box = item.find(_tag(TYPES, "From"))
    if sender_box is None:
        sender_box = item.find(_tag(TYPES, "Sender"))
    mailbox = _mailbox_of(sender_box)
    if mailbox["name"]:
        row["from_name"] = mailbox["name"]
    if mailbox["email"]:
        row["from_email"] = mailbox["email"]
    row["attachments"] = _file_attachments(item)
    row["attachment_names"] = [item_row["file_name"] for item_row in row["attachments"]]
    row["sender"] = row.get("from_name") or ""
    row["sender_email"] = row.get("from_email") or ""
    row["entry_id"] = row.get("item_id") or ""
    row["source"] = "outlook_ews_user"
    row["ok"] = True
    return row


def read_user_calendar(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Прочитать свой календарь или календарь, который этот пользователь может открыть."""
    raw = input_data if isinstance(input_data, dict) else {}
    start_at, end_at = _date_window(raw)
    max_results = _clamp_int(raw.get("max_results"), DEFAULT_MAX_RESULTS, 1, MAX_RESULTS)
    sender = post or post_ews
    people = _people_names(raw)
    folder_hint = raw.get("mailbox") or raw.get("folder") or raw.get("calendar")
    if people and not str(folder_hint or "").strip():
        folder_hint = "Совещания"
    mailbox = _calendar_mailbox(folder_hint, sender)
    identity = _identity(sender)
    scanned = _find_events(sender, mailbox, start_at, end_at, max_results)
    for event in scanned:
        event["entry_id"] = event.get("item_id") or ""
        event["own_calendar"] = not bool(mailbox)
        event["calendar_owner"] = mailbox or identity.get("name") or identity.get("email") or ""
    events = _filter_events_by_people(scanned, people) if people else scanned
    calendar = mailbox or identity.get("email") or "own"
    free_slots = _compute_free_slots(events, start_at, end_at)
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "account": _windows_account(),
        "mailbox": identity.get("email") or "",
        "display_name": identity.get("name") or "",
        "calendar": calendar,
        "folder": str(folder_hint or "").strip() or calendar,
        "range_start": start_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "range_end": end_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(events),
        "scanned_count": len(scanned),
        "events": events,
        "free_slots": free_slots,
        "calendars": [
            {
                "label": calendar,
                "status": "ok",
                "count": len(events),
            }
        ],
    }


def _windows_account() -> str:
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    user = (os.environ.get("USERNAME") or "").strip()
    if domain and user:
        return f"{domain}\\{user}"
    return user or domain


def _calendar_mailbox(value: Any, post: Callable[[str], str]) -> str:
    """Пусто — свой календарь. «Совещания» — общий ящик. Иначе SMTP или имя из адресной книги."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if text.casefold() in _MEETINGS_ALIASES:
        return COMPANY_CALENDAR
    if "@" in text:
        return text
    found = _resolve(post, text)
    email = found.get("email") or ""
    if not email:
        raise OutlookEwsUserError(f"В адресной книге нет ящика для «{text}»")
    return email


def _identity(post: Callable[[str], str]) -> dict[str, str]:
    user = (os.environ.get("USERNAME") or "").strip()
    if not user:
        return {}
    try:
        return _resolve(post, user)
    except OutlookEwsUserError:
        return {}


def _resolve(post: Callable[[str], str], query: str) -> dict[str, str]:
    people = [item for item in _resolve_people(post, query) if item["email"]]
    if not people:
        return {}
    wanted = query.casefold()
    for person in people:
        local = person["email"].split("@", 1)[0].casefold()
        if local == wanted or person["name"].casefold() == wanted:
            return person
    return people[0]


def search_directory(
    query: str,
    *,
    limit: int = 20,
    post: Callable[[str], str] | None = None,
) -> list[dict[str, str]]:
    """Люди из адресной книги Exchange (GAL), не из справочника 1С."""
    text = " ".join(str(query or "").split())
    if len(text) < 2:
        return []
    sender = post or post_ews
    people = _resolve_people(sender, text, allow_ambiguous=True)
    unique: list[dict[str, str]] = []
    seen: set[str] = set()
    for person in people:
        name = person["name"] or person["email"]
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        unique.append({"name": name, "email": person["email"]})
        if len(unique) >= max(1, limit):
            break
    unique.sort(key=lambda item: item["name"].casefold())
    return unique


def _resolve_people(
    post: Callable[[str], str],
    query: str,
    *,
    allow_ambiguous: bool = False,
) -> list[dict[str, str]]:
    xml = _envelope(
        "<m:ResolveNames ReturnFullContactData=\"false\" SearchScope=\"ActiveDirectory\">"
        f"<m:UnresolvedEntry>{html.escape(query)}</m:UnresolvedEntry>"
        "</m:ResolveNames>"
    )
    root = _parse(post(xml))
    code = _response_code(root)
    if code == "ErrorNameResolutionNoResults":
        return []
    if code == "ErrorNameResolutionMultipleResults" and not allow_ambiguous:
        _raise_response_code(root)
    elif code not in {"", "NoError", "ErrorNameResolutionMultipleResults"}:
        _raise_response_code(root)
    people: list[dict[str, str]] = []
    for node in root.iter(_tag(TYPES, "Resolution")):
        email = _nested_text(node, "EmailAddress")
        name = _nested_text(node, "Name")
        if email or name:
            people.append({"email": email, "name": name})
    return people


def _response_code(root: ElementTree.Element) -> str:
    fault = root.find(f".//{_tag(SOAP, 'Fault')}")
    if fault is not None:
        _raise_response_code(root)
    for node in root.iter(_tag(MESSAGES, "ResponseCode")):
        code = (node.text or "").strip()
        if code:
            return code
    return ""


def _find_events(
    post: Callable[[str], str],
    mailbox: str,
    start_at: datetime,
    end_at: datetime,
    max_results: int,
) -> list[dict[str, Any]]:
    folder = "<t:DistinguishedFolderId Id=\"calendar\"/>"
    if mailbox:
        folder = (
            "<t:DistinguishedFolderId Id=\"calendar\">"
            f"<t:Mailbox><t:EmailAddress>{html.escape(mailbox)}</t:EmailAddress></t:Mailbox>"
            "</t:DistinguishedFolderId>"
        )
    body = (
        "<m:FindItem Traversal=\"Shallow\">"
        "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>"
        "<t:FieldURI FieldURI=\"item:Subject\"/>"
        "<t:FieldURI FieldURI=\"calendar:Start\"/>"
        "<t:FieldURI FieldURI=\"calendar:End\"/>"
        "<t:FieldURI FieldURI=\"calendar:Location\"/>"
        "<t:FieldURI FieldURI=\"calendar:IsAllDayEvent\"/>"
        "<t:FieldURI FieldURI=\"calendar:IsCancelled\"/>"
        "<t:FieldURI FieldURI=\"calendar:Organizer\"/>"
        "<t:FieldURI FieldURI=\"item:DisplayTo\"/>"
        "<t:FieldURI FieldURI=\"item:DisplayCc\"/>"
        "</t:AdditionalProperties></m:ItemShape>"
        f"<m:CalendarView MaxEntriesReturned=\"{max_results}\" "
        f"StartDate=\"{_ews_stamp(start_at)}\" EndDate=\"{_ews_stamp(end_at)}\"/>"
        f"<m:ParentFolderIds>{folder}</m:ParentFolderIds>"
        "</m:FindItem>"
    )
    root = _parse(post(_envelope(body)))
    _raise_response_code(root)
    events = [_event_row(item) for item in root.iter(_tag(TYPES, "CalendarItem"))]
    events.sort(key=lambda row: str(row.get("start") or ""))
    return events[:max_results]


def _event_row(item: ElementTree.Element) -> dict[str, Any]:
    item_id = item.find(_tag(TYPES, "ItemId"))
    organizer = item.find(_tag(TYPES, "Organizer"))
    return {
        "item_id": item_id.get("Id", "") if item_id is not None else "",
        "change_key": item_id.get("ChangeKey", "") if item_id is not None else "",
        "subject": _nested_text(item, "Subject"),
        "start": _local_stamp(_nested_text(item, "Start")),
        "end": _local_stamp(_nested_text(item, "End")),
        "location": _nested_text(item, "Location"),
        "all_day": _nested_text(item, "IsAllDayEvent").casefold() == "true",
        "cancelled": _nested_text(item, "IsCancelled").casefold() == "true",
        "organizer": _nested_text(organizer, "Name"),
        "required_attendees": _people_list(_nested_text(item, "DisplayTo")),
        "optional_attendees": _people_list(_nested_text(item, "DisplayCc")),
    }


def _people_list(value: str) -> list[str]:
    return [part.strip() for part in value.split(";") if part.strip()]


def _call(post: Callable[[str], str], body: str, *, header: str = "") -> ElementTree.Element:
    root = _parse(post(_envelope(body, header=header)))
    _raise_response_code(root)
    return root


def _item_ref(root: ElementTree.Element) -> tuple[str, str]:
    node = root.find(".//" + _tag(TYPES, "ItemId"))
    if node is None:
        raise OutlookEwsUserError("Exchange не вернул идентификатор элемента")
    return node.get("Id") or "", node.get("ChangeKey") or ""


def _is_outlook_entry_id(value: str) -> bool:
    """EntryID Outlook — длинная hex-строка. Идентификатор Exchange такой не бывает."""
    text = (value or "").strip()
    return len(text) >= 16 and re.fullmatch(r"[0-9A-Fa-f]+", text) is not None


def entry_id_from_ews(
    item_id: str,
    *,
    mailbox: str = "",
    post: Callable[[str], str] | None = None,
) -> str:
    """Перевести ItemId Exchange в EntryID, который Outlook открывает через COM."""
    text = (item_id or "").strip()
    if not text:
        raise OutlookEwsUserError("Нужен идентификатор письма Exchange")
    if _is_outlook_entry_id(text):
        return text
    sender = post or post_ews
    box = mailbox.strip() or (_identity(sender).get("email") or "")
    if "@" not in box:
        raise OutlookEwsUserError("Не удалось определить ящик, чтобы открыть письмо в Outlook")
    root = _call(
        sender,
        '<m:ConvertId DestinationFormat="HexEntryId">'
        "<m:SourceIds>"
        f'<t:AlternateId Format="EwsId" Id="{html.escape(text, quote=True)}" '
        f'Mailbox="{html.escape(box, quote=True)}"/>'
        "</m:SourceIds></m:ConvertId>",
    )
    for node in root.iter(_tag(MESSAGES, "AlternateId")):
        entry_id = (node.get("Id") or "").strip()
        if entry_id:
            return entry_id
    raise OutlookEwsUserError("Exchange не вернул идентификатор письма для Outlook")


def _item_id_xml(item_id: str, change_key: str = "") -> str:
    key = f' ChangeKey="{html.escape(change_key, quote=True)}"' if change_key else ""
    return f'<t:ItemId Id="{html.escape(item_id, quote=True)}"{key}/>'


def _ensure_change_key(post: Callable[[str], str], item_id: str, change_key: str) -> str:
    if change_key.strip():
        return change_key.strip()
    root = _call(
        post,
        "<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape></m:ItemShape>"
        f"<m:ItemIds>{_item_id_xml(item_id)}</m:ItemIds></m:GetItem>",
    )
    _, key = _item_ref(root)
    if not key:
        raise OutlookEwsUserError("Exchange не вернул ChangeKey элемента")
    return key


def _writable_meeting(post: Callable[[str], str], item_id: str) -> dict[str, Any]:
    """Встреча, которой организатор вправе менять свойства. Копия участника сюда не годится."""
    meta = _meeting_meta(post, item_id)
    if not (meta["state"] & _APPOINTMENT_RECEIVED):
        return meta
    name = meta["organizer_name"] or meta["organizer_email"] or "не указан"
    email = meta["organizer_email"]
    if not email and meta["organizer_name"]:
        email = _resolve(post, meta["organizer_name"]).get("email") or ""
    if not email:
        raise OutlookEwsUserError(
            "Это копия совещания в календаре участника. Организатор не указан, изменить её нельзя."
        )
    try:
        found = _find_organizer_meeting(post, email, meta)
    except OutlookEwsUserError as exc:
        raise OutlookEwsUserError(
            f"Это копия в календаре участника. Организатор — {name}. {exc}"
        ) from exc
    if not found:
        raise OutlookEwsUserError(
            f"Это копия в календаре участника. Изменить совещание может организатор ({name})."
        )
    return found


def _meeting_meta(post: Callable[[str], str], item_id: str) -> dict[str, Any]:
    root = _call(
        post,
        "<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape>"
        f"<t:AdditionalProperties>{_MEETING_META_FIELDS}</t:AdditionalProperties>"
        f"</m:ItemShape><m:ItemIds>{_item_id_xml(item_id)}</m:ItemIds></m:GetItem>",
    )
    item = next(root.iter(_tag(TYPES, "CalendarItem")), None)
    if item is None:
        raise OutlookEwsUserError("Exchange не вернул встречу")
    return _meta_from_calendar_item(item, item_id)


def _meta_from_calendar_item(item: ElementTree.Element, fallback_id: str) -> dict[str, Any]:
    node = item.find(_tag(TYPES, "ItemId"))
    state_text = _nested_text(item, "AppointmentState")
    try:
        state = int(state_text) if state_text else 0
    except ValueError:
        state = 0
    organizer = _mailbox_of(item.find(_tag(TYPES, "Organizer")))
    return {
        "item_id": (node.get("Id") if node is not None else "") or fallback_id,
        "change_key": node.get("ChangeKey", "") if node is not None else "",
        "type": _nested_text(item, "CalendarItemType") or "Single",
        "state": state,
        "uid": _nested_text(item, "UID"),
        "start": _nested_text(item, "Start"),
        "subject": _nested_text(item, "Subject"),
        "organizer_name": organizer["name"],
        "organizer_email": organizer["email"],
    }


def _find_organizer_meeting(
    post: Callable[[str], str],
    email: str,
    meta: dict[str, Any],
) -> dict[str, Any] | None:
    start_text = _local_stamp(meta["start"])
    day = _parse_day(start_text[:10]) if len(start_text) >= 10 else None
    if day is None:
        return None
    start_at = datetime(day.year, day.month, day.day, tzinfo=MOSCOW)
    end_at = start_at + timedelta(days=1)
    folder = (
        '<t:DistinguishedFolderId Id="calendar">'
        f"<t:Mailbox><t:EmailAddress>{html.escape(email)}</t:EmailAddress></t:Mailbox>"
        "</t:DistinguishedFolderId>"
    )
    root = _call(
        post,
        '<m:FindItem Traversal="Shallow">'
        "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape>"
        f"<t:AdditionalProperties>{_MEETING_META_FIELDS}</t:AdditionalProperties></m:ItemShape>"
        f'<m:CalendarView MaxEntriesReturned="50" StartDate="{_ews_stamp(start_at)}" '
        f'EndDate="{_ews_stamp(end_at)}"/>'
        f"<m:ParentFolderIds>{folder}</m:ParentFolderIds></m:FindItem>",
    )
    uid = str(meta.get("uid") or "").casefold()
    subject = str(meta.get("subject") or "").casefold()
    own = [
        row
        for row in (_meta_from_calendar_item(item, "") for item in root.iter(_tag(TYPES, "CalendarItem")))
        if row["item_id"] and not (row["state"] & _APPOINTMENT_RECEIVED)
    ]
    if uid:
        same = [row for row in own if row["uid"].casefold() == uid]
        if start_text and len(same) > 1:
            timed = [row for row in same if _local_stamp(row["start"]) == start_text]
            if timed:
                same = timed
        if same:
            return same[0]
    if subject and start_text:
        for row in own:
            if row["subject"].casefold() == subject and _local_stamp(row["start"]) == start_text:
                return row
    return None


def _master_ref(post: Callable[[str], str], occurrence_id: str) -> tuple[str, str]:
    root = _call(
        post,
        "<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape></m:ItemShape>"
        "<m:ItemIds>"
        f'<t:RecurringMasterItemId OccurrenceId="{html.escape(occurrence_id, quote=True)}"/>'
        "</m:ItemIds></m:GetItem>",
    )
    master_id, change_key = _item_ref(root)
    if not master_id or not change_key:
        raise OutlookEwsUserError("Exchange не вернул серию совещания")
    return master_id, change_key


def _save_meeting_changes(
    post: Callable[[str], str],
    meta: dict[str, Any],
    instance: list[str],
    series: list[str],
    send_mode: str,
) -> tuple[str, str]:
    item_id = str(meta["item_id"])
    change_key = str(meta.get("change_key") or "")
    if not change_key:
        change_key = _ensure_change_key(post, item_id, "")
    # Участников и правило повтора нельзя записать во вхождение: только в саму серию.
    if meta.get("type") in _SERIES_OCCURRENCE:
        saved_id, saved_key = item_id, change_key
        if instance:
            saved_id, saved_key = _apply_calendar_update(post, item_id, change_key, instance, send_mode)
        if series:
            master_id, master_key = _master_ref(post, item_id)
            _apply_calendar_update(post, master_id, master_key, series, send_mode)
        return saved_id, saved_key
    return _apply_calendar_update(post, item_id, change_key, instance + series, send_mode)


def _apply_calendar_update(
    post: Callable[[str], str],
    item_id: str,
    change_key: str,
    changes: list[str],
    send_mode: str,
) -> tuple[str, str]:
    if not changes:
        return item_id, change_key
    root = _call(
        post,
        "<m:UpdateItem ConflictResolution=\"AutoResolve\" "
        f'SendMeetingInvitationsOrCancellations="{send_mode}">'
        "<m:ItemChanges><t:ItemChange>"
        f"{_item_id_xml(item_id, change_key)}"
        f"<t:Updates>{''.join(changes)}</t:Updates>"
        "</t:ItemChange></m:ItemChanges></m:UpdateItem>",
        header=_TIME_ZONE_HEADER,
    )
    new_id, new_key = _item_ref(root)
    return new_id or item_id, new_key


def _set_field(field_uri: str, tag: str, value: str, *, escape: bool = True) -> str:
    text = html.escape(value) if escape else value
    return (
        "<t:SetItemField>"
        f'<t:FieldURI FieldURI="{field_uri}"/>'
        f"<t:CalendarItem><t:{tag}>{text}</t:{tag}></t:CalendarItem>"
        "</t:SetItemField>"
    )


def _attendee_mailboxes(value: Any, post: Callable[[str], str]) -> list[dict[str, str]]:
    if value is None:
        return []
    raw_items = value if isinstance(value, list) else [value]
    people: list[dict[str, str]] = []
    for item in raw_items:
        text = " ".join(str(item or "").split())
        if not text:
            continue
        if "@" in text:
            email = text
            name = text.split("@", 1)[0]
            if "<" in text and ">" in text:
                name = text.split("<", 1)[0].strip() or name
                email = text.split("<", 1)[1].split(">", 1)[0].strip()
            people.append({"name": name, "email": email})
            continue
        found = _resolve(post, text)
        if not found.get("email"):
            raise OutlookEwsUserError(f"В адресной книге нет адреса для «{text}»")
        people.append({"name": found.get("name") or text, "email": found["email"]})
    return people


def _parse_moment(value: Any, what: str) -> datetime:
    text = str(value or "").strip().replace(" ", "T")
    if not text:
        raise OutlookEwsUserError(f"Не указано {what}")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise OutlookEwsUserError(f"Не понял {what}: {value!r}. Нужно YYYY-MM-DDTHH:MM") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=MOSCOW)
    return parsed.astimezone(MOSCOW)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"1", "true", "yes", "да"}


_MAIL_FOLDERS = {
    "": ("inbox", "inbox"),
    "inbox": ("inbox", "inbox"),
    "входящие": ("inbox", "inbox"),
    "incoming": ("inbox", "inbox"),
    "received": ("inbox", "inbox"),
    "sent": ("sentitems", "sent"),
    "sentitems": ("sentitems", "sent"),
    "sent mail": ("sentitems", "sent"),
    "отправленные": ("sentitems", "sent"),
    "исходящие": ("sentitems", "sent"),
    "drafts": ("drafts", "drafts"),
    "черновики": ("drafts", "drafts"),
    "deleted": ("deleteditems", "deleted"),
    "deleteditems": ("deleteditems", "deleted"),
    "удаленные": ("deleteditems", "deleted"),
    "удалённые": ("deleteditems", "deleted"),
}
_ALL_MAIL = frozenset({"all", "все", "inbox+sent", "both", "входящие+отправленные"})
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MAIL_LIST_FIELDS = (
    '<t:FieldURI FieldURI="item:Subject"/>'
    '<t:FieldURI FieldURI="item:DateTimeReceived"/>'
    '<t:FieldURI FieldURI="item:DateTimeSent"/>'
    '<t:FieldURI FieldURI="item:HasAttachments"/>'
    '<t:FieldURI FieldURI="item:DisplayTo"/>'
)
_MAIL_SENDER_FIELDS = (
    '<t:ExtendedFieldURI PropertyTag="0x0C1A" PropertyType="String"/>'
    '<t:ExtendedFieldURI PropertyTag="0x5D01" PropertyType="String"/>'
    '<t:ExtendedFieldURI PropertyTag="0x0E07" PropertyType="Integer"/>'
)


def _mail_folders(value: Any) -> list[tuple[str, str]]:
    text = " ".join(str(value or "").split()).casefold()
    if text in _ALL_MAIL:
        return [("inbox", "inbox"), ("sentitems", "sent")]
    folder = _MAIL_FOLDERS.get(text)
    if folder is None:
        raise OutlookEwsUserError("Папка почты: inbox, sent, drafts или all")
    return [folder]


def _mail_folder(value: Any) -> str:
    return _mail_folders(value)[0][0]


def _mail_mailbox(value: Any, post: Callable[[str], str]) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if "@" in text:
        return text
    found = _resolve(post, text)
    email = found.get("email") or ""
    if not email:
        raise OutlookEwsUserError(f"В адресной книге нет ящика для «{text}»")
    return email


def _find_mail_items(
    post: Callable[[str], str],
    folder: str,
    mailbox: str,
    query: str,
    start_at: datetime | None,
    end_at: datetime | None,
    max_results: int,
) -> list[ElementTree.Element]:
    try:
        root = _call(post, _mail_find_xml(folder, mailbox, query, start_at, end_at, max_results, True))
    except OutlookEwsUserError as exc:
        if not _shape_rejected(exc):
            raise
        root = _call(post, _mail_find_xml(folder, mailbox, query, start_at, end_at, max_results, False))
    return _item_elements(root)


def _mail_find_xml(
    folder: str,
    mailbox: str,
    query: str,
    start_at: datetime | None,
    end_at: datetime | None,
    max_results: int,
    with_sender: bool,
) -> str:
    date_field = "item:DateTimeSent" if folder == "sentitems" else "item:DateTimeReceived"
    filters: list[str] = []
    if query:
        filters.append(
            "<t:Contains ContainmentMode=\"Substring\" ContainmentComparison=\"IgnoreCase\">"
            "<t:FieldURI FieldURI=\"item:Subject\"/>"
            f"<t:Constant Value=\"{html.escape(query)}\"/>"
            "</t:Contains>"
        )
    if start_at and end_at:
        filters.append(
            f"<t:IsGreaterThanOrEqualTo><t:FieldURI FieldURI=\"{date_field}\"/>"
            "<t:FieldURIOrConstant>"
            f"<t:Constant Value=\"{_ews_stamp(start_at)}\"/>"
            "</t:FieldURIOrConstant></t:IsGreaterThanOrEqualTo>"
        )
        filters.append(
            f"<t:IsLessThan><t:FieldURI FieldURI=\"{date_field}\"/>"
            "<t:FieldURIOrConstant>"
            f"<t:Constant Value=\"{_ews_stamp(end_at)}\"/>"
            "</t:FieldURIOrConstant></t:IsLessThan>"
        )
    restriction = ""
    if len(filters) == 1:
        restriction = f"<m:Restriction>{filters[0]}</m:Restriction>"
    elif filters:
        restriction = "<m:Restriction><t:And>" + "".join(filters) + "</t:And></m:Restriction>"
    parent = f'<t:DistinguishedFolderId Id="{folder}"/>'
    if mailbox:
        parent = (
            f'<t:DistinguishedFolderId Id="{folder}">'
            f"<t:Mailbox><t:EmailAddress>{html.escape(mailbox)}</t:EmailAddress></t:Mailbox>"
            "</t:DistinguishedFolderId>"
        )
    fields = _MAIL_LIST_FIELDS + (_MAIL_SENDER_FIELDS if with_sender else "")
    return (
        '<m:FindItem Traversal="Shallow">'
        "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>"
        f"{fields}</t:AdditionalProperties></m:ItemShape>"
        f'<m:IndexedPageItemView MaxEntriesReturned="{max_results}" Offset="0" BasePoint="Beginning"/>'
        f"{restriction}"
        '<m:SortOrder><t:FieldOrder Order="Descending">'
        f'<t:FieldURI FieldURI="{date_field}"/>'
        "</t:FieldOrder></m:SortOrder>"
        f"<m:ParentFolderIds>{parent}</m:ParentFolderIds>"
        "</m:FindItem>"
    )


def _shape_rejected(exc: OutlookEwsUserError) -> bool:
    text = str(exc).casefold()
    return any(token in text for token in ("свойств", "внутренн", "invalid", "errorinvalid"))


def _mail_for_tab(row: dict[str, Any], *, folder: str, direction: str) -> dict[str, Any]:
    when = row.get("sent") if direction == "sent" else row.get("received")
    when = str(when or row.get("received") or row.get("sent") or "")
    names = row.get("attachment_names")
    if not isinstance(names, list):
        names = ["вложение"] if row.get("has_attachments") else []
    shaped = dict(row)
    shaped.update(
        {
            "entry_id": row.get("item_id") or "",
            "sender": row.get("from_name") or row.get("sender") or "",
            "sender_email": row.get("from_email") or "",
            "to": row.get("to") or "",
            "received_at": when if direction == "inbox" else "",
            "sent_at": when if direction == "sent" else "",
            "datetime": when,
            "direction": direction,
            "folder": "Отправленные" if direction == "sent" else "Входящие",
            "body_preview": row.get("body_preview") or "",
            "attachment_names": names,
            "ews_folder": folder,
        }
    )
    return shaped


def _extended_map(item: ElementTree.Element) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in item.findall(_tag(TYPES, "ExtendedProperty")):
        field = node.find(_tag(TYPES, "ExtendedFieldURI"))
        value = node.find(_tag(TYPES, "Value"))
        if field is None or value is None or not (value.text or "").strip():
            continue
        found[_property_tag(field.get("PropertyTag") or "")] = " ".join(value.text.split())
    return found


def _property_tag(value: str) -> str:
    text = (value or "").strip().lower()
    if text.startswith("0x"):
        try:
            return f"0x{int(text, 16):04x}"
        except ValueError:
            return text
    if text.isdigit():
        return f"0x{int(text):04x}"
    return text


def _html_to_text(value: str) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"(?is)<(script|style)\b.*?>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n\n", text)
    text = re.sub(r"(?i)</div>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = text.replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _file_attachments(item: ElementTree.Element) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for node in item.iter(_tag(TYPES, "FileAttachment")):
        name = _nested_text(node, "Name") or _nested_text(node, "FileName")
        if not name:
            continue
        attachment = node.find(_tag(TYPES, "AttachmentId"))
        size_text = _nested_text(node, "Size")
        try:
            size = int(size_text) if size_text else None
        except ValueError:
            size = None
        rows.append(
            {
                "index": len(rows) + 1,
                "file_name": name,
                "display_name": name,
                "size": size,
                "attachment_id": attachment.get("Id", "") if attachment is not None else "",
            }
        )
    return rows


def mark_user_message(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Поставить или снять «прочитано» у письма Exchange."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id письма Exchange")
    unread = _truthy(raw.get("unread"))
    change_key = _ensure_change_key(sender, item_id, str(raw.get("change_key") or ""))
    flag = "false" if unread else "true"
    _call(
        sender,
        '<m:UpdateItem ConflictResolution="AutoResolve" MessageDisposition="SaveOnly">'
        "<m:ItemChanges><t:ItemChange>"
        f"{_item_id_xml(item_id, change_key)}"
        "<t:Updates><t:SetItemField><t:FieldURI FieldURI=\"message:IsRead\"/>"
        f"<t:Message><t:IsRead>{flag}</t:IsRead></t:Message></t:SetItemField></t:Updates>"
        "</t:ItemChange></m:ItemChanges></m:UpdateItem>",
    )
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "entry_id": item_id,
        "item_id": item_id,
        "unread": unread,
    }


def save_user_message(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Сохранить письмо Exchange как .eml (MIME). .msg без Outlook COM недоступен."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id письма Exchange")
    change_key = str(raw.get("change_key") or "").strip()
    root = _call(
        sender,
        "<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape>"
        "<t:IncludeMimeContent>true</t:IncludeMimeContent>"
        "<t:AdditionalProperties>"
        '<t:FieldURI FieldURI="item:Subject"/>'
        "</t:AdditionalProperties></m:ItemShape>"
        f"<m:ItemIds>{_item_id_xml(item_id, change_key)}</m:ItemIds></m:GetItem>",
    )
    items = _item_elements(root)
    item = items[0] if items else None
    if item is None:
        raise OutlookEwsUserError("Exchange не вернул письмо")
    mime_node = item.find(_tag(TYPES, "MimeContent"))
    if mime_node is None or not (mime_node.text or "").strip():
        raise OutlookEwsUserError("Exchange не вернул MIME письма")
    try:
        payload = base64.b64decode("".join(mime_node.text.split()), validate=False)
    except Exception as exc:
        raise OutlookEwsUserError("Exchange вернул MIME не в base64") from exc
    subject = _nested_text(item, "Subject") or "letter"
    stem = re.sub(r'[<>:"/\\|?*]+', "_", subject).strip(" .")[:80] or "letter"
    save_dir = str(raw.get("save_dir") or "").strip()
    base_dir = Path(save_dir) if save_dir else Path(tempfile.gettempdir()) / "Constructor" / "outlook"
    base_dir.mkdir(parents=True, exist_ok=True)
    target = base_dir / f"{stem}.eml"
    target.write_bytes(payload)
    result: dict[str, Any] = {
        "ok": True,
        "source": "outlook_ews_user",
        "entry_id": item_id,
        "item_id": item_id,
        "saved_path": str(target),
        "file_name": target.name,
        "msg_filename": target.name,
        "format": "eml",
    }
    if _truthy(raw.get("include_base64")):
        result["msg_base64"] = base64.b64encode(payload).decode("ascii")
        result["eml_base64"] = result["msg_base64"]
    return result


def send_outgoing_letter(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Отправить исходящее письмо через EWS и вернуть сохранённый .eml."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    to_addr = " ".join(str(raw.get("to") or "").split())
    subject = " ".join(str(raw.get("subject") or "").split())
    body = str(raw.get("body") or "").strip()
    if any(char in to_addr for char in "\r\n,;"):
        raise OutlookEwsUserError("Укажите один email получателя")
    domain = to_addr.split("@", 1)[-1] if "@" in to_addr else ""
    if "@" not in to_addr or "." not in domain or " " in to_addr:
        raise OutlookEwsUserError("Укажите email получателя")
    if not subject:
        raise OutlookEwsUserError("Не указана тема письма")
    identity = _identity(sender)
    from_email = str(raw.get("from_email") or identity.get("email") or "").strip()
    sign_parts = [
        str(raw.get("fio") or identity.get("name") or "").strip(),
        str(raw.get("position") or "").strip(),
        from_email,
        str(raw.get("work_phone") or "").strip(),
        str(raw.get("mobile_phone") or "").strip(),
    ]
    sign = "\n".join(part for part in sign_parts if part)
    plain = body.rstrip()
    if sign:
        plain = f"{plain}\n\n{sign}".strip()
    root = _call(
        sender,
        '<m:CreateItem MessageDisposition="SendAndSaveCopy">'
        "<m:Items><t:Message>"
        f"<t:Subject>{html.escape(subject)}</t:Subject>"
        f'<t:Body BodyType="Text">{html.escape(plain)}</t:Body>'
        "<t:ToRecipients><t:Mailbox>"
        f"<t:EmailAddress>{html.escape(to_addr)}</t:EmailAddress>"
        "</t:Mailbox></t:ToRecipients>"
        "</t:Message></m:Items></m:CreateItem>",
    )
    item_id, change_key = "", ""
    try:
        item_id, change_key = _item_ref(root)
    except OutlookEwsUserError:
        pass
    saved: dict[str, Any] = {
        "ok": True,
        "source": "outlook_ews_user",
        "sent": True,
        "to": to_addr,
        "from_email": from_email,
        "subject": subject,
        "item_id": item_id,
        "entry_id": item_id,
        "change_key": change_key,
        "file_name": "",
        "msg_filename": "",
        "msg_base64": "",
        "format": "eml",
    }
    if item_id:
        try:
            exported = save_user_message(
                {
                    "item_id": item_id,
                    "change_key": change_key,
                    "include_base64": True,
                    "save_dir": str(
                        Path(tempfile.gettempdir()) / "Constructor" / "outlook" / "outgoing"
                    ),
                },
                post=sender,
            )
            saved["file_name"] = exported.get("file_name") or ""
            saved["msg_filename"] = exported.get("msg_filename") or ""
            saved["msg_base64"] = exported.get("msg_base64") or ""
            saved["saved_path"] = exported.get("saved_path") or ""
        except OutlookEwsUserError:
            pass
    return saved


def read_user_tasks(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Задачи Outlook через EWS не подключены — пустой список без COM."""
    del input_data, post
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "count": 0,
        "tasks": [],
        "warning": "outlook.read_tasks через EWS пока не реализован",
    }


def save_user_attachment(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Сохранить файловое вложение письма Exchange на диск."""
    raw = input_data if isinstance(input_data, dict) else {}
    sender = post or post_ews
    item_id = str(raw.get("item_id") or raw.get("entry_id") or "").strip()
    if not item_id:
        raise OutlookEwsUserError("Нужен item_id письма Exchange")
    index = _clamp_int(raw.get("attachment_index") or raw.get("index"), 1, 1, 100)
    letter = fetch_user_message({"item_id": item_id, "change_key": raw.get("change_key")}, post=sender)
    chosen = next((item for item in letter.get("attachments") or [] if int(item.get("index") or 0) == index), None)
    if not isinstance(chosen, dict):
        raise OutlookEwsUserError(f"Вложение #{index} не найдено")
    attachment_id = str(chosen.get("attachment_id") or "").strip()
    if not attachment_id:
        raise OutlookEwsUserError("Exchange не вернул идентификатор вложения")
    root = _call(
        sender,
        "<m:GetAttachment><m:AttachmentIds>"
        f'<t:AttachmentId Id="{html.escape(attachment_id, quote=True)}"/>'
        "</m:AttachmentIds></m:GetAttachment>",
    )
    content_node = None
    name = str(chosen.get("file_name") or "").strip()
    for node in root.iter(_tag(TYPES, "FileAttachment")):
        content_node = node.find(_tag(TYPES, "Content"))
        name = _nested_text(node, "Name") or name
        if content_node is not None and (content_node.text or "").strip():
            break
    if content_node is None or not (content_node.text or "").strip():
        raise OutlookEwsUserError("Exchange не вернул файл вложения")
    try:
        payload = base64.b64decode("".join(content_node.text.split()), validate=False)
    except Exception as exc:
        raise OutlookEwsUserError("Exchange вернул вложение не в base64") from exc
    file_name = Path(name).name or f"attachment-{index}"
    save_dir = str(raw.get("save_dir") or "").strip()
    base_dir = Path(save_dir) if save_dir else Path(tempfile.gettempdir()) / "Constructor" / "outlook"
    base_dir.mkdir(parents=True, exist_ok=True)
    target = base_dir / file_name
    target.write_bytes(payload)
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "entry_id": item_id,
        "attachment_index": index,
        "saved_path": str(target),
        "file_name": file_name,
    }


_AVAILABILITY_LABELS = {
    "tentative": "Под вопросом",
    "busy": "Занят",
    "oof": "Нет на месте",
    "workingelsewhere": "Работает в другом месте",
}


def _availability_fallback(
    post: Callable[[str], str],
    target: str,
    raw: dict,
) -> list[dict[str, Any]] | None:
    """Занятость, когда папку календаря открыть нельзя.

    None — Exchange не отдал сведения, остаётся ошибка папки.
    Пустой список — в периоде свободно.
    """
    try:
        start_at, end_at = _date_window(raw)
        mailbox = _calendar_mailbox(target, post)
        return _availability_blocks(post, mailbox, start_at, end_at, target)
    except OutlookEwsUserError:
        return None


def _availability_blocks(
    post: Callable[[str], str],
    mailbox: str,
    start_at: datetime,
    end_at: datetime,
    person: str,
) -> list[dict[str, Any]]:
    """Интервалы GetUserAvailability. Тема — состояние, как в Outlook без права на просмотр."""
    window_end = end_at
    if window_end - start_at > timedelta(days=42):
        window_end = start_at + timedelta(days=42)
    body = (
        "<m:GetUserAvailabilityRequest>"
        "<m:MailboxDataArray><t:MailboxData>"
        f"<t:Email><t:Address>{html.escape(mailbox)}</t:Address></t:Email>"
        "<t:AttendeeType>Required</t:AttendeeType>"
        "<t:ExcludeConflicts>false</t:ExcludeConflicts>"
        "</t:MailboxData></m:MailboxDataArray>"
        "<t:FreeBusyViewOptions><t:TimeWindow>"
        f"<t:StartTime>{start_at.astimezone(MOSCOW).strftime('%Y-%m-%dT%H:%M:%S')}</t:StartTime>"
        f"<t:EndTime>{window_end.astimezone(MOSCOW).strftime('%Y-%m-%dT%H:%M:%S')}</t:EndTime>"
        "</t:TimeWindow>"
        "<t:MergedFreeBusyIntervalInMinutes>30</t:MergedFreeBusyIntervalInMinutes>"
        "<t:RequestedView>FreeBusy</t:RequestedView>"
        "</t:FreeBusyViewOptions></m:GetUserAvailabilityRequest>"
    )
    root = _parse(
        post(
            _envelope(
                body,
                header=_TIME_ZONE_HEADER,
            )
        )
    )
    _raise_response_code(root)
    blocks: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for node in root.iter(_tag(TYPES, "CalendarEvent")):
        kind = _nested_text(node, "BusyType").casefold()
        subject = _AVAILABILITY_LABELS.get(kind)
        if not subject:
            continue
        start = _local_stamp(_nested_text(node, "StartTime"))
        end = _local_stamp(_nested_text(node, "EndTime"))
        if not start or not end or end <= start:
            continue
        if end <= start_at.strftime("%Y-%m-%dT%H:%M:%S") or start >= window_end.strftime("%Y-%m-%dT%H:%M:%S"):
            continue
        key = (start, end, subject)
        if key in seen:
            continue
        seen.add(key)
        blocks.append(
            {
                "item_id": f"freebusy:{person}:{start}",
                "subject": subject,
                "start": start,
                "end": end,
            }
        )
    blocks.sort(key=lambda row: str(row.get("start") or ""))
    return blocks


def read_tab_calendars(
    input_data: dict | None,
    *,
    post: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Календари для вкладок: свой и перечисленные ящики, в полях экрана."""
    raw = dict(input_data or {})
    sender = post or post_ews
    if not str(raw.get("date") or "").strip() and not str(raw.get("date_from") or "").strip():
        days = raw.get("days_forward")
        if isinstance(days, int) and days > 0:
            today = datetime.now(MOSCOW).date()
            raw["date_from"] = today.isoformat()
            raw["date_to"] = (today + timedelta(days=days)).isoformat()
    targets = _tab_calendar_targets(raw)
    per_call = _clamp_int(raw.get("max_results"), DEFAULT_MAX_RESULTS, 1, MAX_RESULTS)
    events: list[dict[str, Any]] = []
    calendars: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    range_start = ""
    range_end = ""
    profile = ""
    for target in targets:
        label = target or "свой"
        try:
            result = read_user_calendar(
                {
                    "date": raw.get("date"),
                    "date_from": raw.get("date_from"),
                    "date_to": raw.get("date_to"),
                    "mailbox": target,
                    "max_results": per_call,
                },
                post=sender,
            )
        except OutlookEwsUserError as exc:
            blocks = _availability_fallback(sender, target, raw) if target else None
            if blocks is not None:
                if not range_start:
                    start_at, end_at = _date_window(raw)
                    range_start = start_at.strftime("%Y-%m-%dT%H:%M:%S")
                    range_end = end_at.strftime("%Y-%m-%dT%H:%M:%S")
                for event in blocks:
                    item_id = str(event.get("item_id") or "")
                    if item_id and item_id in seen:
                        continue
                    if item_id:
                        seen.add(item_id)
                    events.append(_tab_event(event, label, False))
                calendars.append({"person": label, "count": len(blocks)})
                continue
            calendars.append({"person": label, "count": 0, "hint": str(exc)})
            errors.append(str(exc))
            continue
        range_start = str(result.get("range_start") or range_start)
        range_end = str(result.get("range_end") or range_end)
        profile = profile or str(result.get("mailbox") or "")
        own = not target
        owner = _tab_owner(target, result)
        added = 0
        for event in result.get("events") or []:
            if not isinstance(event, dict):
                continue
            item_id = str(event.get("item_id") or "")
            if item_id and item_id in seen:
                continue
            if item_id:
                seen.add(item_id)
            events.append(_tab_event(event, owner, own))
            added += 1
        calendars.append({"person": owner, "count": added})
    if not events and errors and len(errors) == len(targets):
        raise OutlookEwsUserError(errors[0])
    events.sort(key=lambda row: str(row.get("start") or ""))
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "events": events,
        "calendars": calendars,
        "count": len(events),
        "range_start": range_start,
        "range_end": range_end,
        "mailbox": profile,
        "profile_mailbox": profile,
    }


def _tab_calendar_targets(raw: dict) -> list[str]:
    names: list[str] = []
    owners = raw.get("calendar_owners")
    if isinstance(owners, list):
        names.extend(str(item or "").strip() for item in owners if str(item or "").strip())
    if not names and isinstance(raw.get("people"), list):
        names.extend(str(item or "").strip() for item in raw["people"] if str(item or "").strip())
    for_user = str(raw.get("for_user") or "").strip()
    if for_user and for_user not in names:
        names.append(for_user)
    if _truthy(raw.get("include_own")) or not names:
        names.insert(0, "")
    unique: list[str] = []
    seen: set[str] = set()
    for name in names:
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(name)
    return unique or [""]


def _tab_owner(target: str, result: dict[str, Any]) -> str:
    if not target:
        return str(result.get("display_name") or "свой")
    if target.casefold() in _MEETINGS_ALIASES:
        return "Совещания"
    return target


def _tab_event(event: dict[str, Any], owner: str, own: bool) -> dict[str, Any]:
    required = event.get("required_attendees") or []
    optional = event.get("optional_attendees") or []
    if isinstance(required, list):
        required = "; ".join(str(item) for item in required if str(item).strip())
    if isinstance(optional, list):
        optional = "; ".join(str(item) for item in optional if str(item).strip())
    subject = str(event.get("subject") or "")
    if event.get("cancelled") and not any(
        token in subject.casefold() for token in ("canceled", "cancelled", "отмен", "отмена")
    ):
        subject = f"Canceled: {subject}".strip()
    return {
        "entry_id": event.get("item_id") or "",
        "change_key": event.get("change_key") or "",
        "subject": subject,
        "start": event.get("start") or "",
        "end": event.get("end") or "",
        "location": event.get("location") or "",
        "organizer": event.get("organizer") or "",
        "required_attendees": required,
        "optional_attendees": optional,
        "calendar_owner": owner,
        "own_calendar": own,
        "all_day": bool(event.get("all_day")),
        "importance": 1,
        "body_preview": "",
    }


def _schedule(raw: dict, start_at: datetime, end_at: datetime) -> tuple[datetime, datetime, str]:
    duration = end_at - start_at
    kind, day = _recurrence_kind(raw)
    if kind == "monthly":
        start_at = _first_monthly(start_at, day or start_at.day)
        end_at = start_at + duration
    elif not kind and _truthy(raw.get("work_week")) and start_at.weekday() >= 5:
        start_at = _nearest_workday(start_at)
        end_at = start_at + duration
    return start_at, end_at, _recurrence_xml(kind, day or start_at.day, start_at)


def _recurrence_kind(raw: dict) -> tuple[str, int]:
    rec = raw.get("recurrence")
    if not isinstance(rec, dict):
        return "", 0
    label = " ".join(str(rec.get("kind") or "").split()).casefold()
    kind = ""
    if label in {"week", "weekly", "неделя"}:
        kind = "weekly"
    elif label in {"month", "monthly", "число", "month_day"}:
        kind = "monthly"
    return kind, _clamp_int(rec.get("day_of_month"), 0, 0, 31)


def _recurrence_xml(kind: str, day: int, start_at: datetime | None) -> str:
    if not kind or start_at is None:
        return ""
    if kind == "monthly":
        pattern = (
            "<t:AbsoluteMonthlyRecurrence><t:Interval>1</t:Interval>"
            f"<t:DayOfMonth>{day or start_at.day}</t:DayOfMonth></t:AbsoluteMonthlyRecurrence>"
        )
    else:
        pattern = (
            "<t:WeeklyRecurrence><t:Interval>1</t:Interval>"
            f"<t:DaysOfWeek>{_WEEKDAYS[start_at.weekday()]}</t:DaysOfWeek></t:WeeklyRecurrence>"
        )
    return (
        "<t:Recurrence>"
        f"{pattern}<t:NoEndRecurrence><t:StartDate>{start_at.strftime('%Y-%m-%d')}</t:StartDate>"
        "</t:NoEndRecurrence></t:Recurrence>"
    )


def _nearest_workday(moment: datetime) -> datetime:
    if moment.weekday() == 5:
        return moment - timedelta(days=1)
    if moment.weekday() == 6:
        return moment + timedelta(days=1)
    return moment


def _first_monthly(start: datetime, day_of_month: int) -> datetime:
    day = min(31, max(1, int(day_of_month or start.day)))
    year, month = start.year, start.month
    for _ in range(18):
        try:
            candidate = start.replace(year=year, month=month, day=day)
        except ValueError:
            candidate = None
        if candidate is not None and candidate.date() >= start.date():
            return candidate
        month += 1
        if month == 13:
            month = 1
            year += 1
    return start


def _attendees_change(people: list[dict[str, str]]) -> str:
    if not people:
        return '<t:DeleteItemField><t:FieldURI FieldURI="calendar:RequiredAttendees"/></t:DeleteItemField>'
    inner = "".join(
        "<t:Attendee><t:Mailbox>"
        f"<t:Name>{html.escape(person['name'])}</t:Name>"
        f"<t:EmailAddress>{html.escape(person['email'])}</t:EmailAddress>"
        "</t:Mailbox></t:Attendee>"
        for person in people
    )
    return (
        '<t:SetItemField><t:FieldURI FieldURI="calendar:RequiredAttendees"/>'
        f"<t:CalendarItem><t:RequiredAttendees>{inner}</t:RequiredAttendees></t:CalendarItem>"
        "</t:SetItemField>"
    )


def _mail_window(raw: dict) -> tuple[datetime | None, datetime | None]:
    one_day = _parse_day(raw.get("date")) if str(raw.get("date") or "").strip() else None
    start_day = one_day
    end_day = one_day
    if str(raw.get("date_from") or "").strip():
        start_day = _parse_day(raw.get("date_from"))
    if str(raw.get("date_to") or "").strip():
        end_day = _parse_day(raw.get("date_to"))
    if start_day is None and end_day is None:
        return None, None
    start_day = start_day or end_day
    end_day = end_day or start_day
    if start_day is None or end_day is None or end_day < start_day:
        raise OutlookEwsUserError("date_to раньше date_from")
    start_at = datetime(start_day.year, start_day.month, start_day.day, tzinfo=MOSCOW)
    end_at = datetime(end_day.year, end_day.month, end_day.day, tzinfo=MOSCOW) + timedelta(days=1)
    return start_at, end_at


def _item_elements(root: ElementTree.Element) -> list[ElementTree.Element]:
    items = root.find(".//" + _tag(TYPES, "Items"))
    if items is None:
        return [node for node in root.iter() if node.find(_tag(TYPES, "ItemId")) is not None and node.find(_tag(TYPES, "Subject")) is not None]
    return list(items)


def _mailbox_of(node: ElementTree.Element | None) -> dict[str, str]:
    if node is None:
        return {"name": "", "email": ""}
    mailbox = node.find(_tag(TYPES, "Mailbox"))
    source = mailbox if mailbox is not None else node
    return {
        "name": _nested_text(source, "Name"),
        "email": _nested_text(source, "EmailAddress"),
    }


def _mail_row(item: ElementTree.Element) -> dict[str, Any]:
    item_id = item.find(_tag(TYPES, "ItemId"))
    props = _extended_map(item)
    row = {
        "item_id": item_id.get("Id", "") if item_id is not None else "",
        "change_key": item_id.get("ChangeKey", "") if item_id is not None else "",
        "subject": _nested_text(item, "Subject"),
        "received": _local_stamp(_nested_text(item, "DateTimeReceived")),
        "sent": _local_stamp(_nested_text(item, "DateTimeSent")),
        "to": _nested_text(item, "DisplayTo"),
        "from_name": props.get("0x0c1a") or "",
        "from_email": props.get("0x5d01") or "",
        "has_attachments": _nested_text(item, "HasAttachments").casefold() == "true",
    }
    read_flag = _nested_text(item, "IsRead").casefold()
    if read_flag:
        row["unread"] = read_flag == "false"
    elif props.get("0x0e07"):
        try:
            row["unread"] = (int(props["0x0e07"]) & 1) == 0
        except ValueError:
            pass
    return row


def _envelope(body: str, *, header: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<soap:Envelope xmlns:soap="{SOAP}" xmlns:t="{TYPES}" xmlns:m="{MESSAGES}">'
        "<soap:Header>"
        '<t:RequestServerVersion Version="Exchange2013_SP1"/>'
        f"{header}"
        "</soap:Header>"
        f"<soap:Body>{body}</soap:Body></soap:Envelope>"
    )


def _parse(payload: str) -> ElementTree.Element:
    try:
        return ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise OutlookEwsUserError("Exchange вернул не XML") from exc


def _raise_response_code(root: ElementTree.Element) -> None:
    fault = root.find(f".//{_tag(SOAP, 'Fault')}")
    if fault is not None:
        text = ""
        for node in fault.iter():
            if node.tag.endswith("faultstring") and node.text:
                text = " ".join(node.text.split())
                break
        raise OutlookEwsUserError(f"Exchange: {text or 'ошибка SOAP'}")
    code = ""
    for node in root.iter(_tag(MESSAGES, "ResponseCode")):
        code = (node.text or "").strip()
        if code and code != "NoError":
            break
        return
    if not code or code == "NoError":
        return
    message = ""
    for node in root.iter(_tag(MESSAGES, "MessageText")):
        if node.text:
            message = " ".join(node.text.split())
            break
    fields: list[str] = []
    for node in root.iter(_tag(TYPES, "FieldURI")):
        uri = (node.get("FieldURI") or "").strip()
        if uri and uri not in fields:
            fields.append(uri)
    detail = message or code
    if fields:
        detail = f"{detail} ({', '.join(fields)})"
    raise OutlookEwsUserError(f"Exchange: {detail}")


def _nested_text(node: ElementTree.Element | None, name: str) -> str:
    if node is None:
        return ""
    found = node.find(f".//{_tag(TYPES, name)}")
    if found is None or found.text is None:
        return ""
    return " ".join(found.text.split())


def _tag(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}" if namespace else name


def _date_window(raw: dict) -> tuple[datetime, datetime]:
    one_day = _parse_day(raw.get("date"))
    if one_day is not None and not str(raw.get("date_from") or "").strip() and not str(raw.get("date_to") or "").strip():
        start_at = datetime(one_day.year, one_day.month, one_day.day, tzinfo=MOSCOW)
        return start_at, start_at + timedelta(days=1)

    start_day = one_day or _parse_day(raw.get("date_from"))
    end_day = _parse_day(raw.get("date_to"))
    days_forward = _clamp_int(raw.get("days_forward"), 0, 0, MAX_RANGE_DAYS)

    if start_day is None and end_day is None:
        start_day = datetime.now(MOSCOW).date()
        if days_forward > 0:
            end_day = start_day + timedelta(days=days_forward - 1)
        else:
            end_day = start_day
    elif start_day is None:
        assert end_day is not None
        span = days_forward or 1
        start_day = end_day - timedelta(days=span - 1)
    elif end_day is None:
        span = days_forward or 1
        end_day = start_day + timedelta(days=span - 1)

    if end_day < start_day:
        raise OutlookEwsUserError("date_to раньше date_from")
    if (end_day - start_day).days + 1 > MAX_RANGE_DAYS:
        raise OutlookEwsUserError(f"Период больше {MAX_RANGE_DAYS} дней")
    start_at = datetime(start_day.year, start_day.month, start_day.day, tzinfo=MOSCOW)
    end_at = datetime(end_day.year, end_day.month, end_day.day, tzinfo=MOSCOW) + timedelta(days=1)
    return start_at, end_at


def _people_names(raw: dict) -> list[str]:
    names: list[str] = []
    value = raw.get("people")
    if isinstance(value, list):
        names.extend(str(item or "").strip() for item in value if str(item or "").strip())
    single = str(raw.get("for_user") or raw.get("filter_user") or "").strip()
    if single:
        names.append(single)
    return list(dict.fromkeys(names))


def _filter_events_by_people(events: list[dict[str, Any]], people: list[str]) -> list[dict[str, Any]]:
    needles = [name.casefold() for name in people if name]
    if not needles:
        return events
    filtered: list[dict[str, Any]] = []
    for event in events:
        haystack = " ".join(
            [
                str(event.get("organizer") or ""),
                str(event.get("subject") or ""),
                ";".join(event.get("required_attendees") or []),
                ";".join(event.get("optional_attendees") or []),
            ]
        ).casefold()
        if any(needle in haystack for needle in needles):
            filtered.append(event)
    return filtered


def _coerce_event_moment(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    token = text.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(token)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                moment = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                moment = None
        else:
            return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=MOSCOW)
    return moment.astimezone(MOSCOW)


def _compute_free_slots(
    events: list[dict[str, Any]],
    range_start: datetime,
    range_end: datetime,
    *,
    work_start_hour: int = 9,
    work_end_hour: int = 18,
    min_minutes: int = 30,
) -> list[dict[str, Any]]:
    """Рабочие окна без занятых встреч — совместимо с ответом outlook.read_calendar."""
    busy: list[tuple[datetime, datetime]] = []
    for event in events:
        if _truthy(event.get("all_day")) or _truthy(event.get("cancelled")):
            continue
        start = _coerce_event_moment(event.get("start"))
        end = _coerce_event_moment(event.get("end"))
        if start is None:
            continue
        if end is None:
            end = start + timedelta(minutes=30)
        if end <= range_start or start >= range_end:
            continue
        busy.append((max(start, range_start), min(end, range_end)))
    busy.sort()
    merged: list[list[datetime]] = []
    for start, end in busy:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    slots: list[dict[str, Any]] = []
    day = range_start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < range_end:
        if day.weekday() < 5:
            win_s = max(day.replace(hour=work_start_hour), range_start)
            win_e = min(day.replace(hour=work_end_hour), range_end)
            if win_e > win_s:
                cursor = win_s
                for busy_start, busy_end in merged:
                    if busy_end <= cursor or busy_start >= win_e:
                        continue
                    gap_end = min(busy_start, win_e)
                    minutes = int((gap_end - cursor).total_seconds() // 60)
                    if minutes >= min_minutes:
                        slots.append(
                            {
                                "start": cursor.isoformat(timespec="minutes"),
                                "end": gap_end.isoformat(timespec="minutes"),
                                "minutes": minutes,
                            }
                        )
                    cursor = max(cursor, busy_end)
                    if cursor >= win_e:
                        break
                minutes = int((win_e - cursor).total_seconds() // 60)
                if minutes >= min_minutes:
                    slots.append(
                        {
                            "start": cursor.isoformat(timespec="minutes"),
                            "end": win_e.isoformat(timespec="minutes"),
                            "minutes": minutes,
                        }
                    )
        day += timedelta(days=1)
    return slots


def _parse_day(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    lowered = text.casefold()
    today = datetime.now(MOSCOW).date()
    if lowered in {"сегодня", "today"}:
        return today
    if lowered in {"завтра", "tomorrow"}:
        return today + timedelta(days=1)
    token = text[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    raise OutlookEwsUserError(f"Не понял дату: {value!r}. Нужно YYYY-MM-DD")


def _ews_stamp(moment: datetime) -> str:
    local = moment.astimezone(MOSCOW)
    return local.strftime("%Y-%m-%dT%H:%M:%S+03:00")


def _ews_wall(moment: datetime) -> str:
    """Настенное время без смещения: так UpdateItem не трогает часовой пояс встречи."""
    return moment.astimezone(MOSCOW).strftime("%Y-%m-%dT%H:%M:%S")


def _local_stamp(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=MOSCOW)
    return parsed.astimezone(MOSCOW).strftime("%Y-%m-%dT%H:%M:%S")


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def post_ews(xml: str) -> str:
    """POST SOAP на EWS с учётными данными текущего Windows-пользователя."""
    return _winhttp_post(EWS_HOST, EWS_PATH, xml.encode("utf-8"))


def _winhttp_library() -> Any:
    global _WINHTTP
    if _WINHTTP is not None:
        return _WINHTTP
    library = ctypes.WinDLL("winhttp", use_last_error=True)
    library.WinHttpOpen.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    library.WinHttpOpen.restype = ctypes.c_void_p
    library.WinHttpConnect.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD]
    library.WinHttpConnect.restype = ctypes.c_void_p
    library.WinHttpOpenRequest.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    library.WinHttpOpenRequest.restype = ctypes.c_void_p
    library.WinHttpSetOption.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    library.WinHttpSetOption.restype = wintypes.BOOL
    library.WinHttpSendRequest.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    library.WinHttpSendRequest.restype = wintypes.BOOL
    library.WinHttpReceiveResponse.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    library.WinHttpReceiveResponse.restype = wintypes.BOOL
    library.WinHttpQueryHeaders.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    library.WinHttpQueryHeaders.restype = wintypes.BOOL
    library.WinHttpQueryDataAvailable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    library.WinHttpQueryDataAvailable.restype = wintypes.BOOL
    library.WinHttpReadData.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    library.WinHttpReadData.restype = wintypes.BOOL
    library.WinHttpQueryAuthSchemes.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    library.WinHttpQueryAuthSchemes.restype = wintypes.BOOL
    library.WinHttpSetCredentials.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
    ]
    library.WinHttpSetCredentials.restype = wintypes.BOOL
    library.WinHttpCloseHandle.argtypes = [ctypes.c_void_p]
    library.WinHttpCloseHandle.restype = wintypes.BOOL
    _WINHTTP = library
    return library


def _set_dword(library: Any, handle: int, option: int, value: int) -> None:
    packed = wintypes.DWORD(value)
    library.WinHttpSetOption(handle, option, ctypes.byref(packed), ctypes.sizeof(packed))


_OFFICE_SSPI_PREFIXES = (
    "MicrosoftOffice15_Data:SSPI:",
    "MicrosoftOffice16_Data:SSPI:",
)
# Обычная запись Windows («Диспетчер учётных данных») для сервера Exchange.
_EXCHANGE_CREDENTIAL_TARGETS = (EWS_HOST, "autodiscover.turbo-don.ru")


def _sspi_user_from_target(target: str, prefix: str) -> str:
    if not target.startswith(prefix):
        return ""
    return target[len(prefix) :].strip()


def _pick_saved_identity(
    credentials: list[tuple[str, str, str]],
) -> tuple[str, str] | None:
    """Выбрать вход из записей (target, user, secret): Office 2013, классический, обычный."""
    for prefix in _OFFICE_SSPI_PREFIXES:
        for target, _user, secret in credentials:
            user = _sspi_user_from_target(target, prefix)
            if user and secret:
                return user, secret
    wanted = {item.casefold() for item in _EXCHANGE_CREDENTIAL_TARGETS}
    for target, user, secret in credentials:
        if target.strip().casefold() in wanted and user.strip() and secret:
            return user.strip(), secret
    return None


def _office_sspi_identity() -> tuple[str, str] | None:
    """Учётная запись для Exchange, которую уже сохранил Outlook или Windows.

    Компьютер в рабочей группе входит локальным пользователем, и билет этой
    сессии Exchange не принимает. Доменный вход при этом лежит в хранилище Windows.
    """
    try:
        return _pick_saved_identity(_read_saved_credentials())
    except OSError:
        return None


def _read_saved_credentials() -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for pattern in (*(prefix + "*" for prefix in _OFFICE_SSPI_PREFIXES), *_EXCHANGE_CREDENTIAL_TARGETS):
        found.extend(_enumerate_credentials(pattern))
    return found


def _enumerate_credentials(pattern: str) -> list[tuple[str, str, str]]:
    class _FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FileTime),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    library = ctypes.WinDLL("advapi32", use_last_error=True)
    enumerate_credentials = library.CredEnumerateW
    enumerate_credentials.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(_Credential))),
    ]
    enumerate_credentials.restype = wintypes.BOOL
    free = library.CredFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    count = wintypes.DWORD()
    items = ctypes.POINTER(ctypes.POINTER(_Credential))()
    if not enumerate_credentials(pattern, 0, ctypes.byref(count), ctypes.byref(items)):
        return []
    found: list[tuple[str, str, str]] = []
    try:
        for index in range(int(count.value)):
            cred = items[index].contents
            size = int(cred.CredentialBlobSize)
            if size < 2 or cred.CredentialBlob is None:
                continue
            secret = ctypes.string_at(cred.CredentialBlob, size).decode("utf-16-le", errors="ignore").strip()
            if secret:
                found.append((cred.TargetName or "", cred.UserName or "", secret))
    finally:
        free(items)
    return found


# Фоновые запросы идут часто: отклонённый пароль не отправляем снова, иначе домен заблокирует учётную запись.
_REJECTED_IDENTITY: tuple[str, str] | None = None


def _winhttp_post(host: str, path: str, body: bytes) -> str:
    global _REJECTED_IDENTITY
    status, payload = _exchange_once(host, path, body, None)
    identity = None
    if status == 401:
        # Сессия Windows — локальная. Повторяем тем входом, под которым Outlook уже ходил в Exchange.
        identity = _office_sspi_identity()
        if identity is not None and identity != _REJECTED_IDENTITY:
            status, payload = _exchange_once(host, path, body, identity)
            _REJECTED_IDENTITY = identity if status == 401 else None
    if status == 401:
        if identity is None:
            raise OutlookEwsUserError(
                "Exchange не принял вход Windows, а сохранённого входа Outlook на этом компьютере нет. "
                "Откройте Outlook, войдите в почту с отметкой «Запомнить» и повторите."
            )
        raise OutlookEwsUserError(
            f"Exchange не принял сохранённый вход {identity[0]}. "
            "Откройте Outlook, введите пароль заново с отметкой «Запомнить» и повторите."
        )
    if status >= 400 and "<" not in payload[:200]:
        raise OutlookEwsUserError(f"Exchange ответил HTTP {status}")
    return payload


def _exchange_once(
    host: str, path: str, body: bytes, identity: tuple[str, str] | None
) -> tuple[int, str]:
    library = _winhttp_library()
    session = library.WinHttpOpen("ConstructorEws", WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0)
    if not session:
        raise OutlookEwsUserError(f"Не удалось открыть HTTP-сессию ({_winhttp_error()})")
    connect = None
    request = None
    try:
        for option, milliseconds in (
            (WINHTTP_OPTION_RESOLVE_TIMEOUT, 15000),
            (WINHTTP_OPTION_CONNECT_TIMEOUT, 15000),
            (WINHTTP_OPTION_SEND_TIMEOUT, 30000),
            (WINHTTP_OPTION_RECEIVE_TIMEOUT, 60000),
        ):
            _set_dword(library, session, option, milliseconds)
        _set_dword(library, session, WINHTTP_OPTION_AUTOLOGON_POLICY, WINHTTP_AUTOLOGON_SECURITY_LEVEL_LOW)
        _set_dword(library, session, WINHTTP_OPTION_DECOMPRESSION, WINHTTP_DECOMPRESSION_FLAG_ALL)
        connect = library.WinHttpConnect(session, host, 443, 0)
        if not connect:
            raise OutlookEwsUserError(f"Нет соединения с {host} ({_winhttp_error()})")
        request = library.WinHttpOpenRequest(
            connect, "POST", path, None, None, None, WINHTTP_FLAG_SECURE
        )
        if not request:
            raise OutlookEwsUserError(f"Не удалось открыть запрос EWS ({_winhttp_error()})")
        status = _send_with_windows_auth(library, request, body, identity)
        return status, _read_body(library, request)
    finally:
        if request:
            library.WinHttpCloseHandle(request)
        if connect:
            library.WinHttpCloseHandle(connect)
        library.WinHttpCloseHandle(session)


def _send_with_windows_auth(
    library: Any, request: int, body: bytes, identity: tuple[str, str] | None = None
) -> int:
    headers = "Content-Type: text/xml; charset=utf-8\r\n"
    buffer = ctypes.create_string_buffer(body)
    scheme = 0
    for attempt in range(4):
        sent = library.WinHttpSendRequest(
            request,
            headers,
            0xFFFFFFFF,
            buffer,
            len(body),
            len(body),
            0,
        )
        if not sent:
            raise OutlookEwsUserError(f"Не удалось отправить запрос EWS ({_winhttp_error()})")
        received = library.WinHttpReceiveResponse(request, None)
        if not received:
            code = ctypes.get_last_error()
            if code == ERROR_WINHTTP_RESEND_REQUEST and attempt < 3:
                continue
            raise OutlookEwsUserError(f"Exchange не ответил ({code})")
        status = _status_code(library, request)
        if status != 401 or attempt == 3:
            return status
        # Negotiate иногда не уходит через прокси. Тогда тот же билет Windows — по NTLM.
        prefer_ntlm = scheme == WINHTTP_AUTH_SCHEME_NEGOTIATE
        scheme = _apply_default_credentials(
            library, request, prefer_ntlm=prefer_ntlm, identity=identity
        )
    return 401


def _apply_default_credentials(
    library: Any,
    request: int,
    *,
    prefer_ntlm: bool = False,
    identity: tuple[str, str] | None = None,
) -> int:
    supported = wintypes.DWORD()
    first = wintypes.DWORD()
    target = wintypes.DWORD()
    if not library.WinHttpQueryAuthSchemes(
        request, ctypes.byref(supported), ctypes.byref(first), ctypes.byref(target)
    ):
        raise OutlookEwsUserError(f"Exchange не назвал способ входа ({_winhttp_error()})")
    schemes = int(supported.value)
    if prefer_ntlm and schemes & WINHTTP_AUTH_SCHEME_NTLM:
        scheme = WINHTTP_AUTH_SCHEME_NTLM
    elif schemes & WINHTTP_AUTH_SCHEME_NEGOTIATE:
        scheme = WINHTTP_AUTH_SCHEME_NEGOTIATE
    elif schemes & WINHTTP_AUTH_SCHEME_NTLM:
        scheme = WINHTTP_AUTH_SCHEME_NTLM
    else:
        raise OutlookEwsUserError("Exchange не предлагает Windows-вход (Negotiate/NTLM)")
    # Без сохранённого входа Outlook — билет текущей сессии, не пароль из конфига.
    user = None if identity is None else identity[0]
    password = None if identity is None else identity[1]
    if not library.WinHttpSetCredentials(
        request, WINHTTP_AUTH_TARGET_SERVER, scheme, user, password, None
    ):
        raise OutlookEwsUserError(f"Не удалось подставить Windows-вход ({_winhttp_error()})")
    return scheme


def _status_code(library: Any, request: int) -> int:
    status = wintypes.DWORD()
    size = wintypes.DWORD(ctypes.sizeof(status))
    index = wintypes.DWORD(0)
    ok = library.WinHttpQueryHeaders(
        request,
        WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
        None,
        ctypes.byref(status),
        ctypes.byref(size),
        ctypes.byref(index),
    )
    if not ok:
        raise OutlookEwsUserError(f"Нет кода ответа Exchange ({_winhttp_error()})")
    return int(status.value)


def _read_body(library: Any, request: int) -> str:
    chunks: list[bytes] = []
    available = wintypes.DWORD()
    while True:
        available.value = 0
        if not library.WinHttpQueryDataAvailable(request, ctypes.byref(available)):
            raise OutlookEwsUserError(f"Не удалось прочитать ответ Exchange ({_winhttp_error()})")
        if not available.value:
            break
        block = ctypes.create_string_buffer(available.value)
        read = wintypes.DWORD()
        if not library.WinHttpReadData(request, block, available.value, ctypes.byref(read)):
            raise OutlookEwsUserError(f"Обрыв ответа Exchange ({_winhttp_error()})")
        chunks.append(block.raw[: read.value])
    raw = b"".join(chunks)
    for encoding in ("utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _winhttp_error() -> str:
    code = int(ctypes.get_last_error() or 0)
    known = {
        12002: "таймаут",
        12007: "сервер не найден",
        12029: "нет соединения",
        12175: "ошибка сертификата",
    }
    label = known.get(code)
    if label:
        return f"{label}, {code}"
    return str(code)
