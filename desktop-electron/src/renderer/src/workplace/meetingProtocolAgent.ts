import { api } from '../api/client'
import { formatMeetingStamp, meetingOutlookMarker, type MeetingEvent } from '../utils/outlookMeetings'
import { adoptAgentFromLibrary, fetchAgentLibrary } from './agentLibraryApi'
import type { RunAudio } from './platformProtocolRun'

export const PROTOCOL_SOURCE_WORKFLOW_ID = '599eaf4e-3b0c-4a6f-a370-c719e11a44ce'
export const PROTOCOL_AGENT_TITLE = 'Формирование протокола по аудиозаписи совещания'
export const SPEAKER_AGENT_TITLE = 'Определение говорящих по расшифровке'
export const ASSIGNMENT_AGENT_TITLE = 'Поручения АСТ00 по аудиозаписи совещания'
export const PROTOCOL_AUDIO_EXTENSIONS = ['wav', 'mp3', 'm4a', 'aac', 'ogg', 'opus', 'flac', 'wma', 'amr', 'webm', 'mp4', 'mkv']

/**
 * Resolve the workflow id to run for meeting-protocol generation:
 * adopted copy by title → catalog source → adopt → listWorkflows by title.
 */
export async function resolveProtocolAgentWorkflowId(): Promise<string> {
  const library = await fetchAgentLibrary({ force: true })

  const adopted = library.adopted.find((entry) => entry.title.trim() === PROTOCOL_AGENT_TITLE)
  const adoptedId = (adopted?.adoptedWorkflowId || adopted?.workflowId || '').trim()
  if (adoptedId && adoptedId !== PROTOCOL_SOURCE_WORKFLOW_ID) return adoptedId
  if (adoptedId) return adoptedId

  const catalog = library.catalog.find((entry) => entry.workflowId === PROTOCOL_SOURCE_WORKFLOW_ID)
  if (catalog?.workflowId) {
    if (catalog.alreadyAdded && catalog.adoptedWorkflowId?.trim()) {
      return catalog.adoptedWorkflowId.trim()
    }
    const adoptedCopy = await adoptAgentFromLibrary(PROTOCOL_SOURCE_WORKFLOW_ID)
    const id = (adoptedCopy.workflowId || '').trim()
    if (id) return id
  }

  const workflows = await api.listWorkflows()
  const byTitle = workflows.find((item) => item.title.trim() === PROTOCOL_AGENT_TITLE)
  if (byTitle?.id) return byTitle.id

  throw new Error(
    `Агент «${PROTOCOL_AGENT_TITLE}» не найден в библиотеке. Добавьте его из каталога или обратитесь к администратору.`
  )
}

/** Агент карточек АСТ00. Его вызывает агент протокола, если в записи продиктовано поручение. */
export async function resolveAssignmentAgentWorkflowId(): Promise<string> {
  return resolveAgentWorkflowId(ASSIGNMENT_AGENT_TITLE)
}

/** Агент, который после расшифровки сопоставляет «Голос N» с сотрудником. */
export async function resolveSpeakerAgentWorkflowId(): Promise<string> {
  return resolveAgentWorkflowId(SPEAKER_AGENT_TITLE)
}

async function resolveAgentWorkflowId(title: string): Promise<string> {
  const library = await fetchAgentLibrary({ force: true })
  const adopted = library.adopted.find((entry) => entry.title.trim() === title)
  const adoptedId = (adopted?.adoptedWorkflowId || adopted?.workflowId || '').trim()
  if (adoptedId) return adoptedId

  const catalog = library.catalog.find((entry) => entry.title.trim() === title)
  if (catalog?.workflowId) {
    if (catalog.alreadyAdded && catalog.adoptedWorkflowId?.trim()) {
      return catalog.adoptedWorkflowId.trim()
    }
    const adoptedCopy = await adoptAgentFromLibrary(catalog.workflowId)
    const id = (adoptedCopy.workflowId || '').trim()
    if (id) return id
  }

  const workflows = await api.listWorkflows()
  const byTitle = workflows.find((item) => item.title.trim() === title)
  if (byTitle?.id) return byTitle.id

  throw new Error(`Агент «${title}» не найден в библиотеке. Обратитесь к администратору.`)
}

