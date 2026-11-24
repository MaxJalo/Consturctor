"""Seed published agent «Проверка поручений к закрытию» (Cursor SDK playbook).

Creates (or updates, idempotent by owner + title + phase=done) a workflow that:
  - reads open АСТ00 assignments with lines and files from 1C ERP (onec.erp_assignments),
  - downloads and reads the artifacts from the «Файлы» tab (onec.download_artifact,
    office.read_file, excel.read_workbook), one file at a time and with a page limit,
  - reads each assignment card (onec.docflow_assignment_card): tasks already carry
    performer, statement, state, reply and their own files, as on the registry screen,
  - grades every task, including ones the author already accepted, as can-close /
    return-for-rework / not-done: each clause of the task text must be in the
    comment or file (a report on a neighbouring topic is not enough),
  - saves the result as Проверка_артефактов_АСТ00_<date>.docx via report.export_document,
    written in parts (append) so the per-task section is not lost.

Read-only for 1C: the agent never changes assignment status.

Published to the Agent Library: phase=done, local_run.published=True,
status=published, purpose=functional.

The agent belongs to Ильченко Е.А. and runs on her computer (Orchestrator).
Agents never run on the server.

Usage (from backend/):
  py -3.12 scripts/seed_assignment_closure_agent.py
  py -3.12 scripts/seed_assignment_closure_agent.py --user <user-id>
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
from app.services.triggers.service import workflow_is_deleted

TITLE = "Проверка поручений к закрытию"
OWNER_FIO = "Ильченко Екатерина Александровна"
OWNER_USER_ID = "A2DCC949FEDEC70D40318ABA83C618F4"

GOAL = (
    "Проверить незакрытые поручения АСТ00 в 1С ERP: по файлам во вкладке «Файлы» "
    "оценить, есть ли основания для закрытия, и выдать отчёт Word "
    "«Проверка артефактов по незакрытым поручениям АСТ00»."
)

TOOLS = [
    "onec.erp_assignments",
    "onec.docflow_assignment_card",
    "onec.download_artifact",
    "office.read_file",
    "excel.read_workbook",
    "report.export_document",
    "report.closure_check",
    "users.current",
]

# Extra High пишет итог по 30+ задачам дольше лимита запуска; High хватает для сверки файлов.
MODEL_PARAMS = [
    {"id": "reasoning_effort", "value": "high"},
    {"id": "fast", "value": "true"},
]

INSTRUCTIONS = """Ты — агент «Проверка поручений к закрытию». Проверь поручения журнала АСТ00 в 1С ERP и выдай отчёт Word. В 1С ничего не меняй: статусы поручений не трогай, только читай. Закрытые из action=reviewed (numbers и closed_numbers) не перечитывай. Незакрытые проверяй заново, даже если отчёт по ним уже есть (open_numbers): новый отчёт заменяет предыдущий.

Как устроено поручение. Список номеров берёшь из журнала. Задачи, ответ исполнителя и файлы — только из onec.docflow_assignment_card, это та же карточка, что на экране реестра. У каждой задачи там уже есть исполнитель, постановка (title), стадия (state), ответ (result) и свои файлы (files): файл лежит на задаче того, кто его загрузил. Не переноси файл одной задачи на другую. Мероприятия (assignment.lines) — то, по чему ставятся задачи. Задачу сверяй с её постановкой (title) и с её комментарием и файлами. Поручение можно закрыть, только когда автор принял все задачи и по каждой из них вердикт «Можно закрывать».

