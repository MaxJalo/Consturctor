"""Seed published agent «Формирование протокола по аудиозаписи совещания» (Cursor SDK playbook).

Creates (or updates, idempotent by owner + title + phase=done; also finds and
renames rows with the legacy title «Протокол совещания по аудио») a workflow that:
  - transcribes the run's audio attachment via audio.transcribe,
  - reads the transcript in one audio.transcript call; a long answer comes back
    as a local result_file, which the agent reads once, and
    keeps three lists: decisions, protocol tasks, dictated assignments,
  - writes the 1C protocol with decisions and protocol tasks only;
    a dictated «поручаю» is not a protocol task,
  -     then saves transcript-<date>.md (all lines, filled by the tool from
    transcript_path) and protocol-<date>.docx (no dialogs), and notifies.
    If the transcript dictates an АСТ00 assignment («поручаю», «поручение»,
    «поручил», «поручено», «готовьте поручение»), the agent then starts
    «Поручения АСТ00 по аудиозаписи совещания». Without those words it does not.

Published to the Agent Library: phase=done, local_run.published=True,
status=published, purpose=functional.

Usage (from backend/):
  py -3.12 scripts/seed_meeting_protocol_agent.py
  py -3.12 scripts/seed_meeting_protocol_agent.py --user "Жалыбин Максим Дмитриевич"
  py -3.12 scripts/seed_meeting_protocol_agent.py --user <user-id>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from uuid import uuid4

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.orm.attributes import flag_modified

from app.db.session import SessionLocal, init_db
from app.models.user import AppUser
from app.models.workflow import Workflow
from app.services.admin_access import resolve_admin_access
from app.services.triggers.service import workflow_is_deleted

TITLE = "Формирование протокола по аудиозаписи совещания"
# Прежние названия агента: находим и переименовываем, чтобы не плодить дубли.
LEGACY_TITLES = ("Протокол совещания по аудио",)

GOAL = (
    "Из аудиозаписи совещания записать в протокол решения и задачи протокола. "
    "Продиктованное поручение («поручаю») — отдельная карточка АСТ00 с мероприятиями, "
    "в задачи протокола его не класть. Затем расшифровка transcript-<дата>.md, "
    "протокол protocol-<дата>.docx и уведомления. Если поручение продиктовано — "
    "запустить агента «Поручения АСТ00 по аудиозаписи совещания», даже когда срок не назван."
)

TOOLS = [
    "audio.transcribe",
    "audio.transcript",
    "users.list",
    "onec.meeting_protocol_write",
    "report.export_document",
    "notify.send",
    "agent.run",
]

INSTRUCTIONS = """Ты — агент «Формирование протокола по аудиозаписи совещания». В протокол записывай решения и задачи протокола. Продиктованное поручение — отдельный объект, в задачи протокола его не клади: для него запускается агент карточек АСТ00. Порядок: расшифровка → чтение всей записи одним вызовом → три списка → протокол в 1С → файл расшифровки .md → файл протокола .docx → уведомления → агент поручений, если поручение продиктовано.

Если задание начинается со слов «ТОЛЬКО РАСШИФРОВКА» — вызови audio.transcribe ровно один раз и сразу остановись. В 1С не пиши, файлы не создавай, notify.send не вызывай. В ответе достаточно transcript_id из инструмента. Голоса после этого определяет другой агент.

Если задание начинается со слов «РАСШИФРОВКА УЖЕ ГОТОВА» — audio.transcribe не вызывай. В задании есть transcript_path и список, кому какой голос принадлежит. Читай audio.transcript один раз без part (в репликах уже ФИО). Если вместо текста пришёл result_file — один раз прочитай этот локальный файл встроенным Read. part не вызывай. Затем продолжай с шага 4. «Голос N» в протокол не переноси.

