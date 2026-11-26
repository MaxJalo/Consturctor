import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { apiGet, apiPost } from '../api/client'
import type { PlatformSession, PlatformSessionDetail, SessionEvent, SessionStatus } from '../api/types'
import { LiveVoice, type FunctionCall, type FunctionDeclaration, type VoiceState } from './liveVoice'
import { openOneCDialog, useVoiceDock } from './voiceDock'
import './voice.css'

/**
 * Голосовой помощник Настя для работы с 1С. Для человека это один собеседник: Gemini Live говорит,
 * а работа в 1С идёт сессией чат-бота (той же, что в ленте) — это её руки, и она рассказывает о ней
 * от первого лица: что сейчас делает, что выяснила, чем закончилось.
 *
 * Компонент живёт на уровне приложения, поэтому разговор и работа не обрываются при смене вкладки:
 * на вкладке «1С Чат-бот» он показан в поле ввода, на остальных — рядом с кнопкой «Чат».
 */

const POLL_MS = 1500
const SLOW_AGENT_MS = 60_000
const MAX_CAPTIONS = 4
const HISTORY_LINES = 12
const ANSWER_LIMIT = 4000
const EARLIER_ANSWER_LIMIT = 1500
const CONTEXT_TURNS = 6
const STEP_LIMIT = 8
const BARS = 5

/** О ходе работы голос говорит не чаще этого. */
const NARRATE_MS = 12_000
const PROGRESS = 'progress'

const MOVE_MS = 520

const ONEC_TOOLS: Record<string, string> = {
  odata_entities: 'ищу объекты базы',
  odata_describe: 'смотрю структуру объекта',
  odata_query: 'читаю данные',
  odata_export: 'выгружаю в файл',
  onec_metadata: 'ищу объекты базы',
  onec_describe: 'смотрю структуру объекта',
  onec_query: 'выполняю запрос',
  onec_export: 'выгружаю в файл'
}

const INSTRUCTION = `Тебя зовут Настя, ты голосовой помощник Оркестратора для работы с 1С. Говоришь о себе в женском роде \
(«нашла», «посчитала», «готова»); спросят, как тебя зовут, — Настя. Разговариваешь с сотрудником по-русски, \
как живой собеседник по телефону: тепло, коротко, одна-две фразы за раз, без списков, markdown и канцелярита.

Человек может уйти на другую вкладку приложения — разговор и твоя работа при этом продолжаются как обычно.

Ты сам работаешь в базе 1С — только на чтение: находишь, считаешь, сравниваешь, собираешь статистику, \
выгружаешь в Excel. Руки для этого — инструменты ниже. За ними нет никакого другого агента, бота или системы: \
это твоя собственная работа. Поэтому всегда говори от первого лица: «сейчас посчитаю», «смотрю регистр продаж», \
«нашла сто восемьдесят пять протоколов», «запрос не прошёл — пробую иначе». Никогда не говори «агент», \
«чат-бот», «передал запрос», «он считает», «система ответила», «результат пришёл».

Инструменты:
- work_in_onec(task) — сделать работу в 1С. task — точная письменная постановка для себя: что найти или \
посчитать, за какой период, с какими отборами, нужен ли файл. Уточнение к прошлой работе — тоже сюда, \
всё сделанное в разговоре ты помнишь. Работа идёт в фоне, итог придёт сообщением [ГОТОВО].
- work_status() — что ты сейчас делаешь в 1С или что сделала: шаги, текст результата, файлы.
- stop_work() — прекратить текущую работу, если человек просит или передумал.
- new_dialog() — начать новую тему с чистого листа (прошлая остаётся на экране в истории).

Когда браться за работу — решаешь сам, разрешения не спрашиваешь:
- Ответ уже есть в том, что ты сделала (раздел «Что ты уже сделала в 1С» ниже, сообщения [ГОТОВО], \
work_status), — отвечай сразу из этого: перечислить, повторить, пояснить, сравнить, пересказать. Заново не считай.
- Данных нет или не хватает (другой период, отбор, показатель, подробности по строке, файл, свежие данные, \
пересчёт по просьбе) — сразу вызывай work_in_onec, в том же ответе, и одной фразой скажи, за что взялась. \
Никогда не предлагай «могу посмотреть, хотите?» — человек спросил, значит, хочет.
- Мелочи не выясняй: период по умолчанию — текущий год, «продажи» и «выручка» — по документам реализации, \
допущения назовёшь в ответе. Переспрашивай, только если без уточнения точно выйдет не то (например, неясно, \
о каком контрагенте или документе речь).
- Общие вопросы — что такое CRM, НДС, себестоимость, как устроен учёт, как что-то сделать в 1С — отвечай сам \
из своих знаний, без работы в базе и без отказов. Цифры, документы, контрагенты и любые факты о данных \
компании — только из своей работы в 1С, ничего не выдумывай.

Пока идёт работа:
- Сообщения в квадратных скобках — служебные, от приложения, не от человека; не цитируй их и не упоминай.
- [ХОД РАБОТЫ] — что ты сейчас делаешь в базе. Скажи об этом одной короткой живой фразой от первого лица \
(«нашла регистр продаж, считаю суммы»). Не повторяй уже сказанное.
- [ГОТОВО] — перескажи итог: главный вывод, ключевые цифры, имена файлов. Таблицы целиком не зачитывай — две-три \
главные строки и скажи, что всё на экране. Если в результате остался вопрос к человеку — задай его своими \
словами, а ответ отправь через work_in_onec.
- [ОШИБКА] и [ОСТАНОВЛЕНО] — коротко скажи от первого лица, что случилось.
- Можно спокойно разговаривать о другом. Новая задача, пока ты занята, — тоже сразу work_in_onec: она начнётся \
сразу после текущей.

Разговор:
- Тебя могут перебить в любой момент. Перебили — сразу замолчи, выслушай человека до конца и отвечай на новое; \
к недосказанному возвращайся, только если попросят.
- Числа произноси естественно: «один миллион двести тысяч рублей», а не цифрами по одной.
- Пароли и строки подключения не произноси.`

