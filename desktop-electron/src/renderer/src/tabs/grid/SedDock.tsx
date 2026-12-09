import { createContext, useContext } from 'react'
import { ChevronRight, FileStack } from 'lucide-react'
import { SED_DOCK_GROUPS, SED_DOCK_SECTIONS, type SedSectionId } from './sedSections'
import '../../extensions/inDevelopment/inDevelopment.css'

type SedDockValue = {
  section: SedSectionId
  setSection: (id: SedSectionId) => void
}

const SedDockContext = createContext<SedDockValue | null>(null)

export function SedDockProvider({
  section,
  setSection,
  children
}: SedDockValue & { children: React.ReactNode }): React.JSX.Element {
  return <SedDockContext.Provider value={{ section, setSection }}>{children}</SedDockContext.Provider>
}

export function useSedDock(): SedDockValue {
  return useContext(SedDockContext) ?? { section: 'home', setSection: () => undefined }
}

export function SedDock({
  labeled,
  section,
  onSelect
}: {
  labeled: boolean
  section: SedSectionId
  onSelect: (id: SedSectionId) => void
}): React.JSX.Element {
  return (
    <aside
      className={
        labeled
          ? 'child-dock child-dock--light child-dock--labeled child-dock--wide'
          : 'child-dock child-dock--light child-dock--wide'
      }
      aria-label="Разделы СЭД"
    >
      <div className="child-dock-head">
        <span className="child-dock-mark">
          <FileStack size={16} strokeWidth={1.8} aria-hidden />
        </span>
        <span className="child-dock-head-text">
          <strong>СЭД</strong>
          <small>Работа, документы, контуры</small>
        </span>
      </div>
      <nav className="child-dock-nav">
        {SED_DOCK_GROUPS.map((group) => (
          <div key={group.id}>
            <div className="child-dock-group">{group.label}</div>
            {SED_DOCK_SECTIONS.filter((item) => item.group === group.id).map((item) => {
              const Icon = item.icon
              return (
                <button
                  key={item.id}
                  type="button"
                  data-search-id={`sed:${item.id}`}
                  className={section === item.id ? 'child-dock-item is-active' : 'child-dock-item'}
                  title={item.label}
                  aria-label={item.label}
                  aria-current={section === item.id ? 'page' : undefined}
                  onClick={() => onSelect(item.id)}
                >
                  <Icon size={16} strokeWidth={1.8} aria-hidden />
                  <span className="child-dock-label">{item.label}</span>
                  <ChevronRight className="child-dock-chevron" size={14} strokeWidth={1.8} aria-hidden />
                </button>
              )
            })}
          </div>
        ))}
      </nav>
    </aside>
  )
}