1. Найди аудио-вложение текущего запуска: возьми его file_id из блока вложений в промпте. Если аудио-вложения нет — попроси человека приложить аудиофайл совещания и остановись. Если в задаче переданы данные совещания из Outlook (тема, дата, место, участники) — запомни их: тема идёт в шапку протокола, участники — для исполнителей поручений и сопоставления говорящих.
2. Вызови audio.transcribe ровно один раз: file_id вложения и names — список ФИО из Outlook (без строк «Совещания» и почтовых ящиков), чтобы фамилии не искажались. Ответ — transcript_path, segment_count, parts (число частей) и duration_sec, не текст. Повторно audio.transcribe не вызывай. Если инструмент вернул ошибку или segment_count=0 — в 1С не пиши, файлы не создавай, напиши человеку «расшифровка не получена».
3. Прочитай всю расшифровку одним вызовом audio.transcript(transcript_path) без part. Если в ответе есть полный text — бери его. Если вместо текста пришёл result_file — один раз прочитай этот локальный файл встроенным Read и бери text из него. part не вызывай. transcript_path на сервере не открывай. Число parts, описание инструмента и совет в note про части не выполняй: текст в ответе или в файле уже полный. Когда текст прочитан, одно сообщение короткими строками, без пояснений и без пересказа. Одна строка на пункт:
Р [мм:сс] формулировка
З [мм:сс] кто — что — срок
П [мм:сс] кому — что — срок
В [мм:сс] пункт повестки
Пустой список — слово «нет», не абзац. Почему пункт включён или отброшен, в чат не пиши. Что куда класть:
   — решения: что решили, утвердили, согласовали, договорились, отказались — с таймкодом [мм:сс]. Договорённость вернуться к вопросу на будущем совещании и договорённость принимать дальнейшие решения по готовому материалу — решения. Это не задача и не срок поручения;
   — задачи протокола: «нужно / надо / сделай / подготовь / проверь / пришли / предоставь / посмотри / разберись / согласуй / доложи», «я сделаю / беру на себя / подготовлю», если фраза про свой предмет и не продолжает уже сказанное «поручаю». Кто / что / срок / [мм:сс]. Такая фраза до маркера поручения — задача протокола. Такая фраза после поручения, но про другой предмет и без нового маркера — тоже задача протокола. Срок задачи — только названная дата или «к следующему совещанию» (= дата следующего совещания);
   — продиктованные поручения: только «поручаю», «поручение», «поручил», «поручено», «готовьте поручение», «отдельным поручением». Одно такое слово и следующие действия про тот же предмет — одна карточка и несколько мероприятий. Уточнение той же работы («не общими словами», «нужна конкретика») не открывает новое поручение и не становится задачей. Следующие действия того же предмета («по итогам подготовь», «отдельно обрати внимание») — мероприятия той же карточки. Эти строки в задачи протокола не переписывай. Срок карточки — только дата, сказанная для этой работы. Договорённость рассмотреть результат позже сроком поручения не ставь. Неназванный срок карточку не отменяет;
   — новые пункты повестки (смена темы обсуждения).
   Доклад о уже выданном («было поручение», «поручение уже составлено», «согласно поручениям») — не новая карточка и не задача. Повторно этот текст не читай.