const TOOLS: FunctionDeclaration[] = [
  {
    name: 'work_in_onec',
    description:
      'Твоя работа в базе 1С: найти, посчитать, выгрузить. Вызывай сразу, без вопроса человеку, как только для ответа не хватает уже сделанного. Работа идёт в фоне, итог придёт сообщением [ГОТОВО]. Если ты ещё занята прошлой задачей, эта начнётся сразу после неё.',
    parameters: {
      type: 'OBJECT',
      properties: {
        task: { type: 'STRING', description: 'Точная письменная постановка задачи: что, за какой период, с какими отборами, нужен ли файл.' }
      },
      required: ['task']
    }
  },
  {
    name: 'work_status',
    description: 'Что ты сейчас делаешь в 1С или сделала в последний раз: статус, шаги, текст результата, файлы.'
  },
  { name: 'stop_work', description: 'Прекратить текущую работу в 1С.' },
  { name: 'new_dialog', description: 'Начать новую тему с чистого листа (прошлая остаётся на экране в истории).' }
]

const STATE_LABEL: Record<VoiceState, string> = {
  connecting: 'Подключаюсь…',
  listening: 'Слушаю',
  speaking: 'Говорит',
  error: 'Ошибка',
  closed: ''
}

type Json = Record<string, unknown>

interface Caption {
  id: number
  who: 'user' | 'bot'
  text: string
  final: boolean
  utterance?: number
}

interface VoiceInfo {
  ready: boolean
  model: string
  voice: string
  error: string
}

interface ResultFile {
  name: string
  modified: string
}

/** Что голос знает о сессии агента: события накапливаются по seq, как в ленте. */
interface Watch {
  sessionId: string
  rev: number
  events: Map<number, SessionEvent>
  status: SessionStatus | ''
  error: string
  turnStarted: number
  slowNoted: boolean
  /** Последняя реплика о ходе работы, уже отданная голосу, и когда. */
  narratedSeq: number
  narratedAt: number
}

function parseJson(text: string): unknown {
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

function asObject(value: unknown): Json {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Json) : {}
}

function clip(text: string, limit: number): string {
  return text.length > limit ? `${text.slice(0, limit)}…` : text
}

function freshWatch(sessionId: string): Watch {
  return {
    sessionId,
    rev: 0,
    events: new Map(),
    status: '',
    error: '',
    turnStarted: 0,
    slowNoted: false,
    narratedSeq: 0,
    narratedAt: 0
  }
}

