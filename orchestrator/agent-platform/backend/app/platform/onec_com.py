"""Сеанс 1С через COMConnector под учётной записью пользователя Оркестратора — для чат-бота 1С.

Подключение к erp_pm занимает до полутора минут, поэтому один процесс cscript держит соединение
и выполняет команды по очереди, пока сеанс нужен. Через него идут только запросы языка 1С
(Query.Execute) и чтение метаданных: записать, провести или удалить что-либо этим путём нельзя.

Логин и пароль — те, что Оркестратор передал платформе при входе пользователя (ERP_LOGIN и
ERP_PASSWORD окружения процесса), а не правки из .env и не «пользователь агентов»: запросы
выполняются с правами того, кто сидит за компьютером.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app import tool_settings

DEFAULT_REF = "erp_pm"
DEFAULT_PROGID = "V83.COMConnector"
CONNECT_TIMEOUT_S = 240
QUERY_TIMEOUT_S = 600
META_TIMEOUT_S = 300
# Сеанс занимает лицензию 1С: без запросов столько времени — закрываем, следующий вызов подключится заново.
IDLE_CLOSE_S = 20 * 60
MAX_ROWS = 200_000

META_KINDS: dict[str, str] = {
    "Constants": "Константа",
    "Catalogs": "Справочник",
    "Documents": "Документ",
    "DocumentJournals": "ЖурналДокументов",
    "Enums": "Перечисление",
    "ChartsOfCharacteristicTypes": "ПланВидовХарактеристик",
    "ChartsOfAccounts": "ПланСчетов",
    "ChartsOfCalculationTypes": "ПланВидовРасчета",
    "InformationRegisters": "РегистрСведений",
    "AccumulationRegisters": "РегистрНакопления",
    "AccountingRegisters": "РегистрБухгалтерии",
    "CalculationRegisters": "РегистрРасчета",
    "BusinessProcesses": "БизнесПроцесс",
    "Tasks": "Задача",
    "ExchangePlans": "ПланОбмена",
}

_SELECT_RE = re.compile(r"\b(выбрать|select)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?$")


class OneCError(RuntimeError):
    pass


def user_login() -> str:
    """Под кем чат-бот входит в 1С: явный логин COM этого компьютера или ФИО вошедшего в Оркестратор."""
    return os.environ.get("ONEC_COM_USR", "").strip() or tool_settings.orchestrator_value("ERP_LOGIN").strip()


def database() -> tuple[str, str]:
    """(сервер, база) из настроек «1С: COM на этом компьютере»."""
    tool_settings.ensure_applied()
    explicit = _parse_connection(os.environ.get("ONEC_COM_CONNECTION_STRING", ""))
    server = os.environ.get("ONEC_COM_SERVER", "").strip() or explicit.get("srvr", "")
    ref = os.environ.get("ONEC_COM_REF", "").strip() or explicit.get("ref", "") or DEFAULT_REF
    return server, ref


def status() -> dict[str, Any]:
    server, ref = database()
    login = user_login()
    error = ""
    if not server:
        error = "Не задан сервер 1С (ONEC_COM_SERVER) в настройках платформы агентов."
    elif not login or not tool_settings.orchestrator_value("ERP_PASSWORD"):
        error = "Нет пароля 1С: выйдите из Оркестратора и войдите снова с паролем 1С."
    return {"server": server, "ref": ref, "login": login, "ready": not error, "error": error, "connected": session.connected}


def _parse_connection(text: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for chunk in text.split(";"):
        key, sep, value = chunk.partition("=")
        if sep and key.strip():
            parts[key.strip().casefold()] = value.strip().strip('"')
    return parts


def _quote(value: str) -> str:
    if any(char in value for char in ' ;="'):
        return '"' + value.replace('"', '""') + '"'
    return value


def _connection() -> tuple[str, str]:
    """(строка подключения, логин). Пароль пользователя из Оркестратора, без подстановок."""
    server, ref = database()
    login = user_login()
    password = tool_settings.orchestrator_value("ERP_PASSWORD")
    if not server:
        raise OneCError(
            "Не задан сервер 1С: укажите ONEC_COM_SERVER в настройках платформы агентов "
            "(группа «1С: COM на этом компьютере»)."
        )
    if not login or not password:
        raise OneCError(
            "Нет пароля 1С текущего пользователя: чат-бот входит в 1С под вашей учётной записью. "
            "Выйдите из Оркестратора и войдите снова с паролем 1С."
        )
    text = f"Srvr={_quote(server)};Ref={_quote(ref)};Usr={_quote(login)};Pwd={_quote(password)};"
    return text, login


def _cscripts() -> list[Path]:
    """Сначала 32-bit cscript (на рабочих местах обычно стоит 32-bit COMConnector), затем 64-bit."""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    return [path for path in (windir / "SysWOW64" / "cscript.exe", windir / "System32" / "cscript.exe") if path.is_file()]


def _param_lines(params: dict[str, Any] | None) -> list[str]:
    """Параметры запроса построчно: имя, тип (s, n, b, d или l — список) и значение через табуляцию."""

    def scalar(value: Any) -> tuple[str, str]:
        if isinstance(value, bool):
            return "b", "1" if value else "0"
        if isinstance(value, (int, float)):
            return "n", repr(value) if isinstance(value, float) else str(value)
        if isinstance(value, (datetime, date)):
            value = value.isoformat()
        text = str(value if value is not None else "")
        if _ISO_DATE_RE.match(text):
            stamp = text.replace(" ", "T")
            stamp = stamp + "T00:00:00" if len(stamp) == 10 else stamp
            return "d", stamp + ":00" if len(stamp) == 16 else stamp
        return "s", re.sub(r"[\t\r\n]+", " ", text)

    lines: list[str] = []
    for name, value in (params or {}).items():
        key = str(name).strip().lstrip("&")
        if not re.fullmatch(r"[\wА-Яа-яЁё]+", key):
            raise OneCError(f"Некорректное имя параметра запроса: {name!r}")
        if isinstance(value, (list, tuple)):
            for item in value:
                kind, text = scalar(item)
                lines.append(f"{key}\tl\t{kind}\t{text}")
        else:
            kind, text = scalar(value)
            lines.append(f"{key}\t{kind}\t{text}")
    return lines


class OneCSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._folder: Path | None = None
        self._key = ""
        self._seq = 0
        self._used = 0.0
        self._metadata: list[dict[str, str]] | None = None
        self._timer: threading.Timer | None = None

    @property
    def connected(self) -> bool:
        return self._process is not None and self._process.poll() is None

    # -- процесс ------------------------------------------------------------
    def _start(self, connection: str, login: str) -> None:
        exes = _cscripts()
        if sys.platform != "win32" or not exes:
            raise OneCError("COM 1С доступен только в Windows: не найден cscript.exe")
        progid = os.environ.get("ONEC_COM_PROGID", "").strip() or DEFAULT_PROGID
        failure = ""
        for exe in exes:
            folder = Path(tempfile.mkdtemp(prefix="onec_chat_"))
            (folder / "worker.vbs").write_text(_WORKER_VBS, encoding="utf-16")
            (folder / "conn.txt").write_text(connection, encoding="utf-16")
            lines: queue.Queue[str | None] = queue.Queue()
            process = subprocess.Popen(
                [str(exe), "//Nologo", str(folder / "worker.vbs"), str(folder), progid],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            threading.Thread(target=_pump, args=(process, lines), daemon=True, name="onec-chat-com").start()
            try:
                first = lines.get(timeout=CONNECT_TIMEOUT_S)
            except queue.Empty:
                first = "TIMEOUT"
            (folder / "conn.txt").unlink(missing_ok=True)
            if first == "READY":
                self._process, self._lines, self._folder = process, lines, folder
                return
            detail = _read(folder / "fail.txt")
            _kill(process)
            shutil.rmtree(folder, ignore_errors=True)
            if first == "TIMEOUT":
                raise OneCError(f"1С не ответила за {CONNECT_TIMEOUT_S} с при подключении. Повторите запрос.")
            if first == "FAIL CONNECT":
                raise OneCError(f"Не удалось войти в 1С под «{login}»: {detail or 'сервер отказал в подключении'}")
            failure = detail or first or "процесс cscript завершился"
        raise OneCError(f"Не удалось создать {progid}: {failure}. Проверьте, что установлена платформа 1С с COM-коннектором.")

    def _close(self) -> None:
        process, folder = self._process, self._folder
        self._process, self._folder, self._key = None, None, ""
        if process is not None:
            try:
                assert process.stdin is not None
                process.stdin.close()
                process.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                _kill(process)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close_if_idle(self) -> None:
        with self._lock:
            if self._process is not None and time.monotonic() - self._used >= IDLE_CLOSE_S - 1:
                self._close()

    def _ensure(self) -> None:
        connection, login = _connection()
        if self.connected and connection == self._key:
            return
        if self._key and connection != self._key:
            self._metadata = None
        self._close()
        self._start(connection, login)
        self._key = connection

    def _call(self, command: str, files: dict[str, str], timeout: float) -> Path:
        """Выполнить команду воркера. Возвращает папку запроса с ответом; ошибку 1С — исключением."""
        self._ensure()
        assert self._process is not None and self._process.stdin is not None and self._folder is not None
        self._seq += 1
        request = self._folder / f"r{self._seq}"
        request.mkdir()
        for name, text in files.items():
            (request / name).write_text(text, encoding="utf-16")
        try:
            self._process.stdin.write(f"{command} {self._seq}\n".encode("ascii"))
            self._process.stdin.flush()
        except OSError as exc:
            self._close()
            raise OneCError("Сеанс 1С оборвался. Повторите запрос — подключение откроется заново.") from exc
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self._lines.get(timeout=max(deadline - time.monotonic(), 0.05))
            except queue.Empty:
                self._close()
                raise OneCError(
                    f"1С не ответила за {int(timeout)} с. Упростите запрос: отберите меньше строк или добавьте условия."
                ) from None
            if line is None:
                self._close()
                raise OneCError("Сеанс 1С оборвался. Повторите запрос — подключение откроется заново.")
            if line == f"OK {self._seq}":
                self._touch()
                return request
            if line == f"ERR {self._seq}":
                self._touch()
                detail = _read(request / "err.txt") or "ошибка 1С без описания"
                shutil.rmtree(request, ignore_errors=True)
                raise OneCError(detail)

    def _touch(self) -> None:
        self._used = time.monotonic()
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(IDLE_CLOSE_S, self._close_if_idle)
        self._timer.daemon = True
        self._timer.start()

    # -- команды ------------------------------------------------------------
    def query(self, text: str, params: dict[str, Any] | None = None, max_rows: int = 100) -> dict[str, Any]:
        if not _SELECT_RE.search(text or ""):
            raise OneCError("Нужен запрос на языке запросов 1С: ВЫБРАТЬ … ИЗ …")
        limit = max(1, min(int(max_rows or 1), MAX_ROWS))
        files = {"q.txt": text, "p.txt": "\n".join(_param_lines(params)), "m.txt": str(limit)}
        with self._lock:
            request = self._call("query", files, QUERY_TIMEOUT_S)
            try:
                data = json.loads(_read(request / "out.json"), strict=False)
            finally:
                shutil.rmtree(request, ignore_errors=True)
        rows = data.get("rows") or []
        total = int(data.get("total") or 0)
        return {"columns": data.get("columns") or [], "rows": rows, "total": total, "truncated": total > len(rows)}

    def metadata(self) -> list[dict[str, str]]:
        with self._lock:
            if self._metadata is None:
                request = self._call("meta", {}, META_TIMEOUT_S)
                try:
                    text = _read(request / "out.txt")
                finally:
                    shutil.rmtree(request, ignore_errors=True)
                items = []
                for line in text.splitlines():
                    kind, _, rest = line.partition("\t")
                    name, _, synonym = rest.partition("\t")
                    if kind in META_KINDS and name:
                        items.append({"kind": META_KINDS[kind], "name": name, "synonym": synonym.strip()})
                self._metadata = items
            return list(self._metadata)

    def describe(self, full_name: str) -> dict[str, Any]:
        name = str(full_name or "").strip()
        if not name or "." not in name:
            raise OneCError("Укажите полное имя объекта, например Документ.РеализацияТоваровУслуг")
        with self._lock:
            request = self._call("describe", {"n.txt": name}, META_TIMEOUT_S)
            try:
                text = _read(request / "out.txt")
            finally:
                shutil.rmtree(request, ignore_errors=True)
        return _structure(text)


def _structure(text: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": "",
        "synonym": "",
        "standard_attributes": [],
        "attributes": [],
        "dimensions": [],
        "resources": [],
        "tabular_sections": [],
        "enum_values": [],
    }
    tables: dict[str, dict[str, Any]] = {}
    sections = {"standard": "standard_attributes", "attribute": "attributes", "dimension": "dimensions", "resource": "resources", "value": "enum_values"}
    for line in text.splitlines():
        cells = line.split("\t")
        kind = cells[0]
        if kind == "object" and len(cells) >= 2:
            result["name"] = cells[1]
            result["synonym"] = cells[2] if len(cells) > 2 else ""
            continue
        if kind == "table" and len(cells) >= 2 and cells[1]:
            tables[cells[1]] = {"name": cells[1], "synonym": cells[2] if len(cells) > 2 else "", "columns": []}
            result["tabular_sections"].append(tables[cells[1]])
            continue
        if len(cells) < 3 or not cells[2]:
            continue
        field = {"name": cells[2], "synonym": cells[3] if len(cells) > 3 else ""}
        if len(cells) > 4 and cells[4]:
            field["type"] = cells[4]
        if kind == "column" and cells[1] in tables:
            tables[cells[1]]["columns"].append(field)
        elif kind in sections:
            result[sections[kind]].append(field)
    return {key: value for key, value in result.items() if value}


def _pump(process: subprocess.Popen[bytes], lines: queue.Queue[str | None]) -> None:
    assert process.stdout is not None
    for raw in process.stdout:
        lines.put(raw.decode("ascii", errors="replace").strip())
    lines.put(None)


def _kill(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _read(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-16", errors="replace").strip("\ufeff").strip()


session = OneCSession()

# Воркер: команды «<команда> <номер>» в stdin, ответы OK/ERR <номер> в stdout (ASCII), данные — файлами
# в папке запроса (UTF-16). Значения отдаются JSON-типами: числа, даты ISO, ссылки — представлением.
_WORKER_VBS = r'''
Option Explicit
Dim fso, base, progid, conn, connector, session, line, parts, cmd, id, req, DecSep, MetaKinds
Set fso = CreateObject("Scripting.FileSystemObject")
base = WScript.Arguments.Item(0)
If Right(base, 1) <> "\" Then base = base & "\"
progid = WScript.Arguments.Item(1)
DecSep = Mid(CStr(1.5), 2, 1)
MetaKinds = Array("Constants", "Catalogs", "Documents", "DocumentJournals", "Enums", "ChartsOfCharacteristicTypes", _
  "ChartsOfAccounts", "ChartsOfCalculationTypes", "InformationRegisters", "AccumulationRegisters", _
  "AccountingRegisters", "CalculationRegisters", "BusinessProcesses", "Tasks", "ExchangePlans")
conn = ReadText(base & "conn.txt")
fso.DeleteFile base & "conn.txt", True

On Error Resume Next
Set connector = CreateObject(progid)
If Err.Number <> 0 Then Fail "CREATE"
Set session = connector.Connect(conn)
conn = ""
If Err.Number <> 0 Then Fail "CONNECT"
WScript.StdOut.WriteLine "READY"

Do While Not WScript.StdIn.AtEndOfStream
  line = Trim(WScript.StdIn.ReadLine())
  parts = Split(line, " ")
  If UBound(parts) >= 1 Then
    cmd = parts(0)
    id = parts(1)
    req = base & "r" & id & "\"
    Err.Clear
    Select Case cmd
      Case "query": RunQuery req
      Case "meta": DumpMeta req
      Case "describe": Describe req
    End Select
    If Err.Number <> 0 Then
      WriteText req & "err.txt", Err.Description
      Err.Clear
      WScript.StdOut.WriteLine "ERR " & id
    Else
      WScript.StdOut.WriteLine "OK " & id
    End If
  End If
Loop

Sub Fail(stage)
  WriteText base & "fail.txt", Err.Description
  WScript.StdOut.WriteLine "FAIL " & stage
  WScript.Quit 2
End Sub

Function ReadText(path)
  Dim f
  Set f = fso.OpenTextFile(path, 1, False, -1)
  If f.AtEndOfStream Then
    ReadText = ""
  Else
    ReadText = f.ReadAll()
  End If
  f.Close
End Function

Sub WriteText(path, text)
  Dim f
  Set f = fso.CreateTextFile(path, True, True)
  f.Write text
  f.Close
End Sub

Function ParamValue(kind, text)
  Select Case kind
    Case "n": ParamValue = CDbl(Replace(text, ".", DecSep))
    Case "b": ParamValue = (text = "1")
    Case "d": ParamValue = DateSerial(CInt(Mid(text, 1, 4)), CInt(Mid(text, 6, 2)), CInt(Mid(text, 9, 2))) _
      + TimeSerial(CInt(Mid(text, 12, 2)), CInt(Mid(text, 15, 2)), CInt(Mid(text, 18, 2)))
    Case Else: ParamValue = text
  End Select
End Function

Sub SetParams(query, path)
  Dim rows, i, cells, lists, key
  Set lists = CreateObject("Scripting.Dictionary")
  rows = Split(Replace(ReadText(path), vbCr, ""), vbLf)
  For i = 0 To UBound(rows)
    If rows(i) <> "" Then
      cells = Split(rows(i), vbTab)
      If cells(1) = "l" Then
        If Not lists.Exists(cells(0)) Then lists.Add cells(0), session.NewObject("Array")
        lists.Item(cells(0)).Add ParamValue(cells(2), cells(3))
      Else
        query.SetParameter cells(0), ParamValue(cells(1), cells(2))
      End If
    End If
  Next
  For Each key In lists.Keys
    query.SetParameter key, lists.Item(key)
  Next
End Sub

Function Pad(n)
  Pad = Right("0" & n, 2)
End Function

Function JsonString(text)
  Dim s
  s = CStr(text)
  s = Replace(s, "\", "\\")
  s = Replace(s, """", "\""")
  s = Replace(s, vbCrLf, "\n")
  s = Replace(s, vbCr, "\n")
  s = Replace(s, vbLf, "\n")
  s = Replace(s, vbTab, "\t")
  JsonString = """" & s & """"
End Function

Function JsonValue(v)
  On Error Resume Next
  Select Case VarType(v)
    Case 0, 1
      JsonValue = "null"
    Case 2, 3, 4, 5, 6, 14, 16, 17, 18, 19, 20, 21
      JsonValue = Replace(CStr(v), DecSep, ".")
    Case 11
      If v Then JsonValue = "true" Else JsonValue = "false"
    Case 7
      If Year(v) < 1753 Then
        JsonValue = "null"
      Else
        JsonValue = """" & Year(v) & "-" & Pad(Month(v)) & "-" & Pad(Day(v)) & "T" & Pad(Hour(v)) & ":" & Pad(Minute(v)) & ":" & Pad(Second(v)) & """"
      End If
    Case 8
      JsonValue = JsonString(v)
    Case Else
      JsonValue = JsonString(session.String(v))
  End Select
  If Err.Number <> 0 Then JsonValue = "null"
  Err.Clear
End Function

Sub RunQuery(req)
  Dim query, result, cols, sel, n, k, i, limit, out
  Set query = session.NewObject("Query")
  query.Text = ReadText(req & "q.txt")
  SetParams query, req & "p.txt"
  limit = CLng(Trim(ReadText(req & "m.txt")))
  Set result = query.Execute()
  Set cols = result.Columns
  n = cols.Count()
  Set sel = result.Select()
  Set out = fso.CreateTextFile(req & "out.json", True, True)
  out.Write "{""total"":" & sel.Count() & ",""columns"":["
  For k = 0 To n - 1
    If k > 0 Then out.Write ","
    out.Write JsonString(cols.Get(k).Name)
  Next
  out.Write "],""rows"":["
  i = 0
  Do While i < limit
    If Not sel.Next() Then Exit Do
    If i > 0 Then out.Write ","
    out.Write "["
    For k = 0 To n - 1
      If k > 0 Then out.Write ","
      out.Write JsonValue(sel.Get(k))
    Next
    out.Write "]"
    i = i + 1
  Loop
  out.Write "]}"
  out.Close
End Sub

Function OneLine(text)
  OneLine = Replace(Replace(Replace(CStr(text), vbCr, " "), vbLf, " "), vbTab, " ")
End Function

Function MetaCollection(owner, name)
  On Error Resume Next
  Set MetaCollection = Nothing
  Select Case name
    Case "Constants": Set MetaCollection = owner.Constants
    Case "Catalogs": Set MetaCollection = owner.Catalogs
    Case "Documents": Set MetaCollection = owner.Documents
    Case "DocumentJournals": Set MetaCollection = owner.DocumentJournals
    Case "Enums": Set MetaCollection = owner.Enums
    Case "ChartsOfCharacteristicTypes": Set MetaCollection = owner.ChartsOfCharacteristicTypes
    Case "ChartsOfAccounts": Set MetaCollection = owner.ChartsOfAccounts
    Case "ChartsOfCalculationTypes": Set MetaCollection = owner.ChartsOfCalculationTypes
    Case "InformationRegisters": Set MetaCollection = owner.InformationRegisters
    Case "AccumulationRegisters": Set MetaCollection = owner.AccumulationRegisters
    Case "AccountingRegisters": Set MetaCollection = owner.AccountingRegisters
    Case "CalculationRegisters": Set MetaCollection = owner.CalculationRegisters
    Case "BusinessProcesses": Set MetaCollection = owner.BusinessProcesses
    Case "Tasks": Set MetaCollection = owner.Tasks
    Case "ExchangePlans": Set MetaCollection = owner.ExchangePlans
    Case "Attributes": Set MetaCollection = owner.Attributes
    Case "Dimensions": Set MetaCollection = owner.Dimensions
    Case "Resources": Set MetaCollection = owner.Resources
    Case "TabularSections": Set MetaCollection = owner.TabularSections
    Case "EnumValues": Set MetaCollection = owner.EnumValues
    Case "StandardAttributes": Set MetaCollection = owner.StandardAttributes
  End Select
  Err.Clear
End Function

Function TypeText(item)
  On Error Resume Next
  TypeText = ""
  TypeText = OneLine(session.String(item.Type))
  Err.Clear
End Function

Sub DumpMeta(req)
  Dim out, kind, coll, i, m
  Set out = fso.CreateTextFile(req & "out.txt", True, True)
  For Each kind In MetaKinds
    Set coll = MetaCollection(session.Metadata, kind)
    If Not coll Is Nothing Then
      For i = 0 To coll.Count() - 1
        Set m = coll.Get(i)
        out.WriteLine kind & vbTab & m.Name & vbTab & OneLine(m.Synonym)
      Next
    End If
  Next
  out.Close
End Sub

Sub DumpFields(out, kind, owner, coll)
  Dim i, item
  If coll Is Nothing Then Exit Sub
  For i = 0 To coll.Count() - 1
    Set item = coll.Get(i)
    out.WriteLine kind & vbTab & owner & vbTab & item.Name & vbTab & OneLine(item.Synonym) & vbTab & TypeText(item)
  Next
End Sub

Sub DumpStandard(out, m)
  Dim coll, item
  On Error Resume Next
  Set coll = MetaCollection(m, "StandardAttributes")
  If coll Is Nothing Then Exit Sub
  For Each item In coll
    out.WriteLine "standard" & vbTab & "" & vbTab & item.Name & vbTab & OneLine(item.Synonym) & vbTab & TypeText(item)
  Next
  Err.Clear
End Sub

Function FindMeta(name)
  On Error Resume Next
  Set FindMeta = Nothing
  Set FindMeta = session.Metadata.FindByFullName(name)
  Err.Clear
End Function

Sub Describe(req)
  Dim name, m, out, tables, i, t
  name = Trim(ReadText(req & "n.txt"))
  Set m = FindMeta(name)
  If m Is Nothing Then Err.Raise vbObjectError + 1, "onec-chat", "Объект метаданных не найден: " & name
  Set out = fso.CreateTextFile(req & "out.txt", True, True)
  out.WriteLine "object" & vbTab & m.FullName() & vbTab & OneLine(m.Synonym)
  DumpStandard out, m
  DumpFields out, "attribute", "", MetaCollection(m, "Attributes")
  DumpFields out, "dimension", "", MetaCollection(m, "Dimensions")
  DumpFields out, "resource", "", MetaCollection(m, "Resources")
  DumpFields out, "value", "", MetaCollection(m, "EnumValues")
  Set tables = MetaCollection(m, "TabularSections")
  If Not tables Is Nothing Then
    For i = 0 To tables.Count() - 1
      Set t = tables.Get(i)
      out.WriteLine "table" & vbTab & t.Name & vbTab & OneLine(t.Synonym)
      DumpFields out, "column", t.Name, MetaCollection(t, "Attributes")
    Next
  End If
  out.Close
End Sub
'''
