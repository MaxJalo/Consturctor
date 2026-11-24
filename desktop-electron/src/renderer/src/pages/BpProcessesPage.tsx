import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { ApiError, type BpProcessCard, type BpState } from '../api/types'
import './bp.css'

interface BpProcessesPageProps {
  onBack: () => void
  onOpenProcess: (processId: string, title: string) => void
}

const STAGES = [
  { key: 'analysis', title: 'Определяем типы документов', hint: 'Агент читает документы и понимает, что есть что' },
  { key: 'processes', title: 'Выделяем бизнес-процессы', hint: 'Агент находит процессы, в которых вы участвуете' }
]

function stageState(state: BpState, key: string): 'done' | 'active' | 'wait' {
  const analyzing = state.status === 'analyzing'
  if (!analyzing) {
    if (state.processes.length) return 'done'
    const classified = state.documents.length > 0 && state.documents.every((doc) => doc.analyzed)
    return key === 'analysis' && classified ? 'done' : 'wait'
  }
  const current = state.stage === 'processes' ? 1 : 0
  const index = STAGES.findIndex((stage) => stage.key === key)
  if (index < current) return 'done'
  return index === current ? 'active' : 'wait'
}

function passportLabel(card: BpProcessCard): string {
  if (card.passportStatus === 'running') return 'Паспорт заполняется…'
  if (card.passportStatus === 'queued') return 'Паспорт в очереди'
  if (card.passportStatus === 'error') return 'Ошибка паспорта'
  return card.hasPassport ? 'Паспорт готов' : 'Нет паспорта'
}

function gapsLabel(card: BpProcessCard): string {
  if (card.gapsStatus === 'running') return 'Ищем пробелы…'
  if (!card.gaps) return ''
  return card.openGaps ? `Вопросов: ${card.openGaps} из ${card.gaps}` : 'Пробелы закрыты'
}