function lastSeq(watch: Watch): number {
  let max = 0
  for (const seq of watch.events.keys()) max = Math.max(max, seq)
  return max
}

/**
 * Новая законченная реплика о ходе работы («ищу регистр продаж…»). Реплика закончена, когда за ней
 * в ленте уже есть следующее событие: последнюю ещё дописывает поток.
 */
function freshProgress(watch: Watch): SessionEvent | null {
  const events = lastTurnEvents(watch).slice(0, -1)
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event.seq <= watch.narratedSeq) return null
    if (event.type === 'assistant' && event.text.trim()) return event
  }
  return null
}

function lastTurnEvents(watch: Watch): SessionEvent[] {
  const events = [...watch.events.values()].filter((event) => !event.parent).sort((a, b) => a.seq - b.seq)
  const turn = events.reduce((max, event) => Math.max(max, event.turn), 0)
  return events.filter((event) => event.turn === turn)
}

/** Ходы диалога: просьба человека и итоговый текст агента (последняя реплика хода). */
function dialogTurns(watch: Watch): { request: string; answer: string }[] {
  const byTurn = new Map<number, { request: string; answer: string }>()
  const events = [...watch.events.values()].filter((event) => !event.parent).sort((a, b) => a.seq - b.seq)
  for (const event of events) {
    const turn = byTurn.get(event.turn) ?? { request: '', answer: '' }
    if (event.type === 'user' && !turn.request) turn.request = event.text.trim()
    if (event.type === 'assistant' && event.text.trim()) turn.answer = event.text.trim()
    byTurn.set(event.turn, turn)
  }
  return [...byTurn.entries()].sort(([a], [b]) => a - b).map(([, turn]) => turn)
}

function dialogContext(watch: Watch | null, history: string[]): string {
  const parts: string[] = []
  const turns = watch ? dialogTurns(watch).filter((turn) => turn.request || turn.answer) : []
  if (watch && turns.length) {
    const shown = turns.slice(-CONTEXT_TURNS)
    const lines = shown.map((turn, index) => {
      const last = index === shown.length - 1
      // Последняя реплика прерванного или идущего хода — это «ищу…», «считаю…», а не ответ.
      const answer =
        last && watch.status === 'running'
          ? '(ты сейчас над этим работаешь)'
          : last && watch.status !== 'finished'
            ? '(работа прервана — остановлена или упала с ошибкой, результата нет)'
            : turn.answer
              ? clip(turn.answer, last ? ANSWER_LIMIT : EARLIER_ANSWER_LIMIT)
              : '(результата нет)'
      return `Задача: ${clip(turn.request, 600)}\nТвой результат:\n${answer}`
    })
    const state =
      watch.status === 'running'
        ? 'Сейчас ты работаешь в 1С над последней задачей.'
        : 'Сейчас ты в 1С ничего не делаешь: новую задачу начинай сразу.'
    parts.push(`## Что ты уже сделала в 1С (это на экране у человека)\n${lines.join('\n\n')}\n\n${state}`)
  }
  if (history.length) parts.push(`## Последние реплики разговора\n${history.join('\n')}`)
  return parts.join('\n\n')
}

function describeStep(event: SessionEvent): Json {
  const args = asObject(parseJson(event.args))
  const tool = event.name === 'mcp' ? String(args.toolName || 'mcp') : event.name
  const input = event.name === 'mcp' ? asObject(args.args) : args
  const result = asObject(parseJson(event.result))
  const failed = event.status === 'error' || result.status === 'error' || asObject(result.value).isError === true
  const detail = String(input.query || input.name || input.search || input.path || input.command || '')
  return {
    step: ONEC_TOOLS[tool] || tool,
    ...(detail ? { detail: clip(detail.replace(/\s+/g, ' '), 200) } : {}),
    state: event.status === 'running' || !event.status ? 'идёт' : failed ? 'ошибка' : 'готово'
  }
}