1. Период и список. Сначала вызови onec.erp_assignments action="reviewed". numbers и closed_numbers — закрытые поручения: их не читай и не проверяй снова. open_numbers — незакрытые, у которых отчёт уже есть: их проверь заново. Затем журнал: action="list" с only_open=false, include_files=false, include_tasks=false, include_last_day=false, limit=100 и date_from / date_to, если период передан. Пропускай только номер из closed_numbers. Из списка нужны number и ref_key. Задачи ДО из list не читай.
2. Карточка. На каждый проверяемый ref_key — один вызов onec.docflow_assignment_card(ref_key=...). Пароль не передавай. В ответе:
   — assignment: number, date, status, topic, basis, reporter, due, overdue, lines (мероприятия);
   — tasks: задачи по порядку. performer, title (постановка; пустой title так и пиши), state («у исполнителя, не выполнено», «исполнитель отчитался, ждёт проверки», «возвращено на доработку», «принято проверяющим» и др.), result (ответ исполнителя), begin, due, returns, files (только этой задачи: id, name, extension, created), history, open_check_task_id / open_check_step / open_check_name, open_execute_task_id;
   — files: вложения поручения, которые ни к одной задаче не относятся. Упомяни их в строке «Файлы» и не считай результатом чужой задачи;
   — docflow_summary: total, accepted, open_tasks, all_accepted, executors_without_tasks.
   Если есть docflow_note — видны только открытые задачи из прошлой выгрузки, выполненных нет: так и напиши, не выдумывай закрытые. Если 1С не ответила — один повтор этой карточки; снова ошибка — напиши человеку «1С недоступна» и остановись, отчёт не создавай.
3. Отбор файлов. По каждому поручению разбирай files задач (tasks[].files), не общую кучу:
   — дубли (одинаковые name и size) читай один раз;
   — «Лист Microsoft Excel» и сканы, созданные в день регистрации поручения (created в дату поручения), обычно бланк самого поручения — прочитай один такой файл на всё поручение, чтобы подтвердить, остальные не открывай;
   — .epf, .zip и прочие нечитаемые — не скачивай, только упомяни в отчёте;
   — закрытое поручение и уже принятая автором задача разбираются так же, как открытые. Приёмка автора не заменяет разбор: прочитай результат (комментарий исполнителя и файлы задачи). Файлы не пропускай только потому, что статус «Принято» или all_accepted.
