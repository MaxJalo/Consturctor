import { useRef, useState } from 'react'
import { formatElapsed } from '@shared/meetingWav'
import { MeetingAudioBars } from './MeetingAudioBars'
import { MeetingAudioTransport } from './MeetingAudioTransport'
import { dockPause, dockResume, dockStop, useDockCapture } from './meetingAudioEngine'
import './meetingAudioDock.css'

if (new URLSearchParams(window.location.search).get('view') === 'meeting-audio') {
  document.documentElement.classList.add('meeting-audio-dock')
}

export function MeetingAudioDock(): React.JSX.Element {
  const audio = useDockCapture()
  const paused = audio.phase === 'paused'
  const saving = audio.phase === 'saving'
  const saved = audio.phase === 'idle' && Boolean(audio.path)

  const subject = audio.subject.trim()
  const status = saved
    ? `Файл сохранён: ${fileName(audio.path)}`
    : paused
      ? 'Пауза'
      : saving
        ? 'Сохраняем…'
        : audio.phase === 'recording'
          ? ''
          : audio.error || 'Подключаем микрофон…'
  const headline = saved ? status : subject || status
  const aside = !saved && subject && status ? status : ''
  const drag = usePlaqueDrag()
  const transcribe = usePlaqueTranscribe(saved ? audio : null)

  return (
    <div className="mad-shell">
      <section
        className={['mad-card', paused ? 'is-paused' : '', drag.dragging ? 'is-dragging' : ''].filter(Boolean).join(' ')}
        aria-label="Аудиозапись совещания"
        onPointerDown={drag.onPointerDown}
        onPointerMove={drag.onPointerMove}
        onPointerUp={drag.onPointerUp}
        onPointerCancel={drag.onPointerUp}
      >
        <div className="mad-title">
          <span className="mad-subject" title={headline || undefined}>
            {headline}
          </span>
          {transcribe.error ? (
            <span className="mad-status is-error" title={transcribe.error}>
              {transcribe.error}
            </span>
          ) : aside ? (
            <span className="mad-status">{aside}</span>
          ) : null}
        </div>
        <div className="mad-row">
          <span className={paused ? 'mad-dot is-paused' : 'mad-dot'} />
          <span className="mad-time">{formatElapsed(audio.elapsedMs)}</span>
          <MeetingAudioBars levels={audio.levels} variant="dock" />
          {audio.phase === 'starting' || audio.phase === 'recording' || paused || saving ? (
            <MeetingAudioTransport
              variant="dock"
              phase={audio.phase === 'starting' ? 'starting' : paused ? 'paused' : saving ? 'saving' : 'recording'}
              onToggle={paused ? dockResume : dockPause}
              onStop={dockStop}
            />
          ) : saved ? (
            <button
              type="button"
              className="mad-transcribe"
              disabled={transcribe.pending}
              title="Отправить запись на расшифровку и запустить агента протокола"
              onClick={() => void transcribe.start()}
            >
              {transcribe.pending ? 'Запуск…' : 'Расшифровать'}
            </button>
          ) : null}
        </div>
      </section>
    </div>
  )
}

function usePlaqueTranscribe(audio: { meetingKey: string; path: string; subject: string } | null): {
  pending: boolean
  error: string
  start: () => Promise<void>
} {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  async function start(): Promise<void> {
    if (!audio || pending) return
    setError('')
    setPending(true)
    try {
      const result = await window.api.meetingAudio.transcribe({
        meetingKey: audio.meetingKey,
        path: audio.path,
        subject: audio.subject
      })
      if (!result.ok) {
        setError(result.error || 'Не удалось запустить расшифровку')
        setPending(false)
      }
    } catch (err) {
      setError(err instanceof Error && err.message.trim() ? err.message : 'Не удалось запустить расшифровку')
      setPending(false)
    }
  }

  return { pending, error, start }
}

function usePlaqueDrag(): {
  dragging: boolean
  onPointerDown: (event: React.PointerEvent<HTMLElement>) => void
  onPointerMove: (event: React.PointerEvent<HTMLElement>) => void
  onPointerUp: (event: React.PointerEvent<HTMLElement>) => void
} {
  const [dragging, setDragging] = useState(false)
  const drag = useRef<{ pointerId: number; x: number; y: number } | null>(null)
  const frame = useRef(0)
  const pending = useRef<{ dx: number; dy: number } | null>(null)

  function finish(event: React.PointerEvent<HTMLElement>): void {
    const current = drag.current
    if (!current || current.pointerId !== event.pointerId) return
    drag.current = null
    if (frame.current) cancelAnimationFrame(frame.current)
    frame.current = 0
    pending.current = null
    setDragging(false)
    window.api.meetingAudio.dragEnd()
  }

  return {
    dragging,
    onPointerDown(event) {
      if (event.button !== 0) return
      if (event.target instanceof Element && event.target.closest('button')) return
      event.currentTarget.setPointerCapture(event.pointerId)
      drag.current = { pointerId: event.pointerId, x: event.screenX, y: event.screenY }
      setDragging(true)
      window.api.meetingAudio.dragStart()
    },
    onPointerMove(event) {
      const current = drag.current
      if (!current || current.pointerId !== event.pointerId) return
      pending.current = { dx: event.screenX - current.x, dy: event.screenY - current.y }
      if (frame.current) return
      frame.current = requestAnimationFrame(() => {
        frame.current = 0
        const next = pending.current
        pending.current = null
        if (!next || !drag.current) return
        window.api.meetingAudio.dragMove(next.dx, next.dy)
      })
    },
    onPointerUp: finish
  }
}

function fileName(filePath: string): string {
  const normalized = filePath.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  return index >= 0 ? normalized.slice(index + 1) : filePath
}
