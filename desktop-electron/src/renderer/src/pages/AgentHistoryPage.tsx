import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import type { AgentRunHistoryItem, AgentRunnerEvent, WorkflowFileItem } from '../api/types'
import { AgentFeed, buildFeedItems } from '../components/agentfeed'
import { MarkdownBody } from '../components/agentfeed/MarkdownBody'
import { MiniCalendar, meetingsForHistoryRun, meetingsFromFeed } from '../components/agentfeed/MiniCalendar'
import { presentAgentText } from '../components/agentfeed/formatAgentText'
import { useRuns } from '../store/runs'
import { isInFlightRunStatus, isLiveRunState } from '../store/liveRun'
import { fileTypeIconSrc } from '../utils/fileTypeIcon'
import { formatFileWhen, formatSize } from './filesGrouping'

interface AgentHistoryPageProps {
  workflowId: string
  title: string
  initialRunId?: string
  onBack: () => void
  onOpenLive?: () => void
}

function fileBaseName(raw: string): string {
  return raw.replace(/\\/g, '/').split('/').pop()?.trim() || ''
}

function mentionedOutputNames(answer: string, events: AgentRunnerEvent[]): Set<string> {
  const names = new Set<string>()
  const add = (raw: string): void => {
    const name = fileBaseName(raw)
    if (name && /\.[A-Za-z0-9]{1,8}$/.test(name)) names.add(name.toLowerCase())
  }
  for (const match of answer.matchAll(/`([^`]+)`/g)) add(match[1])
  for (const match of answer.matchAll(/([^\s`"'<>]+\.(?:xlsx|xls|docx|pdf|md|csv|txt))/gi)) {
    add(match[1])
  }
  for (const event of events) {
    if (event.text) {
      for (const match of event.text.matchAll(/`([^`]+)`/g)) add(match[1])
    }
    const result = event.result
    if (result && typeof result === 'object') {
      const row = result as Record<string, unknown>
      for (const key of ['file', 'path', 'filename', 'result_file']) {
        if (typeof row[key] === 'string') add(row[key])
      }
    }
  }
  return names
}

function isAgentOutput(file: WorkflowFileItem): boolean {
  return file.source === 'agent' || file.scope === 'run_output'
}

function filesForHistoryRun(
  files: WorkflowFileItem[],
  runId: string,
  answer: string,
  events: AgentRunnerEvent[]
): WorkflowFileItem[] {
  const mentioned = mentionedOutputNames(answer, events)
  const wanted = (runId || '').trim()
  return files.filter((file) => {
    if (!isAgentOutput(file)) return false
    const rid = (file.runId || '').trim()
    if (wanted && rid && rid !== wanted && rid !== 'local') {
      return mentioned.has((file.name || '').toLowerCase())
    }
    if (wanted && rid === wanted) return true
    return mentioned.has((file.name || '').toLowerCase())
  })
}

function stripToWorkResult(text: string): string {
  const raw = text || ''
  const match = /^[ \t]*#{0,6}[ \t]*WORK[ _]?RESULT\b.*$/im.exec(raw)
  const body = match && match.index !== undefined ? raw.slice(match.index) : raw
  return body
    .replace(/^[ \t]*#{0,6}[ \t]*WORK[ _]?RESULT\s*:?\s*/im, '')
    .replace(/^\s*TESTS:\s*(PASS|FAIL)\s*$/gim, '')
    .trim()
}

function formatWhen(value: string): string {
  if (!value) return ''
  try {
    return new Date(value).toLocaleString('ru-RU')
  } catch {
    return value
  }
}

const STATUS_LABELS: Record<string, string> = {
  ok: 'Успешно',
  error: 'Ошибка',
  running: 'Выполняется',
  started: 'Выполняется',
  canceled: 'Отменён',
  cancelled: 'Отменён'
}

function isHistoryResult(text: string): boolean {
  const value = text.trim().toLowerCase()
  if (!value) return false
  return ![
    'остановлено пользователем',
    'cursor sdk не отвечает',
    'агент уже выполняется',
    'запуск не завершился'
  ].some((marker) => value.includes(marker))
}

function historyRunStatus(run: { status: string; answer?: string; summary?: string }): string {
  const result = (run.answer || run.summary || '').trim()
  if (/запуск завершился без\s+#*\s*WORK[ _]?RESULT/i.test(result)) return 'error'
  const status = (run.status || '').trim().toLowerCase()
  if (status === 'started' || status === 'running') return status
  if (status === 'ok') return 'ok'
  if (status === 'error') return 'error'
  if (status === 'canceled' || status === 'cancelled') return 'canceled'
  if (isHistoryResult(result)) return 'ok'
  return 'canceled'
}

export function AgentHistoryPage({
  workflowId,
  title,
  initialRunId,
  onBack,
  onOpenLive
}: AgentHistoryPageProps): React.JSX.Element {
  const liveStore = useRuns()
  const live = liveStore.entries[workflowId]
  const [runs, setRuns] = useState<AgentRunHistoryItem[]>([])
  const [selected, setSelected] = useState<string>(initialRunId || '')
  const [answer, setAnswer] = useState('')
  const [events, setEvents] = useState<AgentRunnerEvent[]>([])
  const [pane, setPane] = useState<'result' | 'events'>('result')
  const [files, setFiles] = useState<WorkflowFileItem[]>([])
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    void api
      .listAgentRuns(workflowId)
      .then((list) => {
        if (!alive) return
        setRuns(list)
        if (list.length) {
          const preferred =
            (initialRunId && list.some((item) => item.runId === initialRunId) && initialRunId) ||
            list[0].runId
          setSelected(preferred)
        }
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось загрузить историю')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [workflowId])

  useEffect(() => {
    if (!selected) {
      setAnswer('')
      setEvents([])
      setFiles([])
      return
    }
    let alive = true
    setDetailLoading(true)
    setPane('result')
    void Promise.all([
      api.getAgentRunDetail(workflowId, selected),
      api.listWorkflowFiles(workflowId)
    ])
      .then(([detail, allFiles]) => {
        if (!alive) return
        const stored = (detail.item.answer || detail.item.summary || '').trim()
        const text = stripToWorkResult(stored)
        setAnswer(text)
        setEvents(detail.events)
        setFiles(filesForHistoryRun(allFiles, selected, text, detail.events))
        setRuns((current) =>
          current.map((item) => (item.runId === detail.item.runId ? { ...item, ...detail.item } : item))
        )
      })
      .catch(() => {
        if (!alive) return
        setAnswer('')
        setEvents([])
        setFiles([])
      })
      .finally(() => {
        if (alive) setDetailLoading(false)
      })
    return () => {
      alive = false
    }
  }, [workflowId, selected])

  const selectedRun = runs.find((item) => item.runId === selected)
  const feedItems = useMemo(() => buildFeedItems(events), [events])
  const planMeetings = useMemo(() => {
    const stored = meetingsForHistoryRun(events, selectedRun?.calendarMeetings)
    if (stored.length) return stored
    if (live?.backendRunId && live.backendRunId === selected) {
      return meetingsFromFeed(live.state.items)
    }
    return []
  }, [events, selectedRun, live, selected])
  const showLiveFeed = Boolean(
    live &&
      isLiveRunState(live.state) &&
      (isInFlightRunStatus(selectedRun?.status || '') ||
        !selected ||
        !live.backendRunId ||
        live.backendRunId === selected)
  )

  return (
    <div className="agent-studio">
      <div className="agent-studio-head">
        <button className="btn-ghost" onClick={onBack}>
          Назад
        </button>
        <div className="studio-titles">
          <h2>История запусков</h2>
          <p>{title}</p>
        </div>
      </div>

      <div className="agent-studio-body">
        <div className="agent-studio-side" style={{ width: 300 }}>
          {loading && <div className="agent-side-card">Загрузка…</div>}
          {error && <div className="feed-system error">{error}</div>}
          {!loading && !runs.length && !error && (
            <div className="agent-side-card">
              <p>Пока нет запусков этого агента.</p>
            </div>
          )}
          {runs.map((run) => (
            <button
              key={run.runId}
              className={
                selected === run.runId ? 'agent-side-card history-run active' : 'agent-side-card history-run'
              }
              onClick={() => setSelected(run.runId)}
              style={{ textAlign: 'left', cursor: 'pointer', width: '100%' }}
            >
              <div className="history-status">
                {STATUS_LABELS[historyRunStatus(run)] || 'Отменён'}
              </div>
              <div className="history-summary" style={{ fontSize: 12 }}>
                {formatWhen(run.startedAt)}
              </div>
            </button>
          ))}
        </div>

        <div className="agent-studio-main">
          {showLiveFeed && live ? (
            <div className="wf-feed-wrap">
              {onOpenLive && (
                <div className="history-live-bar">
                  <span>Агент выполняется — ход событий обновляется вживую.</span>
                  <button className="btn-primary" type="button" onClick={onOpenLive}>
                    Перейти
                  </button>
                </div>
              )}
              <AgentFeed
                items={live.state.items}
                status={live.state.status}
                running={live.state.running}
                pendingQuestion={live.state.pendingQuestion}
                pendingHitl={live.state.pendingHitl}
                emptyHint="Агент уже работает. Шаги появятся здесь по мере выполнения."
                allowQuestionFiles
                onAnswer={(requestId, value, filePaths) =>
                  liveStore.answer(workflowId, requestId, value, filePaths)
                }
                onHitl={(requestId, approved, allowAll) =>
                  liveStore.respondHitl(workflowId, requestId, approved, allowAll)
                }
                onSkip={() => liveStore.skip(workflowId)}
              />
            </div>
          ) : detailLoading ? (
            <div className="wf-files-empty">Загружаем результат…</div>
          ) : !selected ? (
            <div className="wf-files-empty">Выберите запуск, чтобы увидеть результат.</div>
          ) : (
            <div className="history-result">
              {pane === 'events' ? (
                <section className="wf-result-card">
                  <div className="wf-result-head">
                    <div className="wf-result-title">Ход работы</div>
                    <button
                      type="button"
                      className="btn-ghost wf-result-action"
                      onClick={() => setPane('result')}
                    >
                      К результату
                    </button>
                  </div>
                  <div className="wf-feed-wrap history-feed">
                    <AgentFeed
                      items={feedItems}
                      status={selectedRun?.status || ''}
                      running={false}
                      pendingQuestion={null}
                      pendingHitl={null}
                      emptyHint="Нет записей хода работы для этого запуска."
                      onAnswer={() => undefined}
                      onHitl={() => undefined}
                      onSkip={() => undefined}
                    />
                  </div>
                </section>
              ) : (
                <section className="wf-result-card">
                  <div className="wf-result-head">
                    <div className="wf-result-title">Результат</div>
                    <button
                      type="button"
                      className="btn-ghost wf-result-action"
                      onClick={() => setPane('events')}
                    >
                      Ход работы
                    </button>
                  </div>
                  {planMeetings.length > 0 && (
                    <div className="wf-result-calendar">
                      <MiniCalendar meetings={planMeetings} />
                    </div>
                  )}
                  {answer ? (
                    <MarkdownBody text={presentAgentText(answer)} />
                  ) : planMeetings.length > 0 ? null : (
                    <p>Нет текста результата</p>
                  )}
                </section>
              )}
              <section className="wf-file-section">
                <h4>Файлы агента</h4>
                {files.length === 0 ? (
                  <div className="wf-files-empty">Агент не приложил файлы к этому запуску.</div>
                ) : (
                  <ul className="wf-files">
                    {files.map((file) => {
                      const meta = [formatFileWhen(file.createdAt), formatSize(file.sizeBytes)]
                        .filter(Boolean)
                        .join(' · ')
                      return (
                        <li key={file.id || file.name}>
                          <button
                            className="wf-file-card history-file-btn"
                            type="button"
                            onClick={() => {
                              if (file.downloadUrl) void api.download(file.downloadUrl, file.name)
                            }}
                          >
                            <img className="files-type-icon" src={fileTypeIconSrc(file.name)} alt="" />
                            <div className="wf-file-copy">
                              <span className="wf-file-name" title={file.name}>
                                {file.name}
                              </span>
                              {meta ? <span className="wf-file-meta">{meta}</span> : null}
                            </div>
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