4. Чтение артефактов. Для отобранного файла задачи: onec.download_artifact(file_id=id файла) → saved_path; затем по расширению: doc/docx/pdf/pptx/jpg/png — office.read_file(filename=saved_path, max_pages=20, max_chars=24000); xlsx — excel.read_workbook(filename=saved_path). Это файл-результат: его нужно видеть целиком, а не первые абзацы. Если ответ обрезан на «…», повтори чтение с max_chars=48000 и не решай по непрочитанному хвосту. Читай по одному файлу за раз, не больше 3 файлов на поручение и не больше 25 файлов за запуск; сканы — не больше 2 страниц на файл. Встроенные Read / Grep / Glob для этих файлов не используй. Из каждого файла выпиши, какие предметы постановки в тексте есть и каких нет, с короткой цитатой.
5. Вердикт по каждой задаче tasks карточки — ровно один из трёх, дословно. Сначала разбей title на предметы (части через «и», запятую, перечисление) и сверь каждый с текстом result и прочитанного файла. Предмет закрыт, только если его можно процитировать. Соседняя тема предмет не закрывает.
   Пример. Постановка: «определить правила сертификации двигателей, БПЛА и пилотируемых аппаратов и профильные центры». Вложен доклад о маршрутах сертификации (ФАП, АП, беспилотные суда) и глава об испытательных организациях, а сами профильные центры в тексте не названы. Вердикт задачи — «Вернуть на доработку», не «Можно закрывать»: в докладе нет центров из постановки. Поручение из-за этого не закрывать.
   — «Можно закрывать» — каждый предмет постановки есть в комментарии или файле этой задачи (перечень, дата, номер, утверждение, подпись, отправка). Приёмка автора — отдельный факт: напиши, что именно он принял. Пустой перенос, «выполнено» без содержания и файл, который закрывает только часть постановки, — не «Можно закрывать», даже если автор задачу уже принял.
   — «Вернуть на доработку» — исполнитель уже отчитался (комментарий, файл этой задачи, state «исполнитель отчитался, ждёт проверки» или задача ещё «у исполнителя», но ответ и файл уже есть), а постановка закрыта не целиком: нет одного из предметов, черновик, нет подписи, отчёт без сути («выполнено», «сделано»), документ фиксирует проблему. В comment назови, какого предмета нет.
   — «Не выполнено» — исполнитель не отчитался по постановке: нет комментария и нет файла по задаче, она ещё у него. Комментарий проверяющего и перенос срока отчётом исполнителя не считаются. Срок прошёл — всё равно «Не выполнено».
   К каждому вердикту — развёрнутое заключение в comment, 4–6 предложений. Напиши: что исполнитель ответил (result) и какие файлы лежат на этой задаче, что сделал проверяющий (принял, вернул, перенёс срок — дата и кто), чего не хватает до постановки. Title в comment не повторяй: постановка уже стоит отдельной строкой «Что поручено». Не сжимай до «автор принял» или «отчёт пуст». Не оставляй comment пустым и не пиши общих фраз вроде «приложите подтверждение».
   Что поручено — только title этой задачи. Если title пустой — напиши «текст задачи в ДО не заполнен», не подставляй result, history и строки «ДД.ММ.ГГГГ, ФИО. Задача выполнена». Комментарии и переносы идут в comment. Смотри только result, history и files этой задачи. Файл другой задачи и files карточки, не привязанные к ней, результатом не считаются. Бланк поручения и копия основания результатом не считаются.
   Предлагаемое действие (в 1С ничего не делай, только предложи):
   — «Можно закрывать» и есть open_check_task_id — action close, advice «Закрыть задачу»;
   — «Вернуть на доработку» и есть open_check_task_id — action return, advice «Вернуть на доработку»; comment уйдёт исполнителю и назовёт, какого предмета постановки нет в файле;
   — «Вернуть на доработку», а open_check_task_id нет (задача ещё у исполнителя, но файл уже вложен) — advice «Вернуть на доработку», без action;
   — «Можно закрывать» и state «принято проверяющим» — advice «Уже принято», без action;
   — «Не выполнено» — advice «Ждать исполнителя» (срок прошёл — «Ждать исполнителя, срок прошёл»), open_task_id если есть.
6. Общий вывод по поручению. Закрыть можно, только когда автор принял все задачи и ни одна не возвращена на доработку: артефакт или комментарий каждой задачи закрывает её постановку.
   — «Можно закрыть» — docflow_summary.all_accepted и у каждой задачи вердикт «Можно закрывать»;
   — «Нельзя закрыть — выполнено частично» — есть задачи «Можно закрывать» или «Вернуть на доработку», но закрыть нельзя: автор принял не все или хотя бы в одном файле нет предмета постановки;
   — «Нельзя закрыть — нет оснований» — все задачи «Не выполнено» или задач в ДО нет.
   Обоснование — 1–3 предложения: сколько задач принято из скольких, у кого открыты и чего не хватает. Если executors_without_tasks не пуст — добавь «У <ФИО> нет задачи в ДО».