/** Задача агенту поручений: расшифровка уже есть, карточки только по диктовке. */
export function buildAssignmentMessage(input: {
  transcriptId: string
  transcriptPath: string
  protocolNumber?: string
  audioName?: string
  meeting?: MeetingEvent | null
  participants?: string[]
}): string {
  const meeting = input.meeting
  const people = meeting ? attendeesList(meeting) : (input.participants || []).map((name) => `- ${name}`).join('\n') || '—'
  return [
    'РАСШИФРОВКА УЖЕ ГОТОВА.',
    'audio.transcribe не вызывай. Читай audio.transcript по частям.',
    `transcript_id: ${input.transcriptId || '—'}`,
    `transcript_path: ${input.transcriptPath}`,
    input.protocolNumber ? `Протокол в 1С уже записан: ${input.protocolNumber}` : '',
    input.audioName ? `Аудиофайл: ${input.audioName}` : '',
    meeting ? `Тема: ${field(meeting.subject)}` : '',
    meeting ? `Дата / время: ${formatMeetingStamp(meeting.start)}` : '',
    meeting ? `Место: ${field(meeting.location)}` : '',
    meeting ? `Организатор: ${field(meeting.organizer)}` : '',
    'Участники Outlook — единственный список исполнителей:',
    people,
    'Создай карточки АСТ00 только по репликам с «поручаю», «поручение», «поручил», «поручено», «готовьте поручение». Если таких реплик нет — в 1С ничего не пиши.'
  ]
    .filter(Boolean)
    .join('\n')
}

/** На сервере: есть ли в расшифровке продиктованное поручение, а не доклад о уже выданном. */
export async function transcriptHasDictatedAssignment(transcriptId: string, transcriptPath = ''): Promise<boolean> {
  let path = transcriptPath.trim()
  if (!path && transcriptId.trim()) {
    const spoken = await api.invokeServerTool('audio.speakers', { transcript_id: transcriptId.trim() })
    const payload = spoken.ok && spoken.result && typeof spoken.result === 'object' ? spoken.result : {}
    path = String((payload as { transcript_path?: string }).transcript_path || '').trim()
  }
  if (!path) return false
  const scan = await api.invokeServerTool('audio.transcript', { transcript_path: path, dictated: true })
  const payload = scan.ok && scan.result && typeof scan.result === 'object' ? scan.result : {}
  return Boolean((payload as { dictated?: boolean }).dictated)
}

function field(value: string | undefined): string {
  const text = (value || '').trim()
  return text || '—'
}

/** Аудио, загруженное на сервер до запуска: file_id для audio.transcribe. */
function runAudioBlock(files: RunAudio[]): string[] {
  if (!files.length) return []
  return [
    'Вложения запуска на сервере:',
    ...files.map((file) => `- file_id=${file.fileId} · ${file.name}`),
    'Аудио расшифровывай только audio.transcribe с file_id из этого списка, файл с диска не открывай.'
  ]
}

function attendeesList(meeting: MeetingEvent): string {
  const parts = (meeting.attendees || '')
    .split(/[,;]/)
    .map((part) => part.trim())
    .filter(Boolean)
  return parts.length ? parts.map((name) => `- ${name}`).join('\n') : '—'
}

export type ExistingProtocol = {
  number: string
  refKey: string
  /** Черновик «Подготовлен»: перезаписывается целиком; проведённый — только задачи в регистр. */
  editable: boolean
  form: Record<string, unknown>
}

function protocolSnapshot(form: Record<string, unknown>): string {
  const pick = (key: string): unknown => form[key]
  return JSON.stringify(
    {
      topic: pick('topic'),
      date: pick('date'),
      time_start: pick('time_start'),
      time_end: pick('time_end'),
      room: pick('room'),
      leader: pick('leader'),
      responsible: pick('responsible'),
      next_meeting_date: pick('next_meeting_date'),
      participants: pick('participants'),
      agenda: pick('agenda'),
      decisions: pick('decisions'),
      tasks: pick('tasks'),
      base_ref_key: pick('base_ref_key'),
      control_tasks: pick('control_tasks'),
      comment: pick('comment')
    },
    null,
    2
  )
}

