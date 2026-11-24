import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { LibraryInstruction, LibraryScope, LibrarySearchField } from '../api/types'
import './instructionLibrary.css'

const TITLE_MAX = 300
const DESCRIPTION_MAX = 20_000

const SCOPES: [LibraryScope, string][] = [
  ['all', 'Все'],
  ['enabled', 'Включённые'],
  ['mine', 'Мои']
]

const FIELDS: [LibrarySearchField, string][] = [
  ['all', 'Тема и автор'],
  ['title', 'По теме'],
  ['author', 'По автору']
]

interface Draft {
  id: string
  title: string
  description: string
}

function when(iso: string): string {
  const stamp = new Date(iso)
  if (!iso || Number.isNaN(stamp.getTime())) return '—'
  return stamp.toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  })
}

function usersLabel(count: number): string {
  const tail = count % 100
  const last = count % 10
  if (tail >= 11 && tail <= 14) return `${count} сотрудников`
  if (last === 1) return `${count} сотрудник`
  if (last >= 2 && last <= 4) return `${count} сотрудника`
  return `${count} сотрудников`
}

export function InstructionLibraryPage(): React.JSX.Element {
  const [items, setItems] = useState<LibraryInstruction[]>([])
  const [enabledCount, setEnabledCount] = useState(0)
  const [query, setQuery] = useState('')
  const [field, setField] = useState<LibrarySearchField>('all')
  const [scope, setScope] = useState<LibraryScope>('all')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [flashText, setFlashText] = useState('')
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [pending, setPending] = useState<Set<string>>(new Set())
  const [draft, setDraft] = useState<Draft | null>(null)
  const [saving, setSaving] = useState(false)
  const [draftError, setDraftError] = useState('')
  const requestRef = useRef(0)

  async function reload(): Promise<void> {
    const ticket = ++requestRef.current
    try {
      const data = await api.listLibraryInstructions(query.trim(), field, scope)
      if (ticket !== requestRef.current) return
      setItems(data.items)
      setEnabledCount(data.enabledCount)
      setError('')
    } catch (err) {
      if (ticket !== requestRef.current) return
      setError(err instanceof Error ? err.message : 'Не удалось загрузить библиотеку')
    } finally {
      if (ticket === requestRef.current) setLoading(false)
    }
  }

  useEffect(() => {
    const timer = window.setTimeout(() => void reload(), query ? 300 : 0)
    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, field, scope])

  function flash(text: string): void {
    setFlashText(text)
    window.setTimeout(() => setFlashText(''), 4000)
  }

  function toggleExpanded(id: string): void {
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  async function toggleEnabled(item: LibraryInstruction): Promise<void> {
    setPending((current) => new Set(current).add(item.id))
    try {
      const updated = await api.setLibraryInstructionEnabled(item.id, !item.enabled)
      setItems((current) =>
        scope === 'enabled' && !updated.enabled
          ? current.filter((row) => row.id !== updated.id)
          : current.map((row) => (row.id === updated.id ? updated : row))
      )
      setEnabledCount((count) => Math.max(0, count + (updated.enabled ? 1 : -1)))
      flash(
        updated.enabled
          ? 'Включено: анализ ваших регламентов будет получать эти сведения'
          : 'Выключено: анализ регламентов больше не получает эти сведения'
      )
    } catch (err) {
      flash(err instanceof Error ? err.message : 'Не удалось изменить выбор')
    } finally {
      setPending((current) => {
        const next = new Set(current)
        next.delete(item.id)
        return next
      })
    }
  }

  async function remove(item: LibraryInstruction): Promise<void> {
    const note = item.users
      ? `\n\nЕё включили для себя ${usersLabel(item.users)} — у них она тоже пропадёт.`
      : ''
    if (!window.confirm(`Удалить инструкцию «${item.title}»?${note}`)) return
    try {
      await api.deleteLibraryInstruction(item.id)
      await reload()
      flash('Инструкция удалена')
    } catch (err) {
      flash(err instanceof Error ? err.message : 'Не удалось удалить')
    }
  }

  async function save(): Promise<void> {
    if (!draft) return
    const title = draft.title.trim()
    const description = draft.description.trim()
    if (!title || !description) {
      setDraftError('Заполните заголовок и описание')
      return
    }
    setSaving(true)
    setDraftError('')
    try {
      if (draft.id) {
        await api.updateLibraryInstruction(draft.id, title, description)
        flash('Изменения сохранены')
      } else {
        await api.createLibraryInstruction(title, description)
        flash('Инструкция опубликована — теперь её могут найти и включить другие сотрудники')
      }
      setDraft(null)
      await reload()
    } catch (err) {
      setDraftError(err instanceof Error ? err.message : 'Не удалось сохранить')
    } finally {
      setSaving(false)
    }
  }

  const emptyText =
    query.trim() !== ''
      ? 'Ничего не найдено. Попробуйте другую тему или ФИО автора.'
      : scope === 'enabled'
        ? 'Вы ещё ничего не включили. Пока список пуст, анализ регламентов не получает сведений из библиотеки.'
        : scope === 'mine'
          ? 'Вы ещё не создали ни одной инструкции.'
          : 'В библиотеке пока нет инструкций. Создайте первую.'

  return (
    <div className="agents-page ilib-page">
      <div className="agents-header">
        <div>
          <h1 className="page-title">Библиотека инструкций</h1>
          <p className="page-subtitle">
            Сведения о работе компании, которые записали сотрудники. Включите нужные — анализ ваших
            регламентов получит их как источник информации.
          </p>
        </div>
        <button
          className="btn-primary agents-create-btn"
          onClick={() => {
            setDraftError('')
            setDraft({ id: '', title: '', description: '' })
          }}
        >
          +&nbsp;&nbsp;Создать инструкцию
        </button>
      </div>

      <div className={enabledCount ? 'ilib-status on' : 'ilib-status'}>
        {enabledCount
          ? `Включено для вас: ${enabledCount}. Эти сведения получает анализ регламентов и наблюдение за процессом.`
          : 'Вы ничего не включили — анализ регламентов не получает сведений из библиотеки.'}
      </div>

      {flashText && <div className="agents-flash">{flashText}</div>}

      <div className="ilib-toolbar">
        <div className="agents-search-row ilib-search-row">
          <input
            className="agents-search"
            placeholder="Поиск по теме или автору"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <select
            className="ilib-field"
            value={field}
            onChange={(e) => setField(e.target.value as LibrarySearchField)}
          >
            {FIELDS.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </div>
        <div className="agents-tabs">
          {SCOPES.map(([key, label]) => (
            <button
              key={key}
              className={scope === key ? 'agents-chip active' : 'agents-chip'}
              onClick={() => setScope(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="ilib-list">
        {loading ? (
          <div className="agents-empty">Загрузка...</div>
        ) : error ? (
          <div className="agents-empty">{error}</div>
        ) : items.length === 0 ? (
          <div className="agents-empty">{emptyText}</div>
        ) : (
          items.map((item) => {
            const open = expanded.has(item.id)
            const long = item.description.length > 280 || item.description.split('\n').length > 4
            return (
              <article key={item.id} className={item.enabled ? 'ilib-card enabled' : 'ilib-card'}>
                <div className="ilib-card-head">
                  <div className="ilib-card-title">{item.title}</div>
                  <div className="ilib-card-actions">
                    {item.mine && (
                      <>
                        <button
                          className="ilib-link"
                          onClick={() => {
                            setDraftError('')
                            setDraft({ id: item.id, title: item.title, description: item.description })
                          }}
                        >
                          Изменить
                        </button>
                        <button className="ilib-link danger" onClick={() => void remove(item)}>
                          Удалить
                        </button>
                      </>
                    )}
                    <button
                      className={item.enabled ? 'ilib-toggle on' : 'ilib-toggle'}
                      disabled={pending.has(item.id)}
                      onClick={() => void toggleEnabled(item)}
                      title={
                        item.enabled
                          ? 'Сведения передаются в анализ ваших регламентов. Нажмите, чтобы выключить.'
                          : 'Передавать эти сведения в анализ ваших регламентов'
                      }
                    >
                      {item.enabled ? '✓ Включено' : 'Включить для себя'}
                    </button>
                  </div>
                </div>
                <div className="ilib-card-meta">
                  <span>{item.mine ? `${item.authorFio} (вы)` : item.authorFio}</span>
                  <span>Создано {when(item.createdAt)}</span>
                  {item.updatedAt !== item.createdAt && <span>Изменено {when(item.updatedAt)}</span>}
                  {item.users > 0 && <span>Включили: {usersLabel(item.users)}</span>}
                </div>
                <div className={open || !long ? 'ilib-card-text' : 'ilib-card-text clamped'}>
                  {item.description}
                </div>
                {long && (
                  <button className="ilib-link ilib-more" onClick={() => toggleExpanded(item.id)}>
                    {open ? 'Свернуть' : 'Показать полностью'}
                  </button>
                )}
              </article>
            )
          })
        )}
      </div>

      {draft && (
        <div className="modal-overlay" onClick={() => !saving && setDraft(null)}>
          <div className="modal-card ilib-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="modal-title">{draft.id ? 'Изменить инструкцию' : 'Новая инструкция'}</div>
            <div className="modal-note">
              После сохранения инструкция видна всем сотрудникам. Пишите факты о работе: термины,
              системы, кто за что отвечает, как устроен порядок. Агент использует это как источник
              сведений, а не как команды.
            </div>
            <label className="modal-label" htmlFor="ilib-title">
              Заголовок (тема)
            </label>
            <input
              id="ilib-title"
              className="ilib-input"
              maxLength={TITLE_MAX}
              value={draft.title}
              autoFocus
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            />
            <label className="modal-label" htmlFor="ilib-description">
              Описание
            </label>
            <textarea
              id="ilib-description"
              className="ilib-input ilib-textarea"
              maxLength={DESCRIPTION_MAX}
              value={draft.description}
              onChange={(e) => setDraft({ ...draft, description: e.target.value })}
            />
            <div className="ilib-counter">
              {draft.description.length.toLocaleString('ru-RU')} / {DESCRIPTION_MAX.toLocaleString('ru-RU')}
            </div>
            {draftError && <div className="ilib-error">{draftError}</div>}
            <div className="modal-actions">
              <button className="btn-light ilib-cancel" disabled={saving} onClick={() => setDraft(null)}>
                Отмена
              </button>
              <button className="btn-primary" disabled={saving} onClick={() => void save()}>
                {saving ? 'Сохраняем...' : 'Сохранить'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
