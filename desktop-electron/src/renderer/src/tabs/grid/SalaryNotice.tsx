import type { ReactNode } from 'react'
import { X } from 'lucide-react'

/** Жёлтая плашка вкладки «Зарплата» с крестиком: человек убирает её, когда прочитал. */
export function SalaryNotice({ children, onClose }: { children: ReactNode; onClose: () => void }): React.JSX.Element {
  return (
    <div className="salary-motivation-notice" role="status">
      <p>{children}</p>
      <button type="button" className="salary-notice-close" aria-label="Скрыть" title="Скрыть" onClick={onClose}>
        <X size={14} aria-hidden />
      </button>
    </div>
  )
}
