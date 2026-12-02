import { useEffect } from 'react'
import { X } from 'lucide-react'

/** Правая карточка журнала. Пока строка не выбрана, её нет в вёрстке — таблица на всю ширину. */
export function DocflowCardFrame({
  label,
  onClose,
  children
}: {
  label: string
  onClose: () => void
  children: React.ReactNode
}): React.JSX.Element {
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return
      if (document.querySelector('[role="dialog"], .docflow-split.is-protocol-print')) return
      onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <aside className="docflow-side wp-card" aria-label={label}>
      <button type="button" className="tasks-detail-close" aria-label="Скрыть карточку" onClick={onClose}>
        <X size={16} aria-hidden />
      </button>
      {children}
    </aside>
  )
}