export function BpProcessesPage({ onBack, onOpenProcess }: BpProcessesPageProps): React.JSX.Element {
  const [state, setState] = useState<BpState | null>(null)
  const [activity, setActivity] = useState('')
  const [error, setError] = useState('')
  const [folders, setFolders] = useState<Record<string, string[]>>({})
  const [splits, setSplits] = useState<string[]>([])
  const [dragId, setDragId] = useState('')
  const [dropId, setDropId] = useState('')
  const [openIds, setOpenIds] = useState<string[]>([])
  const version = useRef(-1)
  const dragged = useRef(false)

  const load = useCallback(async (): Promise<void> => {
    try {
      const next = await api.bpState()
      version.current = next.version
      setState(next)
      setActivity(next.activity)
      setError('')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось получить процессы')
    }
  }, [])

  useEffect(() => {
    void load()
    const timer = window.setInterval(async () => {
      try {
        const res = await api.bpVersion()
        setActivity(res.activity?.[''] ?? '')
        if (res.version !== version.current) await load()
      } catch {
        /* keep the last known state while the backend is unreachable */
      }
    }, 1500)
    return () => window.clearInterval(timer)
  }, [load])

  const processes = state?.processes ?? []
  const processKey = processes.map((card) => card.id).join('|')

  useEffect(() => {
    const ids = new Set(processKey.split('|').filter(Boolean))
    setFolders((prev) => {
      const next: Record<string, string[]> = {}
      for (const [cover, members] of Object.entries(prev)) {
        if (!ids.has(cover)) continue
        const kept = members.filter((id) => ids.has(id) && id !== cover)
        if (kept.length) next[cover] = kept
      }
      return sameIds(prev, next) ? prev : next
    })
    setSplits((prev) => {
      const next = prev.filter((id) => ids.has(id))
      return next.length === prev.length ? prev : next
    })
  }, [processKey])

  function coverOf(id: string): string {
    for (const [cover, members] of Object.entries(folders)) {
      if (members.includes(id)) return cover
    }
    return id
  }

  function dropOn(sourceId: string, targetId: string): void {
    if (!sourceId || sourceId === targetId) return
    const cover = coverOf(targetId)
    if (cover === sourceId || splits.includes(cover)) return
    setFolders((prev) => {
      const next: Record<string, string[]> = { ...prev }
      let moving: string[]
      if (prev[sourceId]) {
        moving = [sourceId, ...prev[sourceId]]
        delete next[sourceId]
      } else {
        moving = [sourceId]
        for (const [folder, members] of Object.entries(next)) {
          if (!members.includes(sourceId)) continue
          const kept = members.filter((id) => id !== sourceId)
          if (kept.length) next[folder] = kept
          else delete next[folder]
        }
      }
      const stacked = [...(next[cover] ?? [])]
      for (const id of moving) {
        if (id !== cover && !stacked.includes(id)) stacked.push(id)
      }
      if (!stacked.length) return prev
      next[cover] = stacked
      return next
    })
    setSplits((prev) => prev.filter((id) => id !== sourceId && id !== cover))
  }

  function unstack(memberId: string): void {
    setFolders((prev) => {
      const next: Record<string, string[]> = {}
      for (const [cover, members] of Object.entries(prev)) {
        const kept = members.filter((id) => id !== memberId)
        if (kept.length) next[cover] = kept
      }
      return next
    })
  }

  function toggleOpen(id: string): void {
    setOpenIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
  }

  function toggleSplit(id: string): void {
    if (folders[id]?.length) return
    setSplits((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
  }

  async function form(): Promise<void> {
    const merges = Object.entries(folders)
      .filter(([, ids]) => ids.length > 0)
      .map(([into, ids]) => ({ into, ids }))
    if (!merges.length && !splits.length) return
    try {
      setError('')
      const next = await api.bpReshape({ merges, splits })
      version.current = next.version
      setState(next)
      setActivity(next.activity)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось запустить формирование')
    }
  }

  async function stop(): Promise<void> {
    try {
      setState(await api.bpStopAnalyze())
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось остановить анализ')
    }
  }

  async function restart(): Promise<void> {
    try {
      setState(await api.bpAnalyze())
      setError('')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось запустить анализ')
    }
  }

  const removing = useRef(new Set<string>())

  async function remove(card: BpProcessCard): Promise<void> {
    if (removing.current.has(card.id)) return
    removing.current.add(card.id)
    setState((prev) => (prev ? { ...prev, processes: prev.processes.filter((item) => item.id !== card.id) } : prev))
    try {
      const next = await api.bpDeleteProcess(card.id)
      version.current = next.version
      setState(next)
      setActivity(next.activity)
      setError('')
    } catch (err) {
      removing.current.delete(card.id)
      setError(err instanceof ApiError ? err.message : 'Не удалось убрать процесс')
      await load()
    }
  }

  const analyzing = state?.status === 'analyzing'
  const failure = state?.status === 'error' ? state.error : ''
  const byId = new Map(processes.map((card) => [card.id, card]))
  const stacked = new Set(Object.values(folders).flat())
  const visible = processes.filter((card) => !stacked.has(card.id))
  const canForm = !analyzing && (Object.values(folders).some((ids) => ids.length > 0) || splits.length > 0)

  return (
    <div className="bp-page">
      <div className="bp-container">
        <button className="bp-back" type="button" onClick={onBack}>
          <ChevronLeft /> Документы
        </button>
        <header className="bp-header">
          <h1 className="bp-title">Мои бизнес-процессы</h1>
          <p className="bp-subtitle">
            {state?.position
              ? `Должность: ${state.position} · документов: ${state.documents.length}`
              : 'Процессы, найденные в ваших документах'}
          </p>
        </header>

        {error && <div className="bp-alert">{error}</div>}

        {state && (analyzing || !processes.length) && (
          <section className="bp-panel">
            <div className="bp-panel-head">
              <span className="bp-panel-title">{analyzing ? 'Идёт анализ документов' : failure ? 'Анализ прервался' : 'Анализ документов'}</span>
              {analyzing ? (
                <button className="bp-btn secondary" type="button" onClick={() => void stop()}>
                  Остановить
                </button>
              ) : (
                <button className="bp-btn" type="button" onClick={() => void restart()}>
                  {failure ? 'Повторить' : 'Запустить анализ'}
                </button>
              )}
            </div>
            <ol className="bp-steps">
              {STAGES.map((stage) => {
                const st = stageState(state, stage.key)
                return (
                  <li key={stage.key} className={`bp-step ${st}`}>
                    <span className="bp-step-icon">{st === 'done' ? <Check /> : st === 'active' ? <span className="bp-spinner" /> : null}</span>
                    <div className="bp-step-body">
                      <div className="bp-step-title">{stage.title}</div>
                      <div className="bp-step-hint">{st === 'active' && activity ? activity : stage.hint}</div>
                    </div>
                  </li>
                )
              })}
            </ol>
            {failure && <div className="bp-alert">{failure}</div>}
          </section>
        )}

        {processes.length > 0 && (
          <>
            <div className="bp-section-bar">
              <div className="bp-section-title">
                Процессы <span>{visible.length}</span>
              </div>
              <button className="bp-btn" type="button" disabled={!canForm} onClick={() => void form()}>
                Сформировать
              </button>
            </div>
            <p className="bp-hint">
              Перетащите процесс на другой, чтобы сложить их в один. Галочка — этот процесс слишком широкий, из него нужно выделить несколько.
            </p>
            <div className="bp-cards">
              {visible.map((card) => {
                const gaps = gapsLabel(card)
                const working = card.busy || card.passportStatus === 'running' || card.passportStatus === 'queued'
                const members = (folders[card.id] ?? []).map((id) => byId.get(id)).filter((item): item is BpProcessCard => Boolean(item))
                const marked = splits.includes(card.id)
                const open = openIds.includes(card.id)
                const details = [
                  card.trigger ? ['Запуск', card.trigger] : null,
                  card.result ? ['Результат', card.result] : null,
                  card.automation ? ['Автоматизация', card.automation] : null
                ].filter((item): item is [string, string] => Boolean(item))
                return (
                  <div
                    key={card.id}
                    className={`bp-card${card.hasAgent ? ' has-agent' : ''}${open ? ' open' : ''}${dropId === card.id ? ' over' : ''}${dragId === card.id ? ' dragging' : ''}${marked ? ' split' : ''}${members.length ? ' folder' : ''}`}
                    draggable={!analyzing}
                    onDragStart={(event) => {
                      const target = event.target as HTMLElement
                      if (target.closest('.bp-card-x, .bp-toggle, .bp-split, .bp-stack-item, .bp-arrow')) {
                        event.preventDefault()
                        return
                      }
                      if (analyzing) return
                      dragged.current = true
                      setDragId(card.id)
                      event.dataTransfer.setData('text/plain', card.id)
                      event.dataTransfer.effectAllowed = 'move'
                    }}
                    onDragEnd={() => {
                      setDragId('')
                      setDropId('')
                    }}
                    onDragOver={(event) => {
                      if (analyzing || !dragId || coverOf(dragId) === card.id || marked) return
                      event.preventDefault()
                      event.dataTransfer.dropEffect = 'move'
                      if (dropId !== card.id) setDropId(card.id)
                    }}
                    onDragLeave={() => {
                      if (dropId === card.id) setDropId('')
                    }}
                    onDrop={(event) => {
                      event.preventDefault()
                      const source = event.dataTransfer.getData('text/plain') || dragId
                      setDropId('')
                      setDragId('')
                      dropOn(source, card.id)
                    }}
                    onClick={() => {
                      if (dragged.current) {
                        dragged.current = false
                        return
                      }
                      onOpenProcess(card.id, card.name)
                    }}
                  >
                    <div className="bp-card-top">
                      <div className="bp-card-meta">{[card.code, card.category].filter(Boolean).join(' · ')}</div>
                      <button
                        type="button"
                        className="bp-card-x"
                        title="Убрать процесс"
                        aria-label="Убрать процесс"
                        onMouseDown={(event) => event.stopPropagation()}
                        onClick={(event) => {
                          event.preventDefault()
                          event.stopPropagation()
                          void remove(card)
                        }}
                      >
                        ×
                      </button>
                    </div>
                    <h3 className="bp-card-title">{card.name}</h3>
                    <div className="bp-card-source">
                      <span>{(card.sources ?? []).length > 1 ? 'Из файлов' : 'Из файла'}</span>
                      {(card.sources ?? []).length > 0 ? (
                        (card.sources ?? []).map((name) => (
                          <span key={name} className="bp-card-file" title={name}>
                            {name}
                          </span>
                        ))
                      ) : (
                        <span className="bp-card-file empty">не указан</span>
                      )}
                    </div>
                    {card.summary && <p className="bp-card-summary">{card.summary}</p>}
                    {open && details.length > 0 && (
                      <dl className="bp-card-details">
                        {details.map(([label, value]) => (
                          <div key={label}>
                            <dt>{label}</dt>
                            <dd>{value}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                    <button
                      type="button"
                      className="bp-toggle"
                      onClick={(event) => {
                        event.stopPropagation()
                        toggleOpen(card.id)
                      }}
                    >
                      {open ? 'Свернуть' : 'Раскрыть'}
                    </button>
                    {members.length > 0 && (
                      <div className="bp-stack">
                        {members.map((member) => (
                          <button
                            key={member.id}
                            type="button"
                            className="bp-stack-item"
                            title="Убрать из объединения"
                            onClick={(event) => {
                              event.stopPropagation()
                              unstack(member.id)
                            }}
                          >
                            <span>{[member.code, member.name].filter(Boolean).join(' · ')}</span>
                            <span aria-hidden="true">×</span>
                          </button>
                        ))}
                      </div>
                    )}
                    <label
                      className="bp-split"
                      onClick={(event) => event.stopPropagation()}
                      onMouseDown={(event) => event.stopPropagation()}
                    >
                      <input
                        type="checkbox"
                        checked={marked}
                        disabled={analyzing || members.length > 0}
                        onChange={() => toggleSplit(card.id)}
                      />
                      Разделить на несколько
                    </label>
                    <div className="bp-card-foot">
                      <div className="bp-chips">
                        {card.hasAgent && <span className="bp-chip agent">Агент создан</span>}
                        <span className={`bp-chip ${card.hasPassport ? 'ok' : working ? 'run' : ''}`}>{passportLabel(card)}</span>
                        {gaps && <span className="bp-chip">{gaps}</span>}
                        {card.recordings > 0 && <span className="bp-chip">Записей: {card.recordings}</span>}
                        {card.liveSession && <span className="bp-chip live">Идёт запись</span>}
                        {members.length > 0 && <span className="bp-chip">Внутри: {members.length + 1}</span>}
                      </div>
                      <button
                        type="button"
                        className="bp-arrow"
                        aria-label="Автоматизировать процесс"
                        title="Автоматизировать процесс"
                        onClick={(event) => {
                          event.stopPropagation()
                          onOpenProcess(card.id, card.name)
                        }}
                      >
                        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M5 12h14M13 6l6 6-6 6" />
                        </svg>
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          </>
        )}

        {!state && !error && (
          <div className="bp-loading">
            <span className="bp-spinner" />
          </div>
        )}
      </div>
    </div>
  )
}

export function ChevronLeft(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M15 18l-6-6 6-6" />
    </svg>
  )
}

function sameIds(prev: Record<string, string[]>, next: Record<string, string[]>): boolean {
  const prevKeys = Object.keys(prev)
  const nextKeys = Object.keys(next)
  if (prevKeys.length !== nextKeys.length) return false
  return nextKeys.every((key) => {
    const left = prev[key]
    const right = next[key]
    return left && right && left.length === right.length && left.every((id, index) => id === right[index])
  })
}

function Check(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 12l5 5L19 7" />
    </svg>
  )
}