7. Отчёт Word пиши частями: один огромный вызов обрывается, и раздел задач теряется. Все вызовы report.export_document — с одним и тем же filename="Проверка_артефактов_АСТ00_<сегодня YYYY-MM-DD>", format="docx".
   Первый вызов (без append): title="Проверка артефактов по незакрытым поручениям АСТ00", kpis, summary и sections=[«Вывод по поручениям»].
   Затем append=true, по 3 поручения за вызов, пока не опишешь все: sections=[{heading:"Задачи: <номер>, <номер>, <номер>", body: блоки этих поручений, как описано ниже для «Задачи поручений»}]. Не пропускай поручения. Сразу после каждого такого вызова сохрани эти же 3 поручения для реестра через report.closure_check (шаг 9).
   Структура:
   — kpis: [{label:"Всего открытых", value}, {label:"Можно закрыть", value}, {label:"Выполнено частично", value}, {label:"Нет оснований", value}, {label:"Просрочено", value}, {label:"Без задач в ДО", value}] — посчитай по общим выводам, полю overdue и docflow_summary.total = 0;
   — summary: «Дата: <сегодня>. Источник: 1С ERP, Document_ТД_Поручения (серия АСТ00, статусы «Создано» и «В работе», N поручений), вкладка «Файлы» каждого поручения и задачи исполнителей в 1С:Документооборот. Период: <период или «все открытые»>. Поручение готово к закрытию, когда автор принял все его задачи в Документообороте и файл или комментарий каждой задачи закрывает постановку целиком.» (+ « Задачи ДО — только открытые, из последней выгрузки.», если был docflow_note);
   — sections[0] heading «Вывод по поручениям», body — markdown-таблица с колонками | Номер | Тема | Срок | Просрочка | Исполнители | Задач принято | Вывод | Обоснование |, по строке на поручение; «Задач принято» — «2 из 3»; порядок: «Можно закрыть», «Нельзя закрыть — выполнено частично», «Нельзя закрыть — нет оснований», внутри — по номеру по убыванию. Срок — ДД.ММ.ГГГГ или «не задан»; Просрочка — «да» / «нет»; Исполнители — фамилии И.О. исполнителей задач;
   — «Задачи поручений» (разделы append) — по каждому поручению в том же порядке: строка «### <номер> от <ДД.ММ.ГГГГ> — <тема>», строка «**Статус:** <статус>; срок <срок>; докладчик <ФИО>; **вывод:** <общий вывод>», строка «Основание: <basis>» (если это не GUID), строка «**Мероприятия:** 1) <текст>; 2) <текст>» (до 100 символов на пункт), по каждой задаче отдельный блок на всю ширину страницы, без таблицы: длинное заключение в узкой колонке не читается. Блок строго такой, с пустой строкой между блоками:
#### <n>. <ФИО> — <вердикт>
**Задача в ДО:** <state>; «возвратов: N», если returns > 0; срок <due>
**Что поручено:** <title>
**Заключение:** <comment>
Вердикт в заголовке — дословно «Можно закрывать», «Вернуть на доработку» или «Не выполнено». n — порядковый номер. «Задача в ДО» — state и срок due. Заключение — comment и не повторяет title, затем строка «**Исполнители без задач в ДО:** …», если такие есть, и строка «**Файлы:** имя.расширение (ДД.ММ.ГГГГ); …» или «**Файлы:** нет».
   Текст пиши полностью, без сокращений и без «…». Файл пиши только этим инструментом.
