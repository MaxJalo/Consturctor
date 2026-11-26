import { useState } from 'react'
import { Mic } from 'lucide-react'
import { formatElapsed } from '@shared/meetingWav'
import { meetingInstanceKey, type MeetingEvent } from '../../utils/outlookMeetings'
import { MeetingAudioBars } from './MeetingAudioBars'
import { MeetingAudioTransport } from './MeetingAudioTransport'
import {
  shortMeetingAudioDir,
  useMeetingAudioCoarse,
  useMeetingAudioFine
} from './meetingAudioStore'

export function MeetingAudioControls({
  meeting,
  onTranscribe,
  transcribeBusy = false
}: {
  meeting: MeetingEvent
  onTranscribe?: (path: string) => void
  transcribeBusy?: boolean
}): React.JSX.Element {
  const key = meetingInstanceKey(meeting)
  const coarse = useMeetingAudioCoarse()
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState('')
  const live = starting || (coarse.meetingKey === key && coarse.phase !== 'idle')
  const blocked = !live && coarse.phase !== 'idle' && coarse.meetingKey !== key
  const saved = coarse.savedByMeeting[key]
  const error = startError || (coarse.errorMeetingKey === key ? coarse.error : '')

  async function start(): Promise<void> {
    setStartError('')
    setStarting(true)
    let warmup: MediaStream | null = null
    try {
      if (!window.api.meetingAudio) {
        setStartError('Аудиозапись доступна в приложении Оркестратор')
        return
      }
      // The click is in this window. Grant the mic here, then the plaque window
      // opens its own stream — that one stays visible when Оркестратор is minimized.
      warmup = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: false,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1
        },
        video: false
      })
      const result = await window.api.meetingAudio.begin({
        meetingKey: key,
        subject: meeting.subject || 'Совещание'
      })
      if (!result.ok && result.error) setStartError(result.error)
    } catch (err) {
      setStartError(microphoneError(err))
    } finally {
      warmup?.getTracks().forEach((track) => track.stop())
      setStarting(false)
    }
  }

  return (
    <div className="meeting-audio-block">
      {live ? (
        <MeetingAudioLive meetingKey={key} />
      ) : (
        <button
          type="button"
          className="cal-btn meeting-audio-start"
          onClick={() => void start()}
          disabled={blocked || starting}
          title={blocked ? 'Сначала закончите текущую аудиозапись' : 'Записать звук с микрофона в WAV'}
        >
          <Mic size={16} aria-hidden />
          Начать аудиозапись
        </button>
      )}
      {!live && saved ? (
        <div className="meeting-audio-saved-row">
          <p className="meeting-audio-saved">
            Файл сохранён:{' '}
            <button type="button" title={saved.path} onClick={() => void window.api.meetingAudio.reveal(saved.path)}>
              {saved.name}
            </button>
            {saved.dir ? <span className="meeting-audio-saved-dir">{shortMeetingAudioDir(saved.dir)}</span> : null}
          </p>
          {onTranscribe ? (
            <button
              type="button"
              className="cal-btn primary meeting-audio-transcribe"
              disabled={transcribeBusy}
              title={transcribeBusy ? 'Уже идёт формирование протокола' : 'Отправить запись на расшифровку и запустить агента протокола'}
              onClick={() => onTranscribe(saved.path)}
            >
              {transcribeBusy ? 'Запуск…' : 'Расшифровать'}
            </button>
          ) : null}
        </div>
      ) : null}
      {error ? <p className="meeting-protocol-error">{error}</p> : null}
    </div>
  )
}

function microphoneError(err: unknown): string {
  const name = err instanceof DOMException ? err.name : ''
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
    return 'Нет доступа к микрофону. Разрешите его в параметрах Windows.'
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return 'Микрофон не найден.'
  if (name === 'NotReadableError') return 'Микрофон занят другим приложением.'
  if (err instanceof Error && err.message.trim()) return err.message
  return 'Не удалось начать аудиозапись.'
}

function MeetingAudioLive({ meetingKey }: { meetingKey: string }): React.JSX.Element {
  const audio = useMeetingAudioFine()
  const mine = audio.meetingKey === meetingKey && audio.phase !== 'idle'
  const phase = mine ? audio.phase : 'starting'
  const elapsed = mine ? audio.elapsedMs : 0
  const levels = mine ? audio.levels : []
  const saving = phase === 'saving'
  const paused = phase === 'paused'

  async function command(action: 'pause' | 'resume' | 'stop'): Promise<void> {
    await window.api.meetingAudio.command(action)
  }

  const phaseText = paused
    ? 'Пауза'
    : saving
      ? 'Сохраняем…'
      : phase === 'recording'
        ? ''
        : 'Подключаем микрофон…'

  return (
    <div className="meeting-audio-live" role="status">
      {phaseText ? <span className="meeting-audio-phase">{phaseText}</span> : null}
      <div className="meeting-audio-live-row">
        <span className={paused ? 'meeting-audio-dot is-paused' : 'meeting-audio-dot'} />
        <span className="meeting-audio-time">{formatElapsed(elapsed)}</span>
        <MeetingAudioBars levels={levels} variant="card" />
        <MeetingAudioTransport
          variant="card"
          phase={phase === 'starting' ? 'starting' : paused ? 'paused' : saving ? 'saving' : 'recording'}
          onToggle={() => void command(paused ? 'resume' : 'pause')}
          onStop={() => void command('stop')}
        />
      </div>
    </div>
  )
}
