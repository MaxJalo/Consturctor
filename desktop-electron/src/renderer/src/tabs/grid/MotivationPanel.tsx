import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../api/client'
import { MotivationCard } from './MotivationCard'
import { SalaryNotice } from './SalaryNotice'
import { SalarySourcesBar } from './SalarySourcesBar'
import { markLabel } from './salaryKpi'
import {
  MOTIVATION_DOCUMENT_TYPES,
  MOTIVATION_MAX_MB,
  acceptsDocument,
  failedUpload,
  filterPositions,
  groupsOf,
  motivationVersions,
  placeLine,
  servicesOf,
  type MotivationResponse,
  type MotivationUpload
} from './salaryMotivation'

const POLL_MS = 2000
// Отметки в списке должностей, пока какую-то из них разбирает агент.
const MARKS_POLL_MS = 5000

function formatDate(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  }).format(date)
}

function versionLabel(upload: MotivationUpload): string {
  const when = formatDate(upload.published_at || upload.created_at)
  return `${upload.status === 'current' ? 'Текущая' : 'Архив'} · ${upload.file_name}${when ? ` · ${when}` : ''}`
}

function message(reason: unknown, fallback: string): string {
  return reason instanceof Error && reason.message ? reason.message : fallback
}

function hiddenFailureKey(company: string): string {
  return `salary-motivation-hidden-failure:${company}`
}

function readHiddenFailure(company: string): number {
  try {
    return Number(localStorage.getItem(hiddenFailureKey(company))) || 0
  } catch {
    return 0
  }
}

function AgentProgress({
  processing,
  stopping,
  onStop
}: {
  processing: MotivationUpload
  stopping: boolean
  onStop: () => void
}): React.JSX.Element {
  const state = stopping ? 'Останавливаю агента…' : processing.activity || 'Агент работает…'

  return (
    <section className="salary-agent" aria-label="Разбор положения">
      <header>
        <span className="salary-agent-pulse" aria-hidden />
        <div>
          <strong>Агент разбирает «{processing.file_name}»</strong>
          <p>{state}</p>
        </div>
        <button type="button" disabled={stopping} onClick={onStop}>
          Остановить
        </button>
      </header>
      <p className="salary-agent-count">
        Записано должностей: {processing.positions}, KPI: {processing.kpis}. Прежний список остаётся текущим, пока
        агент не закончит.
      </p>
    </section>
  )
}