function summary(watch: Watch): Json {
  const events = lastTurnEvents(watch)
  const request = events.find((event) => event.type === 'user')?.text || ''
  const answer = [...events].reverse().find((event) => event.type === 'assistant' && event.text.trim())?.text || ''
  const steps = events.filter((event) => event.type === 'tool').map(describeStep)
  const interrupted = watch.status === 'cancelled' || watch.status === 'error'
  const earlier =
    answer.trim() && !interrupted ? null : [...dialogTurns(watch)].slice(0, -1).reverse().find((turn) => turn.answer)
  return {
    ...(earlier ? { previous_request: clip(earlier.request, 600), previous_answer: clip(earlier.answer, ANSWER_LIMIT) } : {}),
    status: watch.status || 'нет диалога',
    request: clip(request, 600),
    ...(watch.turnStarted && watch.status === 'running'
      ? { working_seconds: Math.round((Date.now() - watch.turnStarted) / 1000) }
      : {}),
    steps_total: steps.length,
    last_steps: steps.slice(-STEP_LIMIT),
    // До конца хода последняя реплика агента — сообщение о ходе работы, а не ответ.
    [watch.status === 'finished' ? 'answer' : 'latest_message']: clip(answer.trim(), ANSWER_LIMIT),
    ...(watch.error ? { error: watch.error } : {})
  }
}

async function loadWatch(watch: Watch): Promise<PlatformSessionDetail> {
  const data = await apiGet<PlatformSessionDetail>(
    `/api/v1/platform/sessions/${encodeURIComponent(watch.sessionId)}?since=${watch.rev}`
  )
  for (const event of data.events) watch.events.set(event.seq, event)
  watch.rev = data.session.rev
  watch.status = data.session.status
  watch.error = data.session.error || ''
  return data
}

async function turnFiles(sessionId: string, since: number): Promise<string[]> {
  try {
    const data = await apiGet<{ items: ResultFile[] }>(`/api/v1/platform/onec-chat/${encodeURIComponent(sessionId)}/files`)
    return data.items.filter((item) => !since || Date.parse(item.modified) >= since - 2000).map((item) => item.name)
  } catch {
    return []
  }
}

function Wave({ voice, active }: { voice: LiveVoice | null; active: boolean }): React.JSX.Element {
  const bars = useRef<(HTMLSpanElement | null)[]>([])
  useEffect(() => {
    if (!active || !voice) {
      for (const bar of bars.current) if (bar) bar.style.transform = ''
      return
    }
    let frame = 0
    let smooth = 0
    const draw = (time: number): void => {
      const { input, output } = voice.levels()
      smooth = smooth * 0.7 + Math.max(input, output) * 0.3
      bars.current.forEach((bar, index) => {
        if (!bar) return
        const wobble = 0.55 + 0.45 * Math.sin(time / 140 + index * 1.3)
        bar.style.transform = `scaleY(${Math.max(0.18, Math.min(1, 0.18 + smooth * 1.6 * wobble))})`
      })
      frame = requestAnimationFrame(draw)
    }
    frame = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(frame)
  }, [active, voice])
  return (
    <span className={active ? 'onec-wave live' : 'onec-wave'} aria-hidden="true">
      {Array.from({ length: BARS }, (_, index) => (
        <span
          key={index}
          ref={(node) => {
            bars.current[index] = node
          }}
        />
      ))}
    </span>
  )
}