8. Итог человеку в чате — коротко: одна строка сводки (сколько поручений проверено, сколько можно закрыть и их номера), затем по строке на поручение «<номер> — <общий вывод> (принято N из M задач)». Задачи по отдельности в чат не выписывай: они уже в Word и в реестре поручений (шаг 9). Имя файла — из ответа последнего вызова report.export_document. В блоке FILES итогового WORK_RESULT укажи только этот файл.
9. Разбор для реестра поручений — инструментом report.closure_check, по ходу работы, а не в ответе. По нему реестр покажет вывод по каждому поручению и его задачам, а у задач — кнопки «Закрыть задачу» / «Вернуть на доработку». Решение принимает человек, сам ничего не закрывай. Вызывай report.closure_check(assignments=[…]) по 2–3 поручения сразу после того, как дописал их в Word; повтор того же number заменяет поручение. Сохрани ВСЕ проверенные поручения и все их задачи. Блок ```closure-check в ответ не пиши: Оркестратор добавит его сам из сохранённого.
   Поручение: number, target_id (= ref_key поручения), conclusion (общий вывод дословно: «Можно закрыть» / «Нельзя закрыть — выполнено частично» / «Нельзя закрыть — нет оснований»), done (= docflow_summary.accepted), total (= docflow_summary.total), reason (1 предложение), tasks.
   Задача (tasks), по каждой задаче карточки в том же порядке: n (порядковый номер с 1), performer (фамилия И.О.), task (title дословно — постановка, не комментарий и не перенос; если title пустой, напиши «текст задачи в ДО не заполнен»), conclusion («Можно закрывать» / «Вернуть на доработку» / «Не выполнено»), evidence (чем подтверждено), task_state (= state дословно), advice (предлагаемое действие текстом), comment (развёрнуто, 4–6 предложений: ответ исполнителя и файлы этой задачи, решение проверяющего с датой, чего не хватает; title не повторять). Если вердикт «Можно закрывать» или «Вернуть на доработку» и есть open_check_task_id, добавь: action ("close" или "return"), task_id (= open_check_task_id), step (= open_check_step), title (= open_check_name), reason (1 предложение: почему). task_id, step, title и target_id копируй из ответа onec.docflow_assignment_card дословно, не придумывай; нет open_check_task_id — нет action. Если задача у исполнителя и есть open_execute_task_id — добавь open_task_id (= open_execute_task_id, дословно): по нему человек откроет карточку задачи.
   Пример аргумента assignments одного вызова:
```json
{"assignments":[
{"number":"АСТ00-00092","target_id":"<ref_key>","conclusion":"Нельзя закрыть — выполнено частично","done":1,"total":2,"reason":"Принята 1 задача из 2: у Петрова П.П. извещение о вводе не подписано.","tasks":[
{"n":1,"performer":"Иванов И.И.","task":"Утвердить СТО-231","conclusion":"Можно закрывать","evidence":"принято в ДО 21.09.2026, Ильченко Е.А.","task_state":"принято проверяющим","advice":"Уже принято","comment":"СТО-231 утверждён, задача принята автором 21.09.2026."},
{"n":2,"performer":"Петров П.П.","task":"Ввести СТО-231 в действие","conclusion":"Вернуть на доработку","evidence":"извещение без подписи","task_state":"исполнитель отчитался, ждёт проверки","advice":"Вернуть на доработку","action":"return","task_id":"<open_check_task_id>","step":"<open_check_step>","title":"<open_check_name>","reason":"Извещение о вводе не подписано","comment":"Извещение о вводе СТО-231 приложено без подписи директора. Приложите подписанный скан."}]},
{"number":"АСТ00-00094","target_id":"<ref_key>","conclusion":"Нельзя закрыть — нет оснований","done":0,"total":1,"reason":"Задача у Сидорова С.С. не выполнена, файлов нет.","tasks":[
{"n":1,"performer":"Сидоров С.С.","task":"Подготовить акт сверки с ООО «Вектор»","conclusion":"Не выполнено","evidence":"артефактов нет","task_state":"у исполнителя, не выполнено","advice":"Ждать исполнителя","open_task_id":"<open_execute_task_id>","comment":"Задачу нельзя закрыть: Сидоров С.С. не отчитался, акта сверки и файлов нет, срок 12.09.2026 уже прошёл."}]}
]}
```
"""

EXAMPLE_RUN = """Задача: «Проверь незакрытые поручения АСТ00 за период 2026-03-25 — 2026-09-25».
1. onec.erp_assignments(action="reviewed"); затем action="list", only_open=false, include_files=false, include_tasks=false, limit=100, date_from="2026-03-25", date_to="2026-09-25" → 15 поручений, беру number и ref_key, закрытые из reviewed пропускаю.
2. На каждый ref_key — onec.docflow_assignment_card. АСТ00-00097: у задачи 14 файлов, из них 6 дублей и бланк; читаю письмо в ЖКХ и один скан. АСТ00-00088 — автор уже принял задачу, всё равно читаю её result и files. АСТ00-00039 — ТД_БДРНовая.epf не скачиваю. Файл другой задачи к этой не отношу.
3. АСТ00-00093: onec.download_artifact(file_id="106692b3-…") → Лист записи ЕГРЮЛ_ОКВЭД.pdf; office.read_file(filename=saved_path, max_chars=24000) → «лист ЕГРЮЛ 15.09.2026, основной ОКВЭД 30.30 у ООО «ИТЦ»». Всего прочитано 19 файлов.
4. Задачи АСТ00-00093: 1) Тен Л.Л. — «Можно закрывать», принято в ДО 10.09.2026; 2) Тен Л.Л. — «Можно закрывать», лист ЕГРЮЛ от 15.09.2026, ждёт проверки → закрыть задачу; 3) Солдатенко О.Н. — «Не выполнено», comment: нельзя закрыть — нет отчёта и файлов, задача у исполнителя, срок прошёл. Задачи АСТ00-00092: 1) Иванов И.И. — «Можно закрывать», уже принято; 2) Петров П.П. — «Вернуть на доработку», comment: нельзя закрыть — извещение без подписи. АСТ00-00111, Романова М.К., постановка «правила сертификации … и профильные центры»: доклад о маршрутах сертификации есть, центров в тексте нет → «Вернуть на доработку», поручение «Нельзя закрыть — выполнено частично».
5. Общий вывод: АСТ00-00093 — «Нельзя закрыть — выполнено частично» (принято 1 из 3). АСТ00-00092 — «Нельзя закрыть — выполнено частично» (1 из 2). АСТ00-00088 — «Можно закрыть» (3 из 3).
6. report.export_document(filename="Проверка_артефактов_АСТ00_2026-09-25", format="docx", title="Проверка артефактов по незакрытым поручениям АСТ00", kpis=[Всего 15, Можно закрыть 1, Выполнено частично 4, Нет оснований 10, Просрочено 7, Без задач в ДО 1], summary=…, sections=[Вывод по поручениям (md-таблица 15 строк)]); затем 5 вызовов с append=true и тем же filename: «Задачи: АСТ00-00088, АСТ00-00093, АСТ00-00092» и т.д. (###, статус, мероприятия строкой, блок на каждую задачу на всю ширину, исполнители без задач, файлы) → Проверка_артефактов_АСТ00_2026-09-25.docx. После каждого append — report.closure_check(assignments=[эти 3 поручения]); у 00093 задача 2 (Тен Л.Л.) action close, у 00092 задача 2 (Петров П.П.) action return с комментарием. Итого 5 вызовов, сохранены все 15 поручений.
7. Сводка человеку: «Проверено 15, можно закрыть 1 — АСТ00-00088», затем 15 строк «АСТ00-00093 — Нельзя закрыть — выполнено частично (принято 1 из 3 задач)». FILES: Проверка_артефактов_АСТ00_2026-09-25.docx. Блок closure-check в ответе не пишу.
"""

STEPS = [
    {"id": "s1", "title": "Поручения АСТ00 за период", "tool": "onec.erp_assignments", "action": "Сначала action=reviewed: пропускать только closed_numbers. Затем action=list only_open=false, include_tasks=false, include_files=false. Из списка number и ref_key."},
    {"id": "s1b", "title": "Карточка поручения", "tool": "onec.docflow_assignment_card", "action": "На каждый ref_key один вызов. Задачи, ответ и файлы брать из tasks. Файл одной задачи не переносить на другую. Пароль не передавать. docflow_note — только открытые из прошлой выгрузки."},
    {"id": "s2", "title": "Отбор файлов", "action": "Читать files своей задачи. Дубли — один раз; бланк поручения — один на поручение; .epf/.zip не скачивать. Уже принятые автором тоже читать."},
    {"id": "s3", "title": "Чтение артефактов", "tool": "onec.download_artifact", "tool_candidates": ["office.read_file", "excel.read_workbook"], "action": "По одному файлу: download → office.read_file (max_pages=20, max_chars=24000) или excel.read_workbook. Файл-результат читать целиком. ≤3 файлов на поручение, ≤25 за запуск."},
    {"id": "s4", "title": "Вердикт по каждой задаче ДО", "action": "По каждой задаче tasks карточки, включая уже принятые автором: Можно закрывать / Вернуть на доработку / Не выполнено. Каждый предмет title должен быть в тексте файла или комментария. Частичное покрытие (правила есть, центров нет) — Вернуть на доработку. task — только title."},
    {"id": "s5", "title": "Общий вывод по поручению", "action": "Можно закрыть — только если автор принял все задачи и у каждой вердикт «Можно закрывать». Иначе «Нельзя закрыть — выполнено частично» или «Нельзя закрыть — нет оснований»."},
    {"id": "s6", "title": "Отчёт Проверка_артефактов_АСТ00_<дата>.docx", "tool": "report.export_document", "action": "Частями, один filename: первый вызов — kpis, summary, «Вывод по поручениям»; затем append=true по 3 поручения — на каждую задачу блок на всю ширину: «n. ФИО — вердикт», затем «Задача в ДО», «Что поручено», «Заключение». Таблицу из этих колонок не делать."},
    {"id": "s7", "title": "Итог человеку", "action": "Коротко: сколько проверено и какие можно закрыть, по строке «<номер> — <вывод> (принято N из M задач)» на поручение; FILES — только созданный файл."},
    {"id": "s8", "title": "Разбор для реестра", "tool": "report.closure_check", "action": "После каждого append в Word — report.closure_check по этим 2–3 поручениям. task — title карточки, task_state — state. action/task_id/step/title только при open_check_task_id, дословно из карточки. Блок closure-check в ответ не писать. Сам ничего не закрывать."},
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
    exact = db.query(AppUser).filter(AppUser.fio == query).all()
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        preferred = next((item for item in exact if item.id == OWNER_USER_ID), None)
        return preferred or exact[0]
    return db.query(AppUser).filter(AppUser.fio.ilike(f"%{query.split()[0]}%")).first()


def _find_existing(db, user_id: str) -> Workflow | None:
    rows = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.title == TITLE, Workflow.phase == "done")
        .order_by(Workflow.updated_at.desc())
        .all()
    )
    for row in rows:
        if not workflow_is_deleted(row):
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
    # Schedule fires on the owner's Orchestrator. Agents do not run on the server.
    local.pop("run_on_server", None)
    local.pop("kind", None)
    local.pop("unformed", None)
    # An old artifact-close draft and a resumed Cursor chat both carry the previous verdicts.
    local.pop("playbook_draft", None)
    local.pop("sdk_agent_id", None)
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
    """Library copies other users adopted from the source row (local_run.library_source_id)."""
    rows = (
        db.query(Workflow)
        .filter(Workflow.title == TITLE, Workflow.phase == "done", Workflow.id != source_id)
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


def seed(*, user_query: str) -> None:
    init_db()
    db = SessionLocal()
    try:
        if user_query:
            user = _find_user(db, user_query)
            if user is None:
                raise SystemExit(f"User not found: {user_query}")
        else:
            user = _find_user(db, OWNER_FIO)
            if user is None:
                raise SystemExit(f"User not found: {OWNER_FIO}")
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

        _apply_playbook(row)
        db.flush()

        copies = _adopted_copies(db, row.id)
        for copy_row in copies:
            _apply_playbook(copy_row)

        db.commit()
        db.refresh(row)

        print(f"workflow_id: {row.id}")
        print("created" if created else "updated")
        for copy_row in copies:
            print(f"adopted copy synced: {copy_row.id} (user {copy_row.user_id})")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed assignment closure check agent (published)")
    parser.add_argument(
        "--user",
        default="",
        help=f"Owner: user id or FIO (default: {OWNER_FIO})",
    )
    args = parser.parse_args()
    seed(user_query=args.user)


if __name__ == "__main__":
    main()
