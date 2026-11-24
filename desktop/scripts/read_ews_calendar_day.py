"""Прочитать календарь Exchange за один день с другой машины.

Нужен только Python 3 на Windows, в домене, в сети с mail.turbo-don.ru.
Outlook, пароль и репозиторий не нужны: вход — билет текущей Windows-сессии.

Примеры:
  py read_ews_calendar_day.py
  py read_ews_calendar_day.py --date 2026-10-30
  py read_ews_calendar_day.py --date завтра --mailbox Совещания
  py read_ews_calendar_day.py --mailbox user@turbo-don.ru
"""

from __future__ import annotations

import argparse
import ctypes
import html
import os
import sys
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

EWS_HOST = "mail.turbo-don.ru"
EWS_PATH = "/EWS/Exchange.asmx"
COMPANY_CALENDAR = "calendar@turbo-don.ru"
MOSCOW = timezone(timedelta(hours=3))

SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
TYPES = "http://schemas.microsoft.com/exchange/services/2006/types"
MESSAGES = "http://schemas.microsoft.com/exchange/services/2006/messages"

MEETINGS_ALIASES = frozenset(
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

_WINHTTP = None


class CalendarReadError(RuntimeError):
    pass


def main() -> int:
    if sys.platform != "win32":
        print("Скрипт работает только на Windows: нужен билет доменного входа.", file=sys.stderr)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Календарь Exchange за день, без Outlook.")
    parser.add_argument("--date", default="сегодня", help="YYYY-MM-DD, ДД.ММ.ГГГГ, сегодня или завтра")
    parser.add_argument(
        "--mailbox",
        default="",
        help="Пусто — свой календарь. Совещания — общий календарь. Иначе SMTP или ФИО",
    )
    args = parser.parse_args()
    try:
        report = read_day(args.date, args.mailbox)
    except CalendarReadError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print_report(report)
    return 0


def read_day(day_text: str, mailbox_text: str) -> dict:
    start_at, end_at = _day_window(day_text)
    mailbox = _calendar_mailbox(mailbox_text)
    identity = _identity()
    events = _find_events(mailbox, start_at, end_at)
    return {
        "account": _windows_account(),
        "mailbox": identity.get("email") or "",
        "display_name": identity.get("name") or "",
        "calendar": mailbox or identity.get("email") or "свой",
        "day": start_at.date().isoformat(),
        "events": events,
    }


def print_report(report: dict) -> None:
    who = report["display_name"]
    email = report["mailbox"]
    person = f"{who} <{email}>" if who and email else (email or who or report["account"])
    print(f"Учётка:    {report['account']}")
    print(f"Человек:   {person}")
    print(f"Календарь: {report['calendar']}")
    print(f"День:      {report['day']} (МСК)")
    events = report["events"]
    print(f"Встреч:    {len(events)}")
    if not events:
        print("За этот день встреч нет.")
        return
    print()
    for event in events:
        start = _hhmm(event["start"])
        end = _hhmm(event["end"])
        slot = f"{start}–{end}" if end else start
        title = event["subject"] or "(без темы)"
        if event["cancelled"]:
            title = f"[отменено] {title}"
        print(f"{slot}  {title}")
        if event["location"]:
            print(f"         место: {event['location']}")
        if event["organizer"]:
            print(f"         организатор: {event['organizer']}")
        people = event["required_attendees"]
        if people:
            print(f"         участники: {'; '.join(people)}")


def _hhmm(stamp: str) -> str:
    if len(stamp) >= 16:
        return stamp[11:16]
    return stamp


def _windows_account() -> str:
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    user = (os.environ.get("USERNAME") or "").strip()
    if domain and user:
        return f"{domain}\\{user}"
    return user or domain


def _day_window(value: str) -> tuple[datetime, datetime]:
    text = (value or "").strip()
    today = datetime.now(MOSCOW).date()
    lowered = text.casefold()
    if not text or lowered in {"сегодня", "today"}:
        day = today
    elif lowered in {"завтра", "tomorrow"}:
        day = today + timedelta(days=1)
    else:
        day = None
        for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
            try:
                day = datetime.strptime(text[:10], fmt).date()
                break
            except ValueError:
                continue
        if day is None:
            raise CalendarReadError(f"Не понял дату: {value!r}. Нужно YYYY-MM-DD, сегодня или завтра")
    start_at = datetime(day.year, day.month, day.day, tzinfo=MOSCOW)
    return start_at, start_at + timedelta(days=1)


def _calendar_mailbox(value: str) -> str:
    text = " ".join((value or "").split())
    if not text:
        return ""
    if text.casefold() in MEETINGS_ALIASES:
        return COMPANY_CALENDAR
    if "@" in text:
        return text
    found = _resolve(text)
    email = found.get("email") or ""
    if not email:
        raise CalendarReadError(f"В адресной книге нет ящика для «{text}»")
    return email


def _identity() -> dict[str, str]:
    user = (os.environ.get("USERNAME") or "").strip()
    if not user:
        return {}
    try:
        return _resolve(user)
    except CalendarReadError:
        return {}


def _resolve(query: str) -> dict[str, str]:
    body = (
        '<m:ResolveNames ReturnFullContactData="false" SearchScope="ActiveDirectory">'
        f"<m:UnresolvedEntry>{html.escape(query)}</m:UnresolvedEntry>"
        "</m:ResolveNames>"
    )
    root = _call(body)
    people = []
    for node in root.iter(_tag(TYPES, "Resolution")):
        email = _nested_text(node, "EmailAddress")
        name = _nested_text(node, "Name")
        if email:
            people.append({"email": email, "name": name})
    if not people:
        return {}
    wanted = query.casefold()
    for person in people:
        local = person["email"].split("@", 1)[0].casefold()
        if local == wanted or person["name"].casefold() == wanted:
            return person
    return people[0]


def _find_events(mailbox: str, start_at: datetime, end_at: datetime) -> list[dict]:
    if mailbox:
        folder = (
            '<t:DistinguishedFolderId Id="calendar">'
            f"<t:Mailbox><t:EmailAddress>{html.escape(mailbox)}</t:EmailAddress></t:Mailbox>"
            "</t:DistinguishedFolderId>"
        )
    else:
        folder = '<t:DistinguishedFolderId Id="calendar"/>'
    body = (
        '<m:FindItem Traversal="Shallow">'
        "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>"
        '<t:FieldURI FieldURI="item:Subject"/>'
        '<t:FieldURI FieldURI="calendar:Start"/>'
        '<t:FieldURI FieldURI="calendar:End"/>'
        '<t:FieldURI FieldURI="calendar:Location"/>'
        '<t:FieldURI FieldURI="calendar:IsAllDayEvent"/>'
        '<t:FieldURI FieldURI="calendar:IsCancelled"/>'
        '<t:FieldURI FieldURI="calendar:Organizer"/>'
        '<t:FieldURI FieldURI="item:DisplayTo"/>'
        "</t:AdditionalProperties></m:ItemShape>"
        '<m:CalendarView MaxEntriesReturned="100" '
        f'StartDate="{start_at.strftime("%Y-%m-%dT%H:%M:%S+03:00")}" '
        f'EndDate="{end_at.strftime("%Y-%m-%dT%H:%M:%S+03:00")}"/>'
        f"<m:ParentFolderIds>{folder}</m:ParentFolderIds>"
        "</m:FindItem>"
    )
    root = _call(body)
    events = []
    for item in root.iter(_tag(TYPES, "CalendarItem")):
        organizer = item.find(_tag(TYPES, "Organizer"))
        events.append(
            {
                "subject": _nested_text(item, "Subject"),
                "start": _local_stamp(_nested_text(item, "Start")),
                "end": _local_stamp(_nested_text(item, "End")),
                "location": _nested_text(item, "Location"),
                "cancelled": _nested_text(item, "IsCancelled").casefold() == "true",
                "organizer": _nested_text(organizer, "Name"),
                "required_attendees": [
                    part.strip() for part in _nested_text(item, "DisplayTo").split(";") if part.strip()
                ],
            }
        )
    events.sort(key=lambda row: row["start"])
    return events


def _call(body: str) -> ElementTree.Element:
    payload = _winhttp_post(
        EWS_HOST,
        EWS_PATH,
        (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<soap:Envelope xmlns:soap="{SOAP}" xmlns:t="{TYPES}" xmlns:m="{MESSAGES}">'
            '<soap:Header><t:RequestServerVersion Version="Exchange2013_SP1"/></soap:Header>'
            f"<soap:Body>{body}</soap:Body></soap:Envelope>"
        ).encode("utf-8"),
    )
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise CalendarReadError("Exchange вернул не XML") from exc
    fault = root.find(f".//{_tag(SOAP, 'Fault')}")
    if fault is not None:
        text = ""
        for node in fault.iter():
            if node.tag.endswith("faultstring") and node.text:
                text = " ".join(node.text.split())
                break
        raise CalendarReadError(f"Exchange: {text or 'ошибка SOAP'}")
    for node in root.iter(_tag(MESSAGES, "ResponseCode")):
        code = (node.text or "").strip()
        if not code or code == "NoError":
            return root
        message = ""
        for item in root.iter(_tag(MESSAGES, "MessageText")):
            if item.text:
                message = " ".join(item.text.split())
                break
        raise CalendarReadError(f"Exchange: {message or code}")
    return root


def _local_stamp(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=MOSCOW)
    return parsed.astimezone(MOSCOW).strftime("%Y-%m-%dT%H:%M:%S")


def _nested_text(node: ElementTree.Element | None, name: str) -> str:
    if node is None:
        return ""
    found = node.find(f".//{_tag(TYPES, name)}")
    if found is None or found.text is None:
        return ""
    return " ".join(found.text.split())


def _tag(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


def _winhttp_library():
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


def _set_dword(library, handle: int, option: int, value: int) -> None:
    packed = wintypes.DWORD(value)
    library.WinHttpSetOption(handle, option, ctypes.byref(packed), ctypes.sizeof(packed))


def _winhttp_error() -> str:
    code = int(ctypes.get_last_error() or 0)
    known = {12002: "таймаут", 12007: "сервер не найден", 12029: "нет соединения", 12175: "ошибка сертификата"}
    label = known.get(code)
    return f"{label}, {code}" if label else str(code)


def _winhttp_post(host: str, path: str, body: bytes) -> str:
    library = _winhttp_library()
    session = library.WinHttpOpen("ConstructorEws", WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, None, None, 0)
    if not session:
        raise CalendarReadError(f"Не удалось открыть HTTP-сессию ({_winhttp_error()})")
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
            raise CalendarReadError(f"Нет соединения с {host} ({_winhttp_error()})")
        request = library.WinHttpOpenRequest(connect, "POST", path, None, None, None, WINHTTP_FLAG_SECURE)
        if not request:
            raise CalendarReadError(f"Не удалось открыть запрос EWS ({_winhttp_error()})")
        status = _send(library, request, body)
        payload = _read_body(library, request)
        if status == 401:
            raise CalendarReadError(
                "Exchange не принял Windows-вход. На EWS нужна проверка подлинности Negotiate или NTLM."
            )
        if status >= 400 and "<" not in payload[:200]:
            raise CalendarReadError(f"Exchange ответил HTTP {status}")
        return payload
    finally:
        if request:
            library.WinHttpCloseHandle(request)
        if connect:
            library.WinHttpCloseHandle(connect)
        library.WinHttpCloseHandle(session)


def _send(library, request: int, body: bytes) -> int:
    headers = "Content-Type: text/xml; charset=utf-8\r\n"
    buffer = ctypes.create_string_buffer(body)
    for attempt in range(3):
        if not library.WinHttpSendRequest(
            request, headers, 0xFFFFFFFF, buffer, len(body), len(body), 0
        ):
            raise CalendarReadError(f"Не удалось отправить запрос EWS ({_winhttp_error()})")
        if not library.WinHttpReceiveResponse(request, None):
            code = ctypes.get_last_error()
            if code == ERROR_WINHTTP_RESEND_REQUEST and attempt < 2:
                continue
            raise CalendarReadError(f"Exchange не ответил ({code})")
        status = _status_code(library, request)
        if status != 401 or attempt == 2:
            return status
        _apply_default_credentials(library, request)
    return 401


def _apply_default_credentials(library, request: int) -> None:
    supported = wintypes.DWORD()
    first = wintypes.DWORD()
    target = wintypes.DWORD()
    if not library.WinHttpQueryAuthSchemes(
        request, ctypes.byref(supported), ctypes.byref(first), ctypes.byref(target)
    ):
        raise CalendarReadError(f"Exchange не назвал способ входа ({_winhttp_error()})")
    scheme = WINHTTP_AUTH_SCHEME_NEGOTIATE
    if not supported.value & WINHTTP_AUTH_SCHEME_NEGOTIATE:
        if supported.value & WINHTTP_AUTH_SCHEME_NTLM:
            scheme = WINHTTP_AUTH_SCHEME_NTLM
        else:
            raise CalendarReadError("Exchange не предлагает Windows-вход (Negotiate/NTLM)")
    if not library.WinHttpSetCredentials(request, WINHTTP_AUTH_TARGET_SERVER, scheme, None, None, None):
        raise CalendarReadError(f"Не удалось подставить Windows-вход ({_winhttp_error()})")


def _status_code(library, request: int) -> int:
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
        raise CalendarReadError(f"Нет кода ответа Exchange ({_winhttp_error()})")
    return int(status.value)


def _read_body(library, request: int) -> str:
    chunks: list[bytes] = []
    available = wintypes.DWORD()
    while True:
        available.value = 0
        if not library.WinHttpQueryDataAvailable(request, ctypes.byref(available)):
            raise CalendarReadError(f"Не удалось прочитать ответ Exchange ({_winhttp_error()})")
        if not available.value:
            break
        block = ctypes.create_string_buffer(available.value)
        read = wintypes.DWORD()
        if not library.WinHttpReadData(request, block, available.value, ctypes.byref(read)):
            raise CalendarReadError(f"Обрыв ответа Exchange ({_winhttp_error()})")
        chunks.append(block.raw[: read.value])
    raw = b"".join(chunks)
    for encoding in ("utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


if __name__ == "__main__":
    raise SystemExit(main())