function executionCheckStep(protocol: ExistingProtocol): string[] {
  const baseRef = String(protocol.form.base_ref_key || '').trim()
  const control = Array.isArray(protocol.form.control_tasks) ? protocol.form.control_tasks.length : 0
  const scope = [
    baseRef && control
      ? `control_tasks — задачи для контроля с прошлого протокола (их владелец — протокол ${baseRef})`
      : '',
    protocol.editable ? '' : 'tasks — поставленные задачи этого протокола'
  ].filter(Boolean)
  if (!scope.length) {
    return ['3. Проверка выполнения: задач на контроле у протокола нет — шаг пропусти и скажи об этом человеку.']
  }
  return [
    `3. Проверка выполнения: ${scope.join('; ')}. По каждой задаче найди в расшифровке отчёт о ней и отнеси к одному из вариантов: «выполнено» (прямо сказано, что сделано/закрыто, — с таймкодом цитаты), «не выполнено / перенесено» (с новым сроком, если назван), «не обсуждалась». Уже done=true не перепроверяй. Отметку «выполнено» ставь только по прямому подтверждению в записи, не по догадке.`
  ]
}

function executionWriteStep(protocol: ExistingProtocol): string {
  const baseRef = String(protocol.form.base_ref_key || '').trim()
  const owners = [baseRef ? `ref_key="${baseRef}" для control_tasks` : '', protocol.editable ? '' : `ref_key="${protocol.refKey}" для tasks`]
    .filter(Boolean)
    .join(' и ')
  return owners
    ? `   Затем отметь выполненные: onec.meeting_protocol_write action="check_tasks" — по одному вызову на протокол-владелец задач (${owners}), tasks=[{id, done_date YYYY-MM-DD — дата совещания, comment «Выполнение подтверждено на совещании <дата> по аудиозаписи, [мм:сс]»}] только для «выполнено». Задачи с запущенным процессом в Документообороте сервер пропустит (skipped) — перечисли их человеку, их закрывают в ДО. «Не выполнено / перенесено» в регистр не пиши: для проведённого протокола новый срок — правка {id, due} через add_tasks, если задача ещё не отправлена.`
    : ''
}

