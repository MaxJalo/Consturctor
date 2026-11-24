import { presentAgentText } from './agentfeed/formatAgentText'

interface FormationBannerProps {
  title: string
  output: string
  running: boolean
  awaiting: boolean
  mode?: 'formation' | 'run'
  onOpen: () => void
  onStop?: () => void
}

/** Strip markdown/formatting to a compact single-ish line for the banner. */
function plainPreview(text: string): string {
  const cleaned = presentAgentText(text || '')
    .replace(/[`*_>#]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  return cleaned
}

export function FormationBanner({
  title,
  output,
  running,
  awaiting,
  mode = 'formation',
  onOpen,
  onStop
}: FormationBannerProps): React.JSX.Element {
  const preview = plainPreview(output)
  const statusLabel = awaiting
    ? 'Ждёт ваш ответ'
    : running
      ? mode === 'run'
        ? 'Выполняется'
        : 'Формируется'
      : 'В работе'
  return (
    <div className="formation-banner">
      <span className={`formation-banner-dot${running ? ' busy' : awaiting ? ' wait' : ''}`} />
      <div className="formation-banner-copy">
        <div className="formation-banner-title">
          <span className="formation-banner-name">{title || 'ИИ-агент'}</span>
          <span className="formation-banner-status">{statusLabel}</span>
        </div>
        <div
          className="formation-banner-text"
          title={preview || (mode === 'run' ? 'Агент выполняется…' : 'Агент формируется…')}
        >
          {preview || (mode === 'run' ? 'Агент выполняется…' : 'Агент формируется…')}
        </div>
      </div>
      {onStop ? (
        <button className="formation-banner-stop" onClick={onStop}>
          Остановить
        </button>
      ) : null}
      <button className="formation-banner-open" onClick={onOpen}>
        Перейти
      </button>
    </div>
  )
}