export function MotivationPanel({ company }: { company: string }): React.JSX.Element {
  const [data, setData] = useState<MotivationResponse | null>(null)
  const [loadError, setLoadError] = useState('')
  // 0 — текущая версия; иначе id архивной загрузки.
  const [version, setVersion] = useState(0)
  const [wake, setWake] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [notice, setNotice] = useState('')
  // Неудачный разбор, плашку которого человек закрыл: вернётся только у следующей неудачной загрузки.
  const [hidden, setHidden] = useState({ company, id: readHiddenFailure(company) })
  const hiddenFailure = hidden.company === company ? hidden.id : readHiddenFailure(company)
  const [query, setQuery] = useState('')
  const [service, setService] = useState('')
  const [group, setGroup] = useState('')
  const [cardNo, setCardNo] = useState<number | null>(null)
  // Нажатие «Рассчитать» в строке списка: карточка этой должности запускает разбор.
  const [calculate, setCalculate] = useState({ cardNo: 0, request: 0 })
  const pickerRef = useRef<HTMLInputElement>(null)
  const refresh = useCallback(() => setWake((value) => value + 1), [])
  const calculateHandled = useCallback(() => setCalculate((value) => ({ ...value, cardNo: 0 })), [])

  useEffect(() => {
    let alive = true
    let timer = 0
    const tick = async (): Promise<void> => {
      try {
        const next = await api.getSalaryMotivation(company, version)
        if (!alive) return
        setData(next)
        setLoadError('')
        if (next.processing) timer = window.setTimeout(() => void tick(), POLL_MS)
        else {
          setStopping(false)
          if (next.positions.some((item) => item.analysis?.status === 'processing')) {
            timer = window.setTimeout(() => void tick(), MARKS_POLL_MS)
          }
        }
      } catch (reason) {
        if (alive) setLoadError(message(reason, 'Не удалось прочитать мотивацию'))
      }
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [company, version, wake])

  const positions = useMemo(() => data?.positions ?? [], [data])
  const services = useMemo(() => servicesOf(positions), [positions])
  const groups = useMemo(() => groupsOf(positions, service), [positions, service])
  const activeGroup = groups.includes(group) ? group : ''
  const visible = useMemo(
    () => filterPositions(positions, { service, group: activeGroup, query }),
    [positions, service, activeGroup, query]
  )
  const selected = visible.find((position) => position.card_no === cardNo) ?? visible[0] ?? null
  const shown = data?.upload ?? null
  const processing = data?.processing ?? null
  const versions = motivationVersions(data?.uploads ?? [])
  const failed = failedUpload(data?.uploads ?? [])
  const editable = shown?.status === 'current'

  function openVersion(id: number): void {
    const chosen = versions.find((item) => item.id === id)
    setVersion(chosen && chosen.status !== 'current' ? id : 0)
    setService('')
    setGroup('')
    setCardNo(null)
  }

  async function upload(file: File): Promise<void> {
    if (!acceptsDocument(file.name)) {
      setNotice(`Положение принимается в форматах ${MOTIVATION_DOCUMENT_TYPES.join(', ')}`)
      return
    }
    if (file.size > MOTIVATION_MAX_MB * 1024 * 1024) {
      setNotice(`«${file.name}» больше ${MOTIVATION_MAX_MB} МБ`)
      return
    }
    const filePath = window.api.getPathForFile(file)
    if (!filePath) {
      setNotice('Положение загружается только из приложения Оркестратора')
      return
    }
    setUploading(true)
    setNotice('')
    try {
      await api.uploadSalaryMotivation(company, filePath)
      setVersion(0)
      setWake((value) => value + 1)
    } catch (reason) {
      setNotice(message(reason, 'Не удалось загрузить положение'))
    } finally {
      setUploading(false)
    }
  }

  function hideFailure(id: number): void {
    setHidden({ company, id })
    try {
      localStorage.setItem(hiddenFailureKey(company), String(id))
    } catch {
      // Без хранилища плашка просто вернётся после перезапуска.
    }
  }

  async function stop(): Promise<void> {
    if (!processing || stopping) return
    setStopping(true)
    try {
      await api.cancelSalaryMotivation(processing.id)
      setWake((value) => value + 1)
    } catch (reason) {
      setStopping(false)
      setNotice(message(reason, 'Не удалось остановить агента'))
    }
  }

  return (
    <section className="salary-motivation" aria-label={`Мотивация ${company}`}>
      <div className="salary-motivation-bar">
        <div className="salary-motivation-doc">
          {shown ? (
            <>
              <strong>{shown.document_title || shown.file_name}</strong>
              <span>
                {shown.status === 'archived' ? 'Архивная версия' : 'Действует'} · загружено{' '}
                {formatDate(shown.published_at || shown.created_at)}
                {shown.author ? ` · ${shown.author}` : ''}
              </span>
            </>
          ) : (
            <strong>{data ? 'Положение о премировании не загружено' : 'Загружаю мотивацию…'}</strong>
          )}
        </div>
        {versions.length > 1 ? (
          <label className="salary-version">
            Версия
            <select value={shown?.id ?? 0} onChange={(event) => openVersion(Number(event.target.value))}>
              {versions.map((item) => (
                <option key={item.id} value={item.id}>
                  {versionLabel(item)}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <button
          type="button"
          className="salary-upload"
          disabled={uploading || Boolean(processing)}
          title={processing ? 'Дождитесь конца разбора или остановите его' : 'Агент найдёт в документе должности и их KPI'}
          onClick={() => pickerRef.current?.click()}
        >
          {uploading ? 'Загружаю…' : 'Загрузить положение'}
        </button>
        <input
          ref={pickerRef}
          type="file"
          hidden
          accept={MOTIVATION_DOCUMENT_TYPES.join(',')}
          onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (file) void upload(file)
          }}
        />
      </div>
      <SalarySourcesBar company={company} />
      {notice ? <SalaryNotice onClose={() => setNotice('')}>{notice}</SalaryNotice> : null}
      {loadError ? <SalaryNotice onClose={() => setLoadError('')}>{loadError}</SalaryNotice> : null}
      {processing ? (
        <AgentProgress processing={processing} stopping={stopping} onStop={() => void stop()} />
      ) : failed && failed.id !== hiddenFailure ? (
        <SalaryNotice onClose={() => hideFailure(failed.id)}>
          Разбор «{failed.file_name}» {failed.status === 'cancelled' ? 'остановлен' : 'не удался'}
          {failed.error ? `: ${failed.error}` : ''}. Список не изменился.
        </SalaryNotice>
      ) : null}
      <div className="salary-motivation-body">
        <div className="salary-motivation-list">
          <label className="salary-position-search">
            Служба
            <select
              value={service}
              onChange={(event) => {
                setService(event.target.value)
                setGroup('')
              }}
            >
              <option value="">Все службы</option>
              {services.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>
          <label className="salary-position-search">
            Группа
            <select value={activeGroup} onChange={(event) => setGroup(event.target.value)}>
              <option value="">Все группы</option>
              {groups.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>
          <label className="salary-position-search">
            Должность
            <input
              type="search"
              value={query}
              placeholder="Найти должность"
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
          <p className="salary-note">
            {visible.length} из {positions.length}
          </p>
          {data && !positions.length ? (
            <p className="salary-note">Загрузите положение о премировании: агент найдёт в нём должности и их KPI.</p>
          ) : null}
          {positions.length > 0 && !visible.length ? (
            <p className="salary-note">Такой должности в положении нет.</p>
          ) : null}
          <ul>
            {visible.map((position) => {
              const mark = position.analysis
              return (
                <li key={position.card_no} className="salary-position-row">
                  <button
                    type="button"
                    className={selected?.card_no === position.card_no ? 'is-active' : ''}
                    onClick={() => setCardNo(position.card_no)}
                  >
                    <strong>{position.position}</strong>
                    <span>{placeLine(position)}</span>
                    {mark ? (
                      <em className={`salary-position-mark is-${mark.status}${mark.blocked ? ' has-blocked' : ''}`}>
                        {markLabel(mark)}
                      </em>
                    ) : null}
                  </button>
                  {editable ? (
                    <button
                      type="button"
                      className="salary-position-run"
                      title="Рассчитать зарплату: агент проверит, откуда в 1С брать план и факт по KPI"
                      onClick={() => {
                        setCardNo(position.card_no)
                        setCalculate((value) => ({ cardNo: position.card_no, request: value.request + 1 }))
                      }}
                    >
                      Рассчитать
                    </button>
                  ) : null}
                </li>
              )
            })}
          </ul>
        </div>
        <article className="salary-motivation-card">
          {selected && shown ? (
            <MotivationCard
              key={`${shown.id}-${selected.card_no}`}
              uploadId={shown.id}
              position={selected}
              calculationRule={shown.calculation_rule}
              editable={editable}
              request={calculate.cardNo === selected.card_no ? calculate.request : 0}
              onRequestHandled={calculateHandled}
              onChanged={refresh}
            />
          ) : (
            <p className="salary-empty">
              {positions.length ? 'Выберите должность из списка.' : 'Здесь появятся KPI выбранной должности.'}
            </p>
          )}
        </article>
      </div>
    </section>
  )
}