/** Task for supplementing an existing 1С protocol with one more meeting recording. */
export function buildSupplementMessage(
  meeting: MeetingEvent | null,
  audioPath: string | string[],
  protocol: ExistingProtocol,
  opts: { extra?: boolean; previousAudio?: string[]; identified?: IdentifiedTranscript; files?: RunAudio[] } = {}
): string {
  const participants = Array.isArray(protocol.form.participants)
    ? protocol.form.participants.map((name) => String(name || '').trim()).filter(Boolean)
    : []
  const meetingLines = meeting
    ? [`Совещание: ${field(meeting.subject)}, ${formatMeetingStamp(meeting.start)}`, 'Участники из Outlook:', attendeesList(meeting)]
    : [
        `Совещание: ${field(String(protocol.form.topic || ''))}, ${field(String(protocol.form.date || ''))}`,
        'Присутствующие по протоколу:',
        participants.length ? participants.map((name) => `- ${name}`).join('\n') : '—'
      ]
  const namesHint = meeting ? 'участники из Outlook' : 'присутствующие по протоколу'
  const writeExecution = executionWriteStep(protocol)
  const steps = protocol.editable
    ? [
        '2. Сверь выписки всех частей с текущим протоколом:',
        '   — задачи: дополни недостающие поручения; исправь исполнителя, срок и формулировку, если в записи прозвучало иначе; существующие задачи без оснований не удаляй;',
        '   — решения и повестка: добавь новые пункты, уточни формулировки;',
        '   — участники, руководитель, дата следующего совещания: дополни и исправь по записи.',
        '   Бери только прозвучавшее в записи, не домысливай.',
        ...executionCheckStep(protocol),
        '4. Перечисли в сообщении изменения: что добавлено, что исправлено (было → стало), что оставлено без изменений, и итог проверки выполнения по каждой задаче.',
        `5. В том же ходе вызови onec.meeting_protocol_write action="update" ref_key="${protocol.refKey}" один раз. Табличные части перезаписываются целиком, поэтому передай ПОЛНЫЕ списки participants, agenda, decisions, tasks: существующие строки из текущего содержимого плюс добавленные и исправленные. Остальные поля шапки передай как в текущем содержимом, с исправлениями. В comment сохрани прежний текст (включая строку outlook:…) и добавь строку «Дополнено ИИ-агентом по аудиозаписи <имя файла>».`,
        writeExecution
      ]
    : [
        '2. Протокол уже проведён: документ не перезаписывается, задачи живут в регистре задач протоколов (tasks в текущем содержимом, у каждой id). Сверь расшифровку с задачами:',
        '   — новые поручения из записи, которых нет в протоколе, — добавить;',
        '   — у задачи с sent=false или process_started=false исполнитель, срок или формулировка прозвучали иначе — исправить по её id;',
        '   — задачи с sent=true / process_started=true не трогай, расхождения по ним только перечисли человеку.',
        '   Решения, повестку и участников в проведённом протоколе не меняй — изменения по ним перечисли человеку, их вносят в 1С.',
        '   Бери только прозвучавшее в записи, не домысливай.',
        ...executionCheckStep(protocol),
        '4. Перечисли в сообщении: какие задачи добавятся, какие исправятся (было → стало), итог проверки выполнения по каждой задаче и что надо поправить в 1С вручную.',
        `5. В том же ходе вызови onec.meeting_protocol_write action="add_tasks" ref_key="${protocol.refKey}" один раз (если новых задач и правок нет — не вызывай). В tasks передай ТОЛЬКО новые задачи {text, executor, due} и правки {id, text?, executor?, due?}; задачи без изменений не передавай. Проверь в ответе added / changed / errors / unresolved и сообщи человеку.`,
        writeExecution
      ]
  const ready = opts.identified
  const paths = (Array.isArray(audioPath) ? audioPath : [audioPath]).filter(Boolean)
  const previous = (opts.previousAudio || []).filter(Boolean)
  const intro = opts.extra
    ? `Догрузка голосовых сообщений к протоколу совещания ${protocol.number || ''} в 1С: по ним дополни протокол и проверь выполнение задач. Новый протокол не создавай.`
    : `Дополни существующий протокол совещания ${protocol.number || ''} в 1С по новой аудиозаписи и проверь по ней выполнение задач. Новый протокол не создавай.`
  const readStep = ready
    ? '1. audio.transcribe не вызывай. Прочитай расшифровку целиком через audio.transcript part=1…parts по transcript_path из задания. В репликах уже ФИО. После каждой части выпиши решения и поручения.'
    : paths.length > 1
      ? `1. audio.transcribe ровно один раз на КАЖДЫЙ приложенный файл (names — ${namesHint}). Каждую расшифровку прочитай целиком через audio.transcript part=1…parts по порядку, без пропусков (файл напрямую не читай — середина обрезается); после каждой части выпиши решения и поручения (кто / что / срок / файл и [мм:сс]) и отчёты о выполнении задач.`
      : `1. audio.transcribe один раз для приложенного аудио (names — ${namesHint}). Прочитай расшифровку целиком через audio.transcript part=1…parts по порядку, без пропусков (файл напрямую не читай — середина обрезается); после каждой части выпиши решения и поручения (кто / что / срок / [мм:сс]) и отчёты о выполнении задач.`
  return [
    ...(ready ? identifiedBlock(ready) : []),
    intro,
    '',
    ...meetingLines,
    '',
    ...(opts.files?.length && !ready
      ? runAudioBlock(opts.files)
      : paths.length > 1
        ? ['Абсолютные пути к аудиофайлам:', ...paths.map((item) => `- ${item}`)]
        : [`Абсолютный путь к аудиофайлу: ${paths[0] || ''}`]),
    ...(previous.length
      ? [
          `Протокол уже дополняли по записям: ${previous.join(', ')} — их изменения уже в текущем содержимом ниже. Повторно эти задачи не добавляй и не отмечай.`
        ]
      : []),
    `Ref_Key протокола в 1С: ${protocol.refKey}`,
    '',
    'Текущее содержимое протокола (прочитано из 1С перед запуском):',
    '```json',
    protocolSnapshot(protocol.form),
    '```',
    '',
    'Порядок работы:',
    readStep,
    ...steps.filter(Boolean),
    '   Подтверждение записи человек даёт в карточке инструмента — отдельного ответа в чате не жди и вопрос не повторяй.',
    '6. notify.send — только исполнителям новых или изменённых задач, для которых users.list вернул ровно одного пользователя (суть, срок, номер протокола); остальных перечисли одной строкой.',
    `7. Файлы — после записи в 1С, два отдельных: расшифровка — report.export_document(filename="transcript-<дата>", format="md", transcript_path=<из audio.transcribe>${
      paths.length > 1 ? ', по файлу на каждую запись' : ''
    }), реплики инструмент вставит сам, текст в sections не передавай; протокол — report.export_document(filename="protocol-<дата>", format="docx") по обновлённому содержимому без диалогов и расшифровки: Сведения, Повестка, Решения [мм:сс], Поручения (table Кто | Что | Срок | Где в записи), «Проверка выполнения» — Задача | Исполнитель | Итог | Цитата [мм:сс].`,
    '8. Итоговый ответ — пояснение по изменениям для человека: по каждому изменению в 1С (добавлена / исправлена задача, отмечено выполнение) — что сделано, почему, и цитата из записи с таймкодом [мм:сс]; отдельно — что не записано и почему (отправлено в ДО, не прозвучало явно, не найден исполнитель). Пиши markdown-списком, без служебных GUID.'
  ].join('\n')
}

