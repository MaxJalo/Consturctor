import './meetingAudioTransport.css'

type TransportPhase = 'starting' | 'recording' | 'paused' | 'saving'

export function MeetingAudioTransport({
  variant,
  phase,
  onToggle,
  onStop
}: {
  variant: 'card' | 'dock'
  phase: TransportPhase
  onToggle: () => void
  onStop: () => void
}): React.JSX.Element {
  const saving = phase === 'saving'
  const paused = phase === 'paused'

  if (phase === 'starting') {
    return (
      <div className={`mat mat-${variant}`}>
        <button type="button" className="mat-btn is-stop" title="Отмена" aria-label="Отмена" onClick={onStop}>
          <StopMark />
        </button>
      </div>
    )
  }

  return (
    <div className={`mat mat-${variant}`}>
      <button
        type="button"
        className={paused ? 'mat-btn is-play' : 'mat-btn'}
        title={paused ? 'Продолжить' : 'Приостановить'}
        aria-label={paused ? 'Продолжить' : 'Приостановить'}
        disabled={saving}
        onClick={onToggle}
      >
        {paused ? <PlayMark /> : <PauseMark />}
      </button>
      <button
        type="button"
        className="mat-btn is-stop"
        title="Закончить"
        aria-label="Закончить"
        disabled={saving}
        onClick={onStop}
      >
        <StopMark />
      </button>
    </div>
  )
}

function PauseMark(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <rect x="6" y="4" width="4.2" height="16" rx="1.4" />
      <rect x="13.8" y="4" width="4.2" height="16" rx="1.4" />
    </svg>
  )
}

function PlayMark(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path d="M8 4.8v14.4l12-7.2z" />
    </svg>
  )
}

function StopMark(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <rect x="6.5" y="6.5" width="11" height="11" rx="2" />
    </svg>
  )
}
