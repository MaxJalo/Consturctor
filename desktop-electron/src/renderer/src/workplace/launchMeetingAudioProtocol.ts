import type { UserProfile } from '../api/types'
import {
  ensureOutlookMeetings,
  findNextMeetingOccurrence,
  meetingInstanceKey,
  parseMeetingTime,
  type MeetingEvent
} from '../utils/outlookMeetings'
import { erpActorFio } from './userContext'
import { buildProtocolMessage, resolveProtocolAgentWorkflowId } from './meetingProtocolAgent'
import { startPlatformProtocolRun, uploadRunAudio } from './platformProtocolRun'
import {
  loadMeetingProtocol,
  saveMeetingProtocol,
  type MeetingProtocolRecord
} from './meetingProtocolStore'

const inflight = new Map<string, Promise<MeetingProtocolRecord>>()

function fileName(filePath: string): string {
  const normalized = filePath.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  return index >= 0 ? normalized.slice(index + 1) : filePath
}

function dayFromKey(meetingKey: string): string {
  const day = meetingKey.slice(meetingKey.lastIndexOf('|') + 1)
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? day : ''
}

/** Same upload and agent run as choosing an audio file on the meeting card. */
export async function beginMeetingProtocolFromAudio(
  meeting: MeetingEvent,
  audioPath: string,
  actorFio: string
): Promise<MeetingProtocolRecord> {
  const token = `${meetingInstanceKey(meeting)}|${audioPath}`
  const pending = inflight.get(token)
  if (pending) return pending
  const job = runMeetingProtocol(meeting, audioPath, actorFio)
  inflight.set(token, job)
  try {
    return await job
  } finally {
    inflight.delete(token)
  }
}

async function runMeetingProtocol(
  meeting: MeetingEvent,
  audioPath: string,
  actorFio: string
): Promise<MeetingProtocolRecord> {
  try {
    const [workflowId, nextMeetingStart] = await Promise.all([
      resolveProtocolAgentWorkflowId(),
      Promise.race([
        findNextMeetingOccurrence(meeting, actorFio).catch(() => ''),
        new Promise<string>((resolve) => window.setTimeout(() => resolve(''), 20_000))
      ])
    ])
    const files = await uploadRunAudio(workflowId, [audioPath])
    const platformSessionId = await startPlatformProtocolRun(
      workflowId,
      buildProtocolMessage(meeting, audioPath, { nextMeetingStart, files })
    )
    return {
      workflowId,
      runId: '',
      backendRunId: '',
      status: 'running',
      audioPath,
      audioName: fileName(audioPath),
      startedAt: new Date().toISOString(),
      reportFileId: '',
      reportName: '',
      reportUrl: '',
      stage: 'protocol',
      mode: 'create',
      protocolWorkflowId: workflowId,
      nextMeetingStart,
      platformSessionId
    }
  } catch (err) {
    throw err instanceof Error ? err : new Error('Не удалось запустить расшифровку')
  }
}

async function meetingForRecording(meetingKey: string, subject: string, owner: string): Promise<MeetingEvent> {
  const day = dayFromKey(meetingKey)
  const stamp = day ? parseMeetingTime(`${day}T12:00:00`) : null
  const loaded = await ensureOutlookMeetings('day', stamp || new Date(), { owner }).catch(() => null)
  const found = loaded?.meetings.find((item) => meetingInstanceKey(item) === meetingKey)
  if (found) return found
  const id = day ? meetingKey.slice(0, meetingKey.lastIndexOf('|')) : meetingKey
  return {
    id,
    subject: subject || 'Совещание',
    start: day ? `${day}T00:00:00` : '',
    end: '',
    location: '',
    organizer: '',
    attendees: '',
    owner
  }
}

/** Plaque asks the main window to transcribe a saved recording. */
export function installSavedMeetingTranscribe(user: UserProfile): () => void {
  const userId = user.id.trim()
  if (!userId || typeof window.api.meetingAudio.onTranscribeRequest !== 'function') return () => undefined
  return window.api.meetingAudio.onTranscribeRequest((request) => {
    void (async () => {
      const reply = (ok: boolean, error = ''): void => {
        window.api.meetingAudio.transcribeResult({ requestId: request.requestId, ok, error })
      }
      try {
        const meeting = await meetingForRecording(request.meetingKey, request.subject, erpActorFio(user))
        const existing = loadMeetingProtocol(userId, meeting)
        if (existing?.status === 'running') {
          reply(false, 'Уже идёт формирование протокола')
          return
        }
        const record = await beginMeetingProtocolFromAudio(meeting, request.path, erpActorFio(user))
        saveMeetingProtocol(userId, meeting, record)
        reply(true)
      } catch (err) {
        reply(false, err instanceof Error && err.message.trim() ? err.message : 'Не удалось запустить расшифровку')
      }
    })()
  })
}