function isoDay(raw: string): string {
  const match = /^(\d{4}-\d{2}-\d{2})/.exec((raw || '').trim())
  return match ? match[1] : ''
}

export type IdentifiedTranscript = {
  transcriptId: string
  transcriptPath: string
  roster: string
}

const TOOL_ERROR_STOP =
  'Инструмент вернул ошибку — остановись и напиши её дословно. Обходных путей не ищи: терминал, исходный код, файлы .env и базу данных не трогай.'

/** Первый запуск: только расшифровка нашим сервисом. В 1С этот запуск не пишет. */
export function buildTranscribeOnlyMessage(
  meeting: MeetingEvent | null,
  audioPath: string,
  files: RunAudio[] = [],
  people: string[] = []
): string {
  return [
    'ТОЛЬКО РАСШИФРОВКА.',
    'Вызови audio.transcribe ровно один раз для приложенного аудио и остановись.',
    'Инструкцию агента дальше этого шага не выполняй: протокол строится следующим запуском, после определения говорящих.',
    meeting
      ? 'names — участники совещания из списка ниже, без строк «Совещания» и почтовых ящиков.'
      : people.length
        ? `names — присутствующие по протоколу 1С: ${people.join(', ')}.`
        : 'names не передавай, если список участников в задании не указан.',
    'В 1С не пиши, файлы протокола не создавай, уведомления не отправляй.',
    'В ответе укажи transcript_id из инструмента.',
    TOOL_ERROR_STOP,
    '',
    ...(meeting
      ? [
          `Тема: ${field(meeting.subject)}`,
          `Дата / время: ${formatMeetingStamp(meeting.start)}`,
          'Участники:',
          attendeesList(meeting)
        ]
      : []),
    '',
    ...(files.length ? runAudioBlock(files) : [`Абсолютный путь к аудиофайлу: ${audioPath}`])
  ].join('\n')
}

/** Второй агент: кому какой голос принадлежит. */
export function buildSpeakerMessage(
  transcriptId: string,
  meeting: MeetingEvent | null,
  rosterHint: string,
  people: string[] = []
): string {
  const who = meeting ? attendeesList(meeting) : people.length ? people.map((name) => `- ${name}`).join('\n') : '—'
  return [
    TOOL_ERROR_STOP,
    'Определи, кому принадлежит каждый голос в расшифровке.',
    `transcript_id: ${transcriptId}`,
    meeting ? `Совещание: ${field(meeting.subject)}, ${formatMeetingStamp(meeting.start)}` : '',
    'Участники этого совещания — единственный список людей, из которого можно ставить ФИО по контексту:',
    who,
    rosterHint ? `Уже узнаны по отпечатку голоса:\n${rosterHint}` : 'По отпечатку пока никого не узнали.',
    'Расшифровка уже готова. Аудиофайл не открывай и audio.transcribe не вызывай.',
    'Вызови audio.speakers: текст реплик уже в поле lines. Сопоставь неизвестные голоса только с участниками выше и только если это прямо написано в репликах, затем один раз audio.propose_speakers и остановись.',
    !meeting && people.length
      ? 'Полное ФИО и user_id каждого, кого назначаешь, возьми из базы: users.list один раз на фамилию (query — фамилия). Ответ без user_id — оставь ФИО участника как в списке.'
      : ''
  ]
    .filter(Boolean)
    .join('\n')
}