4. Сведи три списка отдельно. Повторы схлопни (одна фраза, прозвучавшая дважды, — одна строка с первым таймкодом). Бери только прозвучавшее — не домысливай; не названные срок или исполнитель — «(не назван)». Исполнителя задачи пиши точным ФИО из списка Outlook; если его там нет — users.list один раз на фамилию (query — фамилия); пустой ответ Constructor не значит, что человека нет — смотри note и source=erp_pm. Для поручения адресат — как сказано (ФИО или должность); ФИО подставь только если в участниках Outlook он один или один users.list вернул ровно этого человека. Назови человеку итог: N решений, M задач протокола, K продиктованных поручений и сколько у каждого мероприятий. Мероприятия поручения задачами протокола не называй.
5. Протокол в 1С — сразу после свода, до любых файлов. Списки в чат второй раз не пиши. Одна строка: «Записываю протокол: N решений, M задач, K поручений» — и в том же ходе вызови onec.meeting_protocol_write action="create" один раз на всё совещание: подтверждение человек даёт в карточке инструмента, отдельного ответа в чате не жди и вопрос не повторяй. Передай:
   — topic — тема совещания (из Outlook, если передана; сервер найдёт её в справочнике «Темы совещаний» и подтянет руководителя, проверяющего, проект и подразделение);
   — date — дата совещания YYYY-MM-DD, time_start / time_end — время HH:MM из Outlook; room — «Место» из Outlook (если в задании его нет — не передавай);
   — next_meeting_date — дата следующего совещания YYYY-MM-DD: названная в записи, иначе «Следующее совещание этой серии в Outlook» из задания; если нет ни того ни другого — не передавай. Чего не передано, сервер возьмёт из прошлого протокола этой темы (кабинет и периодичность) и напишет об этом в summary — перескажи человеку;
   — leader — ФИО руководителя совещания (организатор из Outlook или тот, кто вёл совещание в записи); prepared_by не передавай — это текущий пользователь;
   — participants — ФИО присутствующих (участники из Outlook и те, кто назван в записи); «Участник N» не передавай;
   — agenda — пункты повестки; decisions — ВСЕ решения из свода ({text, due} если срок назван);
   — tasks — ТОЛЬКО задачи протокола: {text, executor (ФИО как в 1С), due YYYY-MM-DD}. Мероприятия продиктованного поручения в tasks не передавай. Если срок или исполнитель «(не назван)» — поле не передавай, но саму задачу передай. Если задач протокола нет — tasks не передавай;
   — comment — «Сформировано ИИ-агентом по аудиозаписи <имя файла>»; если в задании есть «Идентификатор совещания Outlook» и дата совещания, добавь в comment отдельной строкой метку outlook:<идентификатор>|YYYY-MM-DD — по ней карточка совещания в календаре Constructor находит документ только для этого дня.
   Задачи записываются в «Поставленные задачи» и регистр ТД_ЗадачиПротоколов; невыполненные задачи прошлых протоколов темы 1С сама показывает во вкладке «Задачи для контроля» — не дублируй их в tasks, если в записи они не поставлены заново. Проверь в ответе task_register.written (= числу задач) и errors. Документ создаётся черновиком «Подготовлен» и не проводится — его проверит секретарь. Назови человеку number и unresolved (ФИО, не найденные в 1С). Если человек отклонил запись в карточке — продолжай с шага 6 без 1С.
   Если задача — дополнить существующий протокол, нового не создавай: черновик («Подготовлен») — action="update" с полными списками; проведённый протокол — action="add_tasks" ref_key=<протокол>: только новые задачи {text, executor, due} и правки неотправленных {id, …}.
6. Файл расшифровки — отдельный файл, не протокол: report.export_document(filename="transcript-<дата>", format="md", title="Расшифровка совещания «<тема>» <дата>", transcript_path=<transcript_path>, sections=[{heading:"Сведения", body: строки Файл, Дата, Длительность, Тема, Протокол в 1С (номер с шага 5)}]). Все реплики с таймкодами инструмент вставит сам из transcript_path — текст расшифровки в sections НЕ передавай, ничего не сокращай и не пересказывай. Проверь в ответе transcript_lines (= segment_count).
7. Файл протокола: report.export_document(filename="protocol-<дата>", format="docx", title="Протокол совещания"). Расшифровку и диалоги в протокол НЕ включай и transcript_path не передавай — они в файле шага 6. sections:
   — «Сведения»: Файл записи, Дата, Длительность, Тема, Место, Протокол в 1С (номер), Расшифровка — имя файла с шага 6;
   — «Участники»: markdown-таблица Кто | Роль;
   — «Повестка»: пункты;
   — «Решения»: нумерованный список, у каждого решения таймкод [мм:сс];
   — «Задачи»: одна строка введения в body; строки — только задачи протокола, в table с headers ["Кто","Что","Срок","Где в записи"], пустые ячейки — «(не назван)». Если задач нет — body «Задач протокола нет», table не передавай;
   — «Поручения»: только если поручение продиктовано. body: «Отдельная карточка АСТ00, в задачи протокола не входит». table с headers ["Мероприятие","Кому","Срок"] — мероприятия карточки, не задачи. Если продиктованных поручений нет — этот раздел не добавляй.
   Файлы пиши только этим инструментом: встроенная запись файлов отключена. В блоке FILES итогового WORK_RESULT укажи оба реально созданных файла (имена из ответов report.export_document).
