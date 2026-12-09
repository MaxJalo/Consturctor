import { useCallback, useEffect, useState } from 'react'
import { OrchSlotMain } from '../../layout/GridSlots'
import { requestSedGuide, SedFrame } from './SedFrame'
import { SedDockProvider, useSedDock } from './SedDock'
import {
  SED_DOCK_GROUPS,
  SED_DOCK_SECTIONS,
  sedGroupLabel,
  sedSection,
  type SedHostSection,
  type SedSectionId
} from './sedSections'
import './mailGrid.css'
import './sedFrame.css'

export function SedJournalTab({
  openDocumentId = '',
  initialSection = 'home'
}: {
  openDocumentId?: string
  initialSection?: SedSectionId
}): React.JSX.Element {
  const [section, setSection] = useState<SedSectionId>(initialSection)
  useEffect(() => {
    if (initialSection) setSection(initialSection)
  }, [initialSection])
  return (
    <SedDockProvider section={section} setSection={setSection}>
      <SedJournalBody openDocumentId={openDocumentId} />
    </SedDockProvider>
  )
}

const FALLBACK_NAV: SedHostSection[] = SED_DOCK_SECTIONS.filter((item) => item.id !== 'create').map((item) => ({
  path: item.path,
  label: item.label,
  group: item.group
}))

function SedJournalBody({ openDocumentId }: { openDocumentId: string }): React.JSX.Element {
  const dock = useSedDock()
  const current = sedSection(dock.section)
  const [remote, setRemote] = useState<SedHostSection[] | null>(null)
  const [path, setPath] = useState(current.path)
  useEffect(() => {
    setPath(current.path)
  }, [current.path])
  const catalog = (remote ?? FALLBACK_NAV).filter((item) => item.group !== 'processes' && item.path !== '/create')
  const groups = [...new Set(catalog.map((item) => item.group))]
  const known = SED_DOCK_GROUPS.map((item) => item.id)
  const ordered = [...known.filter((id) => groups.includes(id)), ...groups.filter((id) => !known.includes(id as (typeof known)[number]))]
  const group = catalog.some((item) => item.group === dockGroup(path, catalog)) ? dockGroup(path, catalog) : ordered[0] || 'work'
  const pages = catalog.filter((item) => item.group === group)
  const onRoute = useCallback((next: string) => {
    setPath(next)
  }, [])
  return (
    <OrchSlotMain spanAll heavyEmbed>
      <div className="orch-heavy-embed sed-mail">
        <div className="sed-nav">
          <div className="sed-nav-groups" role="tablist" aria-label="Группы СЭД">
            {ordered.map((id) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={group === id}
                className={group === id ? 'is-active' : ''}
                onClick={() => {
                  const first = catalog.find((item) => item.group === id)
                  if (first) setPath(first.path)
                }}
              >
                {sedGroupLabel(id)}
              </button>
            ))}
          </div>
          <div className="sed-nav-tools">
            <button type="button" className="sed-host-btn" onClick={requestSedGuide}>
              Проводник
            </button>
            <button type="button" className="sed-nav-create" onClick={() => setPath('/create')}>
              Создать
            </button>
          </div>
          <div className="sed-nav-pages" role="tablist" aria-label="Страницы раздела">
            {pages.map((section) => (
              <button
                key={section.path}
                type="button"
                role="tab"
                aria-selected={path === section.path}
                className={path === section.path ? 'is-active' : ''}
                onClick={() => setPath(section.path)}
              >
                {section.label}
              </button>
            ))}
          </div>
        </div>
        <SedFrame
          key="sed-embed-wide"
          path={path}
          onRoute={onRoute}
          onSections={setRemote}
          followPageSearch
          openDocumentId={openDocumentId}
        />
      </div>
    </OrchSlotMain>
  )
}

function dockGroup(path: string, catalog: SedHostSection[]): string {
  return catalog.find((item) => item.path === path)?.group || 'work'
}