export function identifiedBlock(identified: IdentifiedTranscript): string[] {
  return [
    'РАСШИФРОВКА УЖЕ ГОТОВА.',
    `transcript_id: ${identified.transcriptId}`,
    `transcript_path: ${identified.transcriptPath}`,
    'Кому какой голос принадлежит:',
    identified.roster || '—',
    'audio.transcribe не вызывай. Читай audio.transcript по частям: в репликах уже ФИО.'
  ]
}

/** Russian task message with Outlook meeting fields and absolute audio path. */
export function buildProtocolMessage(
  meeting: MeetingEvent,
  audioPath: string,
  opts: { nextMeetingStart?: string; identified?: IdentifiedTranscript; files?: RunAudio[] } = {}
): string {
  const when = formatMeetingStamp(meeting.start)
  const end = meeting.end ? formatMeetingStamp(meeting.end) : ''
  const period = end ? `${when} – ${end}` : when
  const nextDay = isoDay(opts.nextMeetingStart || '')
  const ready = opts.identified
  const files = opts.files || []
  return [
    ...(ready ? identifiedBlock(ready) : []),
    ready
      ? 'Сформируй протокол совещания по уже готовой расшифровке.'
      : 'Сформируй протокол совещания по приложенной аудиозаписи. Это полный запуск: инструкцию агента выполни целиком, все шаги до конца.',
    '',
    'Данные совещания из календаря Outlook:',
    `Тема: ${field(meeting.subject)}`,
    `Дата / время: ${period}`,
    `Место: ${field(meeting.location)}`,
    `Организатор: ${field(meeting.organizer)}`,
    'Участники:',
    attendeesList(meeting),
    `Идентификатор совещания Outlook: ${meeting.id || '—'}`,
    nextDay
      ? `Следующее совещание этой серии в Outlook: ${formatMeetingStamp(opts.nextMeetingStart || '')} (${nextDay})`
      : 'Следующее совещание этой серии в Outlook: на 45 дней вперёд не найдено',
    ...(files.length ? ['', ...runAudioBlock(files)] : ['', `Абсолютный путь к аудиофайлу: ${audioPath}`]),
    '',
    'Используй данные календаря для темы протокола и сопоставления говорящих.',
    `В onec.meeting_protocol_write action="create" передай room — «Место» из Outlook${
      meeting.location?.trim() ? '' : ' (здесь не указано — не передавай)'
    }${
      nextDay
        ? ` и next_meeting_date="${nextDay}", если в записи не названа другая дата следующего совещания.`
        : '; next_meeting_date передай, только если дата следующего совещания прозвучала в записи.'
    } Чего нет — сервер возьмёт кабинет и периодичность из прошлого протокола этой темы.`,
    ready
      ? 'Сначала протокол в 1С со всеми решениями и поручениями из всей записи, потом два файла: расшифровка transcript-<дата>.md (report.export_document с transcript_path) и протокол protocol-<дата>.docx без диалогов.'
      : 'После audio.transcribe не останавливайся и говорящих отдельно не жди. Порядок этого запуска: расшифровка один раз, чтение всех частей, свод, протокол и поручения в 1С (onec.meeting_protocol_write), файл расшифровки transcript-<дата>.md и файл протокола protocol-<дата>.docx, уведомления. Поручения АСТ00 создай по шагу инструкции, если в записи их диктовали.',
    meetingOutlookMarker(meeting)
      ? `В comment протокола 1С (onec.meeting_protocol_write) отдельной строкой добавь метку ${meetingOutlookMarker(meeting)} — по ней совещание в календаре связывается с документом (дата в метке обязательна).`
      : ''
  ]
    .filter((line, index, all) => line !== '' || index === 0 || all[index - 1] !== '')
    .join('\n')
    .trimEnd()
}
