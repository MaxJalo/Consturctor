import { useEffect, useState, type ComponentProps } from 'react'
import { api } from '../api/client'
import { PlatformAgentPage, platformAgentIdFromNotes } from '../agentPlatform/PlatformAgentPage'
import { AgentRunPage } from './AgentRunPage'

type AgentRunRouterProps = ComponentProps<typeof AgentRunPage>

// workflowId → id агента платформы; '' — обычный агент Constructor.
const platformIds = new Map<string, string>()

/** Агента, созданного кнопкой «+» (notes = platform:<id>), запускает платформа конфигурации 2. */
export function AgentRunRouter(props: AgentRunRouterProps): React.JSX.Element {
  const { workflowId } = props
  const [platformId, setPlatformId] = useState<string | undefined>(() => platformIds.get(workflowId))

  useEffect(() => {
    if (platformId !== undefined) return
    let alive = true
    api
      .getWorkflow(workflowId)
      .then((record) => {
        const found = platformAgentIdFromNotes(record.notes)
        platformIds.set(workflowId, found)
        if (alive) setPlatformId(found)
      })
      .catch(() => {
        if (alive) setPlatformId('')
      })
    return () => {
      alive = false
    }
  }, [platformId, workflowId])

  if (platformId === undefined) return <div className="center-state" aria-busy="true" />
  if (platformId) {
    return (
      <PlatformAgentPage
        workflowId={workflowId}
        source={{ kind: 'platform', agentId: platformId }}
        title={props.title}
        autoStart={props.autoStart}
        onBack={props.onBack}
      />
    )
  }
  return <AgentRunPage {...props} />
}