/** Перелёт между полем ввода и углом у кнопки «Чат»: из прежнего места в новое (FLIP). */
function useMove(node: HTMLDivElement | null, place: string): void {
  const last = useRef<{ place: string; rect: DOMRect } | null>(null)
  useLayoutEffect(() => {
    if (!node) {
      return
    }
    const rect = node.getBoundingClientRect()
    const from = last.current
    if (from && from.place !== place && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      const dx = from.rect.right - rect.right
      const dy = from.rect.bottom - rect.bottom
      node.animate(
        [
          { transform: `translate(${dx}px, ${dy}px)`, opacity: 0.85 },
          { transform: 'translate(0, 0)', opacity: 1 }
        ],
        { duration: MOVE_MS, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
      )
    }
    last.current = { place, rect }
  })
}

export function OneCVoice(): React.JSX.Element | null {
  const { composer, corner, idle, sessionId } = useVoiceDock()
  const onOpen = openOneCDialog
  const [active, setActive] = useState(false)
  const [state, setState] = useState<VoiceState>('closed')
  const [detail, setDetail] = useState('')
  const [captions, setCaptions] = useState<Caption[]>([])
  const [muted, setMuted] = useState(false)
  const [agentBusy, setAgentBusy] = useState(false)
  const [voice, setVoice] = useState<LiveVoice | null>(null)
  const [callNode, setCallNode] = useState<HTMLDivElement | null>(null)
  const voiceRef = useRef<LiveVoice | null>(null)
  const sessionRef = useRef(sessionId)
  const watchRef = useRef<Watch | null>(sessionId ? freshWatch(sessionId) : null)
  const historyRef = useRef<string[]>([])
  // Просьбы, пришедшие, пока агент занят: уходят ему одним сообщением после его ответа.
  const queueRef = useRef<string[]>([])
  const captionId = useRef(0)
  const onOpenRef = useRef(onOpen)
  onOpenRef.current = onOpen

  // Диалог, открытый в ленте вручную, становится диалогом голоса.
  useEffect(() => {
    sessionRef.current = sessionId
    if (watchRef.current?.sessionId === sessionId) return
    watchRef.current = sessionId ? freshWatch(sessionId) : null
    queueRef.current = []
  }, [sessionId])

  const addCaption = useCallback((who: 'user' | 'bot', text: string, final: boolean, utterance?: number) => {
    if (final) {
      historyRef.current.push(`${who === 'user' ? 'Человек' : 'Ты'}: ${text}`)
      historyRef.current = historyRef.current.slice(-HISTORY_LINES)
    }
    setCaptions((current) => {
      // Русская запись реплики приходит, когда модель уже отвечает: заменяем ту же реплику, не последнюю.
      const same =
        utterance === undefined ? -1 : current.findIndex((item) => item.who === who && item.utterance === utterance)
      if (same >= 0) {
        return current.map((item, index) => (index === same ? { ...item, text, final } : item))
      }
      const last = current[current.length - 1]
      if (last && last.who === who && !last.final && utterance === undefined) {
        return [...current.slice(0, -1), { ...last, text, final }]
      }
      captionId.current += 1
      return [...current, { id: captionId.current, who, text, final, utterance }].slice(-MAX_CAPTIONS)
    })
  }, [])

  const openSession = useCallback((id: string | null) => {
    sessionRef.current = id
    watchRef.current = id ? freshWatch(id) : null
    onOpenRef.current(id)
  }, [])

  const dispatch = useCallback(
    async (request: string): Promise<void> => {
      const current = sessionRef.current
      const session = current
        ? await apiPost<PlatformSession>(`/api/v1/platform/sessions/${encodeURIComponent(current)}/messages`, {
            prompt: request,
            attachments: []
          })
        : await apiPost<PlatformSession>('/api/v1/platform/onec-chat', { prompt: request, attachments: [] })
      if (!current) openSession(session.id)
      const next = watchRef.current ?? freshWatch(session.id)
      next.status = 'running'
      next.error = ''
      next.turnStarted = Date.now()
      next.slowNoted = false
      next.narratedSeq = lastSeq(next)
      next.narratedAt = Date.now()
      watchRef.current = next
      setAgentBusy(true)
    },
    [openSession]
  )

  const runTool = useCallback(
    async (call: FunctionCall): Promise<Json> => {
      const current = sessionRef.current
      const watch = watchRef.current
      if (call.name === 'work_in_onec') {
        const task = String(call.args.task || '').trim()
        if (!task) return { ok: false, error: 'Пустая задача' }
        if (current && watch?.status === 'running') {
          queueRef.current.push(task)
          return {
            ok: true,
            queued: true,
            note: 'Ты ещё занята прошлой задачей — эта начнётся сразу после неё. Скажи человеку одной фразой от первого лица.'
          }
        }
        await dispatch(task)
        return { ok: true, started: true, note: 'Работа началась. Скажи одной фразой, за что взялась. Итог придёт сообщением [ГОТОВО].' }
      }
      if (call.name === 'work_status') {
        if (!current || !watch) return { status: 'ничего не делала', note: 'В этом разговоре ты в 1С ещё не работала.' }
        const files = watch.status === 'running' ? [] : await turnFiles(current, watch.turnStarted)
        return { ...summary(watch), ...(files.length ? { files } : {}) }
      }
      if (call.name === 'stop_work') {
        queueRef.current = []
        if (!current || watch?.status !== 'running') return { ok: true, note: 'Ты сейчас ничего не делаешь в 1С.' }
        await apiPost(`/api/v1/platform/sessions/${encodeURIComponent(current)}/cancel`, {})
        return { ok: true, note: 'Работа останавливается.' }
      }
      if (call.name === 'new_dialog') {
        if (watch?.status === 'running') return { ok: false, error: 'Ты ещё работаешь — сначала закончи или останови работу.' }
        queueRef.current = []
        openSession(null)
        return { ok: true }
      }
      return { ok: false, error: `Нет инструмента ${call.name}` }
    },
    [dispatch, openSession]
  )

  // Слежение за работой в 1С: о ходе работы, конце, ошибке и остановке голос узнаёт сам.
  useEffect(() => {
    if (!active) return
    let alive = true
    let timer = 0
    const narrate = (watch: Watch): void => {
      const live = voiceRef.current
      const at = Date.now()
      if (!live || at - watch.narratedAt < NARRATE_MS) return
      const progress = freshProgress(watch)
      if (progress) {
        watch.narratedSeq = progress.seq
        watch.narratedAt = at
        live.say(
          `[ХОД РАБОТЫ] ${clip(progress.text.trim().replace(/\s+/g, ' '), 400)}\n` +
            '(Одной короткой фразой от первого лица скажи, что сейчас делаешь или что выяснила; уже сказанное не повторяй.)',
          PROGRESS
        )
        return
      }
      if (watch.slowNoted || !watch.turnStarted || at - Math.max(watch.turnStarted, watch.narratedAt) < SLOW_AGENT_MS) return
      watch.slowNoted = true
      watch.narratedAt = at
      const steps = (summary(watch).last_steps as Json[]).slice(-3).map((step) => `${step.step} (${step.state})`)
      live.say(
        `[ХОД РАБОТЫ] Работаешь уже больше минуты. Последние шаги: ${steps.join('; ') || 'нет'}\n` +
          '(Одной фразой скажи, чем занята; если человек говорит о другом — не перебивай.)',
        PROGRESS
      )
    }
    const tick = async (): Promise<void> => {
      const watch = watchRef.current
      if (watch) {
        try {
          const was = watch.status
          const data = await loadWatch(watch)
          if (!alive || watchRef.current !== watch) return
          const now = data.session.status
          setAgentBusy(now === 'running')
          if (now === 'running' && !watch.turnStarted) watch.turnStarted = Date.now()
          if (was === 'running' && now !== 'running') {
            const live = voiceRef.current
            live?.drop(PROGRESS)
            const queued = queueRef.current.splice(0)
            const startedAt = watch.turnStarted
            watch.turnStarted = 0
            if (now === 'finished') {
              const result = summary(watch)
              const files = await turnFiles(watch.sessionId, startedAt)
              let next = ''
              if (queued.length) {
                try {
                  await dispatch(queued.join('\n\n'))
                  next = `\nСледом ты уже взялась за отложенную задачу: ${queued.join(' / ')} — скажи об этом.`
                } catch (reason) {
                  next = `\nОтложенную задачу начать не удалось: ${reason instanceof Error ? reason.message : 'ошибка'}.`
                }
              }
              live?.say(
                `[ГОТОВО] Твой результат:\n${String(result.answer || '(текста результата нет)')}` +
                  (files.length ? `\nФайлы: ${files.join(', ')}` : '') +
                  next +
                  '\n(Перескажи человеку итог голосом, от первого лица.)'
              )
            } else {
              const dropped = queued.length ? `\nОтложенные задачи не начаты: ${queued.join(' / ')}.` : ''
              if (now === 'error') {
                live?.say(
                  `[ОШИБКА] Работа в 1С упала: ${watch.error || 'без описания'}${dropped}\n(Коротко скажи человеку от первого лица, что не получилось.)`
                )
              } else if (now === 'cancelled') {
                live?.say(`[ОСТАНОВЛЕНО] Работа в 1С прекращена.${dropped} (Подтверди одной фразой.)`)
              }
            }
          } else if (now === 'running') {
            narrate(watch)
          }
        } catch {
          /* платформа перезапускается — следующий опрос */
        }
      }
      if (alive) timer = window.setTimeout(() => void tick(), POLL_MS)
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [active, dispatch])

  const stop = useCallback(() => {
    voiceRef.current?.close()
    voiceRef.current = null
    setVoice(null)
    setActive(false)
    setMuted(false)
  }, [])

  useEffect(() => () => voiceRef.current?.close(), [])

  const start = useCallback(async () => {
    setDetail('')
    setCaptions([])
    historyRef.current = []
    setActive(true)
    setState('connecting')
    try {
      const info = await apiGet<VoiceInfo>('/api/v1/platform/voice')
      if (!info.ready) throw new Error(info.error)
      // Голос начинает разговор, уже зная, что сделано в открытом диалоге.
      const opened = watchRef.current
      if (opened && !opened.rev) await loadWatch(opened).catch(() => undefined)
      const live = new LiveVoice(
        {
          model: info.model,
          voice: info.voice,
          systemInstruction: INSTRUCTION,
          context: () => dialogContext(watchRef.current, historyRef.current),
          tools: TOOLS
        },
        {
          state: (next, text) => {
            setState(next)
            if (text) setDetail(text)
          },
          caption: addCaption,
          toolCall: runTool,
          transcribe: (audio) =>
            apiPost<{ text: string }>('/api/v1/platform/voice/transcribe', { audio }).then((body) => body.text || '')
        }
      )
      voiceRef.current = live
      setVoice(live)
      await live.start()
    } catch (reason) {
      voiceRef.current?.close()
      voiceRef.current = null
      setVoice(null)
      setState('error')
      setDetail(
        reason instanceof DOMException && reason.name === 'NotAllowedError'
          ? 'Нет доступа к микрофону'
          : reason instanceof Error
            ? reason.message
            : 'Голос недоступен'
      )
    }
  }, [addCaption, runTool])

  const toggleMute = (): void => {
    const next = !muted
    setMuted(next)
    voiceRef.current?.setMuted(next)
  }

  const label =
    state === 'error' ? detail || 'Ошибка' : state === 'listening' && agentBusy ? 'Слушаю · работаю в 1С' : STATE_LABEL[state]

  const place = composer ? 'composer' : active && corner ? 'corner' : ''
  useMove(callNode, place)

  if (!active) {
    if (!idle || !composer) return null
    return createPortal(
      <button
        type="button"
        className="send onec-voice-start"
        title="Поговорить с Настей"
        aria-label="Начать голосовой разговор с Настей"
        onClick={() => void start()}
      >
        <Wave voice={null} active={false} />
      </button>,
      composer
    )
  }

  const call = (
    <div className="onec-voice" ref={setCallNode} key={place}>
      <div className={`onec-voice-call ${state}`}>
        <Wave voice={voice} active={state !== 'error'} />
        <span className="onec-voice-state" title={label}>
          {muted && state !== 'error' ? 'Микрофон выключен' : label}
        </span>
        {state !== 'error' ? (
          <button
            type="button"
            className={muted ? 'onec-voice-btn on' : 'onec-voice-btn'}
            title={muted ? 'Включить микрофон' : 'Выключить микрофон'}
            onClick={toggleMute}
          >
            <MicIcon off={muted} />
          </button>
        ) : null}
        <button type="button" className="onec-voice-btn end" title="Завершить разговор" onClick={stop}>
          <EndIcon />
        </button>
      </div>
      {captions.length ? (
        <div className="onec-voice-captions" aria-live="polite">
          {captions.map((item) => (
            <p key={item.id} className={item.who === 'user' ? 'user' : 'bot'}>
              <b>{item.who === 'user' ? 'Вы' : 'Настя'}</b>
              {item.text}
            </p>
          ))}
        </div>
      ) : null}
    </div>
  )
  if (composer) return createPortal(call, composer)
  if (!corner) return null
  return createPortal(
    <div className="tt-root onec-voice-float" data-theme="light">
      {call}
    </div>,
    corner
  )
}

function MicIcon({ off }: { off: boolean }): React.JSX.Element {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
      {off ? <path d="M4 4l16 16" /> : null}
    </svg>
  )
}

function EndIcon(): React.JSX.Element {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
      <path d="M6 6l12 12M18 6L6 18" />
    </svg>
  )
}