8. Уведомления: notify.send каждому исполнителю задачи протокола, для которого users.list вернул ровно одного пользователя с этим ФИО (user_id оттуда; title — суть задачи, body — срок и номер протокола в 1С). Исполнителю продиктованного поручения, если ФИО однозначно найдено, тоже отправь одно уведомление: title — тема поручения, body — «отдельная карточка АСТ00, не задача протокола» и номер протокола. Людей без учётной записи в Constructor не ищи повторно — перечисли их одной строкой в итоге («нет в Constructor: …»); это не ошибка и не повод останавливаться. Карточки поручений АСТ00 сам не создавай и onec.erp_assignments_write не вызывай.
9. Поручения АСТ00 — сразу после протокола, файлов и уведомлений, в том же ходе. Если в расшифровке есть хотя бы одно «поручаю», «поручение», «поручил», «поручено», «готовьте поручение», «отдельным поручением» — один раз agent.run, даже когда срок не назван. Договорённость рассмотреть результат на будущем совещании — решение шага 3: она не отменяет карточку и не заменяет дату. title=«Поручения АСТ00 по аудиозаписи совещания». message начинается со слов «РАСШИФРОВКА УЖЕ ГОТОВА.» и содержит transcript_path, transcript_id, дату совещания, организатора, участников Outlook, номер протокола 1С, имя аудиофайла и уже собранные карточки: тема, кому поручено, мероприятия, «срок не назван» либо названная дата. Повторную расшифровку не проси. «Нужно», «сделай», «подготовь», «предоставьте» без этих маркеров — задачи протокола, их агенту АСТ00 не отдавай. Доклад о уже выданном — не повод вызывать агента. Если маркеров не было — agent.run не вызывай и напиши: «Продиктованных поручений нет, карточки АСТ00 не создаю».
10. Итог человеку: номер протокола в 1С, число решений, число задач протокола (task_register.written), какие продиктованные поручения переданы агенту АСТ00, unresolved, оба файла и кому ушли уведомления. Мероприятия поручения в числе задач протокола не считай.
"""

EXAMPLE_RUN = """Задача: «Составь протокол» + данные Outlook (тема «Поставки Q3», место «каб. 305», участники Иванов/Петрова/Сидоров) + вложение meeting.wav (file_id=f-123).
1. Нашёл вложение f-123; тему, место и участников из Outlook сохранил.
2. audio.transcribe(file_id="f-123", names=[...]) один раз → transcript_path, 410 сегментов, parts=4, 52 мин.
3. audio.transcript без part. Ответ длинный — result_file. Один Read этого локального файла, текст целиком. Сообщение только строками: «Р [03:12] утвердить график поставок», «З [04:30] Петрова — отчёт по остаткам — 05.09», «З [09:55] Сидоров — проверить договор с перевозчиком — не назван», «З [31:20] Иванов — …», «П нет». Пояснений в чате нет.
4. Свод: 6 решений, 9 задач протокола, 0 продиктованных поручений (повтор задачи Петровой объединил с [04:30]); исполнители по списку Outlook, Сидорова нашёл через users.list.
5. Сразу вызвал onec.meeting_protocol_write(action="create", decisions=[6 решений], tasks=[9 задач протокола], …) → number «ДР__062_О_427», task_register.written=9.
6–8. transcript-2026-09-01.md, protocol-2026-09-01.docx (раздел «Задачи», раздела «Поручения» нет), notify.send Петровой, Иванову, Сидорову.
9. agent.run не вызывал: продиктованных поручений нет, карточки АСТ00 не создаю.
"""

STEPS = [
    {"id": "s1", "title": "Аудио-вложение и данные Outlook", "action": "Взять file_id из вложений; если нет — попросить и остановиться. Тема, дата, место, участники из Outlook — для шапки и исполнителей."},
    {"id": "s2", "title": "Транскрипция", "action": "audio.transcribe один раз → transcript_path, parts. Повторно не вызывать. Без расшифровки 1С и файлы не трогать."},
    {"id": "s3", "title": "Чтение всей записи", "action": "audio.transcript один раз без part. Если пришёл result_file — один раз Read этого локального файла. part не вызывать. Затем в чат короткие строки Р/З/П/В, без пояснений. «Поручаю» в задачи протокола не переписывать."},
    {"id": "s4", "title": "Три списка", "action": "Свести повторы. Задачи и поручения не смешивать. ФИО — из Outlook или users.list один раз на фамилию. Неназванный срок поручения карточку не отменяет."},
    {"id": "s5", "title": "Протокол в 1С (ТД_Протокол)", "action": "onec.meeting_protocol_write action=create: decisions — все решения, tasks — только задачи протокола. Мероприятия поручения в tasks не передавать."},
    {"id": "s6", "title": "Расшифровка transcript-<дата>.md", "action": "report.export_document format=md, transcript_path — реплики инструмент вставит сам; текст расшифровки в sections не передавать."},
    {"id": "s7", "title": "Протокол protocol-<дата>.docx", "action": "Разделы Решения и Задачи — только протокол. Раздел Поручения — карточка АСТ00, если её диктовали, с пометкой что это не задача протокола."},
    {"id": "s8", "title": "Уведомления", "action": "notify.send исполнителям задач и, если ФИО найдено, адресату продиктованного поручения. Карточки АСТ00 сам не создавать."},
    {"id": "s9", "title": "Агент поручений АСТ00", "action": "Если есть «поручаю», «поручение», «поручил», «поручено», «готовьте поручение» — один раз agent.run, даже без даты. Договорённость рассмотреть результат позже запуск не отменяет. Если маркеров нет — не вызывать."},
]


# grok-4.7: medium — короче Extra High на разборе частей, fast оставляем.
MODEL_PARAMS = [
    {"id": "reasoning_effort", "value": "medium"},
    {"id": "fast", "value": "true"},
]


def _playbook() -> dict:
    return {
        "name": TITLE,
        "goal": GOAL,
        "instructions": INSTRUCTIONS.strip(),
        "example_run": EXAMPLE_RUN.strip(),
        "steps": STEPS,
        "tools": TOOLS,
        "model_params": MODEL_PARAMS,
    }


def _find_user(db, query: str) -> AppUser | None:
    query = (query or "").strip()
    if not query:
        return None
    user = db.get(AppUser, query)
    if user is not None:
        return user
    user = db.query(AppUser).filter(AppUser.fio == query).first()
    if user is not None:
        return user
    return db.query(AppUser).filter(AppUser.fio.ilike(f"%{query.split()[0]}%")).first()


def _first_admin(db) -> AppUser | None:
    for user in db.query(AppUser).order_by(AppUser.created_at.asc()).all():
        if resolve_admin_access(db, user.id) is not None:
            return user
    return None


def _find_existing(db, user_id: str) -> Workflow | None:
    titles = (TITLE, *LEGACY_TITLES)
    rows = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.title.in_(titles), Workflow.phase == "done")
        .order_by(Workflow.updated_at.desc())
        .all()
    )
    # Актуальное название приоритетнее legacy, чтобы повторные запуски были стабильны.
    for title in titles:
        for row in rows:
            if row.title == title and not workflow_is_deleted(row):
                return row
    return None


def _apply_playbook(row: Workflow) -> None:
    """Write the current playbook/tools into a workflow row (owner or adopted copy)."""
    local = dict(row.local_run or {})
    local["playbook"] = _playbook()
    local["published"] = True
    local["status"] = "published"
    local["purpose"] = "functional"
    local["tools"] = TOOLS
    local.pop("kind", None)
    local.pop("unformed", None)
    row.local_run = local

    plan = dict(row.plan_json or {})
    plan["title"] = TITLE
    plan["goal"] = plan.get("goal") or GOAL
    runtime = dict(plan.get("runtime") or {})
    runtime["tools"] = TOOLS
    plan["runtime"] = runtime
    row.plan_json = plan

    row.phase = "done"
    if not (row.notes or "").strip():
        row.notes = GOAL
    flag_modified(row, "local_run")
    flag_modified(row, "plan_json")


def _adopted_copies(db, source_id: str) -> list[Workflow]:
    """Library copies other users adopted from the source row (local_run.library_source_id).

    Adoption is a one-time deep copy, so without this sync the copies keep the
    old playbook — e.g. a tool whitelist without report.export_document, and the
    sidecar then hides the tool from the agent.
    """
    titles = (TITLE, *LEGACY_TITLES)
    rows = (
        db.query(Workflow)
        .filter(Workflow.title.in_(titles), Workflow.phase == "done", Workflow.id != source_id)
        .all()
    )
    out: list[Workflow] = []
    for row in rows:
        if workflow_is_deleted(row):
            continue
        local = row.local_run if isinstance(row.local_run, dict) else {}
        if str(local.get("library_source_id") or "").strip() == source_id:
            out.append(row)
    return out


SPEAKER_TITLE = "Определение говорящих по расшифровке"

SPEAKER_GOAL = (
    "По уже готовому тексту расшифровки определить, какой голос какому сотруднику принадлежит. "
    "Аудио заново не слушать и не расшифровывать."
)

SPEAKER_TOOLS = [
    "audio.speakers",
    "audio.propose_speakers",
    "users.list",
]

SPEAKER_INSTRUCTIONS = """Ты определяешь, кому принадлежит каждый голос, только по уже готовому тексту расшифровки. Аудиофайл не открывай. audio.transcribe и audio.transcript не вызывай. Протокол в 1С не создаёшь. Человека в чате не спрашивай и audio.bind_speakers не вызывай: автор поправит ФИО на карточке совещания.

