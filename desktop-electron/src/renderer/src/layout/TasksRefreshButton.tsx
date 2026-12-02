import { RefreshCw } from 'lucide-react'
import { useGridDataRefreshContext } from '../workplace/GridDataRefreshContext'
import { useSpecV04SourcesContext } from '../workplace/SpecV04SourcesProvider'

/** Шапка вкладки «Задачи»: заново читает открытые задачи из 1С, не из прошлого списка. */
export function TasksRefreshButton(): React.JSX.Element {
  const { forceRefresh } = useGridDataRefreshContext()
  const { erpRefreshing } = useSpecV04SourcesContext()

  return (
    <button
      type="button"
      className="spec-btn-outline spec-header-action-compact docflow-refresh-btn"
      title="Заново загрузить задачи из 1С"
      disabled={erpRefreshing}
      onClick={() => forceRefresh()}
    >
      <RefreshCw size={14} className={erpRefreshing ? 'is-spinning' : ''} aria-hidden />
      {erpRefreshing ? 'Обновляем…' : 'Обновить'}
    </button>
  )
}
