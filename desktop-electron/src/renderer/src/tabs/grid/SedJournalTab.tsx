import { useCallback, useEffect, useState } from 'react'
import { OrchSlotMain } from '../../layout/GridSlots'
import { SedFrame } from './SedFrame'
import { SedDockProvider, useSedDock } from './SedDock'
import { SED_DOCK_GROUPS, SED_DOCK_SECTIONS, sedDockIdForPath, sedSection, type SedSectionId } from './sedSections'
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

function SedJournalBody({ openDocumentId }: { openDocumentId: string }): React.JSX.Element {
  const dock = useSedDock()
  const current = sedSection(dock.section)
  const group = SED_DOCK_GROUPS.some((item) => item.id === current.group) ? current.group : 'work'
  const pages = SED_DOCK_SECTIONS.filter((item) => item.group === group && item.id !== 'create')
  const onRoute = useCallback(
    (path: string) => {
      const id = sedDockIdForPath(path)
      if (id) dock.setSection(id)
    },
    [dock]
  )
  return (
    <OrchSlotMain spanAll heavyEmbed>
      <div className="orch-heavy-embed sed-mail">
        <div className="sed-nav">
          <div className="sed-nav-groups" role="tablist" aria-label="Группы СЭД">
            {SED_DOCK_GROUPS.map((item) => (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={group === item.id}
                className={group === item.id ? 'is-active' : ''}
                onClick={() => {
                  const first = SED_DOCK_SECTIONS.find((section) => section.group === item.id && section.id !== 'create')
                  if (first) dock.setSection(first.id)
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
          <button type="button" className="sed-nav-create" onClick={() => dock.setSection('create')}>
            Создать
          </button>
          <div className="sed-nav-pages" role="tablist" aria-label="Страницы раздела">
            {pages.map((section) => (
              <button
                key={section.id}
                type="button"
                role="tab"
                aria-selected={dock.section === section.id}
                className={dock.section === section.id ? 'is-active' : ''}
                onClick={() => dock.setSection(section.id)}
              >
                {section.label}
              </button>
            ))}
          </div>
        </div>
        <SedFrame
          key="sed-embed-wide"
          path={current.path}
          onRoute={onRoute}
          followPageSearch
          openDocumentId={openDocumentId}
        />
      </div>
    </OrchSlotMain>
  )
}