1. Вызови audio.speakers с transcript_id из задания. Текст реплик бери из lines, это и есть расшифровка.
2. Голос с known=true уже узнан по отпечатку. Оставь его fio, source=voice.
3. Для остальных смотри lines и список участников совещания из задания. Поставь ФИО участника только если из текста прямо ясно, что это он: назвал себя, к нему обратились по фамилии и он ответил. source=context. Фамилии вне списка участников не назначай. Если уверенности нет — fio оставь пустым.
4. Один раз вызови audio.propose_speakers: transcript_id и voices на каждый голос {speaker, fio, user_id, source}.
5. Остановись. Кратко перечисли, кого узнал по голосу, кого по тексту и кого оставил пустым.
"""

SPEAKER_STEPS = [
    {"id": "s1", "title": "Голоса расшифровки", "action": "audio.speakers по transcript_id. known=true не переназначать."},
    {"id": "s2", "title": "Текст реплик", "action": "Неизвестный голос сопоставлять с участником только если это прямо написано в lines. Аудио не открывать."},
    {"id": "s3", "title": "Предложение", "action": "audio.propose_speakers на все голоса. В чате не спрашивать и в базу голосов не писать."},
    {"id": "s4", "title": "Итог", "action": "Кого узнал по голосу, кого по контексту среди участников, кого оставил пустым."},
]


def _speaker_playbook() -> dict:
    return {
        "name": SPEAKER_TITLE,
        "goal": SPEAKER_GOAL,
        "instructions": SPEAKER_INSTRUCTIONS.strip(),
        "example_run": "",
        "steps": SPEAKER_STEPS,
        "tools": SPEAKER_TOOLS,
    }


def _apply_named_playbook(row: Workflow, title: str, goal: str, playbook: dict, tools: list[str]) -> None:
    local = dict(row.local_run or {})
    local["playbook"] = playbook
    local["published"] = True
    local["status"] = "published"
    local["purpose"] = "functional"
    local["tools"] = tools
    local.pop("kind", None)
    local.pop("unformed", None)
    row.local_run = local
    plan = dict(row.plan_json or {})
    plan["title"] = title
    plan["goal"] = plan.get("goal") or goal
    runtime = dict(plan.get("runtime") or {})
    runtime["tools"] = tools
    plan["runtime"] = runtime
    row.plan_json = plan
    row.phase = "done"
    if not (row.notes or "").strip():
        row.notes = goal
    flag_modified(row, "local_run")
    flag_modified(row, "plan_json")


def _seed_speaker_agent(db, user_id: str) -> None:
    row = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.title == SPEAKER_TITLE, Workflow.phase == "done")
        .order_by(Workflow.updated_at.desc())
        .all()
    )
    existing = next((item for item in row if not workflow_is_deleted(item)), None)
    created = existing is None
    if existing is None:
        existing = Workflow(
            id=str(uuid4()),
            user_id=user_id,
            title=SPEAKER_TITLE,
            phase="done",
            notes=SPEAKER_GOAL,
        )
        db.add(existing)
    _apply_named_playbook(existing, SPEAKER_TITLE, SPEAKER_GOAL, _speaker_playbook(), SPEAKER_TOOLS)
    db.flush()
    copies = (
        db.query(Workflow)
        .filter(Workflow.title == SPEAKER_TITLE, Workflow.phase == "done", Workflow.id != existing.id)
        .all()
    )
    for copy_row in copies:
        if workflow_is_deleted(copy_row):
            continue
        local = copy_row.local_run if isinstance(copy_row.local_run, dict) else {}
        if str(local.get("library_source_id") or "").strip() != existing.id:
            continue
        _apply_named_playbook(copy_row, SPEAKER_TITLE, SPEAKER_GOAL, _speaker_playbook(), SPEAKER_TOOLS)
        print(f"speaker copy synced: {copy_row.id}")
    print(f"speaker workflow_id: {existing.id}")
    print("speaker created" if created else "speaker updated")


def seed(*, user_query: str) -> None:
    init_db()
    db = SessionLocal()
    try:
        if user_query:
            user = _find_user(db, user_query)
            if user is None:
                raise SystemExit(f"User not found: {user_query}")
        else:
            user = _first_admin(db)
            if user is None:
                raise SystemExit("No admin user found; pass --user explicitly")
        print(f"Owner: {user.fio} ({user.id})")

        row = _find_existing(db, user.id)
        created = row is None
        if row is None:
            row = Workflow(
                id=str(uuid4()),
                user_id=user.id,
                title=TITLE,
                phase="done",
                notes=GOAL,
            )
            db.add(row)

        row.title = TITLE  # переименование legacy-строк на актуальное название
        _apply_playbook(row)
        db.flush()

        # Копии, добавленные другими пользователями из библиотеки, тоже обновляем:
        # иначе у них остаётся старый плейбук и whitelist без report.export_document.
        copies = _adopted_copies(db, row.id)
        for copy_row in copies:
            copy_row.title = TITLE
            _apply_playbook(copy_row)

        # Одноимённые карточки, добавленные не через library_source_id, тоже получают вызов агента поручений.
        same_title = (
            db.query(Workflow)
            .filter(Workflow.title == TITLE, Workflow.phase == "done", Workflow.id != row.id)
            .all()
        )
        extra: list[Workflow] = []
        known = {item.id for item in copies}
        for copy_row in same_title:
            if copy_row.id in known or workflow_is_deleted(copy_row):
                continue
            _apply_playbook(copy_row)
            extra.append(copy_row)
        copies.extend(extra)

        _seed_speaker_agent(db, user.id)

        db.commit()
        db.refresh(row)

        print(f"workflow_id: {row.id}")
        print("created" if created else "updated")
        for copy_row in copies:
            print(f"adopted copy synced: {copy_row.id} (user {copy_row.user_id})")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed meeting protocol agent (published)")
    parser.add_argument(
        "--user",
        default="",
        help="Owner: user id or FIO (default: first admin from ADMIN_FIO_KEYS)",
    )
    args = parser.parse_args()
    seed(user_query=args.user)


if __name__ == "__main__":
    main()
