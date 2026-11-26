import { useSyncExternalStore } from 'react'
import {
  readMeetingAudioState,
  silentLevels,
  type MeetingAudioPhase,
  type MeetingAudioState
} from '@shared/meetingWav'

export interface SavedMeetingAudio {
  path: string
  dir: string
  name: string
}

export interface MeetingAudioCoarse {
  phase: MeetingAudioPhase
  meetingKey: string
  error: string
  errorMeetingKey: string
  savedByMeeting: Record<string, SavedMeetingAudio>
}

export interface MeetingAudioFine {
  phase: MeetingAudioPhase
  meetingKey: string
  elapsedMs: number
  levels: number[]
}

const SILENT = silentLevels()
let coarse: MeetingAudioCoarse = {
  phase: 'idle',
  meetingKey: '',
  error: '',
  errorMeetingKey: '',
  savedByMeeting: {}
}
let fine: MeetingAudioFine = {
  phase: 'idle',
  meetingKey: '',
  elapsedMs: 0,
  levels: SILENT
}
let revision = 0
let listening = false
const coarseListeners = new Set<() => void>()
const fineListeners = new Set<() => void>()

function fileName(filePath: string): string {
  const normalized = filePath.replace(/\\/g, '/')
  const index = normalized.lastIndexOf('/')
  return index >= 0 ? normalized.slice(index + 1) : filePath
}

function apply(state: MeetingAudioState): void {
  revision += 1
  const live = state.phase !== 'idle'
  fine = {
    phase: state.phase,
    meetingKey: live ? state.meetingKey : '',
    elapsedMs: state.elapsedMs,
    levels: state.levels.length ? state.levels : SILENT
  }
  fineListeners.forEach((listener) => listener())

  let savedByMeeting = coarse.savedByMeeting
  if (state.phase === 'idle' && state.path && state.meetingKey) {
    const prev = savedByMeeting[state.meetingKey]
    if (!prev || prev.path !== state.path) {
      savedByMeeting = {
        ...savedByMeeting,
        [state.meetingKey]: { path: state.path, dir: state.dir, name: fileName(state.path) }
      }
    }
  }
  const next: MeetingAudioCoarse = {
    phase: live ? state.phase : 'idle',
    meetingKey: live ? state.meetingKey : '',
    error: live ? '' : state.error,
    errorMeetingKey: !live && state.error ? state.meetingKey : '',
    savedByMeeting
  }
  if (
    coarse.phase === next.phase &&
    coarse.meetingKey === next.meetingKey &&
    coarse.error === next.error &&
    coarse.errorMeetingKey === next.errorMeetingKey &&
    coarse.savedByMeeting === next.savedByMeeting
  ) {
    return
  }
  coarse = next
  coarseListeners.forEach((listener) => listener())
}

function mergeSaved(incoming: Record<string, SavedMeetingAudio>): void {
  let savedByMeeting = coarse.savedByMeeting
  let changed = false
  for (const [key, row] of Object.entries(incoming)) {
    if (!key || !row?.path) continue
    if (savedByMeeting[key]) continue
    if (!changed) {
      savedByMeeting = { ...savedByMeeting }
      changed = true
    }
    savedByMeeting[key] = { path: row.path, dir: row.dir || '', name: row.name || fileName(row.path) }
  }
  if (!changed) return
  coarse = { ...coarse, savedByMeeting }
  coarseListeners.forEach((listener) => listener())
}

function ensureListening(): void {
  if (listening || typeof window === 'undefined' || !window.api?.meetingAudio) return
  listening = true
  window.api.meetingAudio.onState((payload) => {
    const state = readMeetingAudioState(payload)
    if (state) apply(state)
  })
  void window.api.meetingAudio.snapshot().then((payload) => {
    if (revision > 0) return
    const state = readMeetingAudioState(payload)
    if (state) apply(state)
  })
  void window.api.meetingAudio.saved().then(mergeSaved).catch(() => undefined)
}

export function useMeetingAudioCoarse(): MeetingAudioCoarse {
  return useSyncExternalStore(
    (listener) => {
      ensureListening()
      coarseListeners.add(listener)
      return () => coarseListeners.delete(listener)
    },
    () => coarse,
    () => coarse
  )
}

export function useMeetingAudioFine(): MeetingAudioFine {
  return useSyncExternalStore(
    (listener) => {
      ensureListening()
      fineListeners.add(listener)
      return () => fineListeners.delete(listener)
    },
    () => fine,
    () => fine
  )
}

export function shortMeetingAudioDir(dir: string): string {
  const normalized = dir.replace(/\//g, '\\')
  const marker = 'Оркестратор\\Совещания'
  const index = normalized.toLowerCase().lastIndexOf(marker.toLowerCase())
  if (index >= 0) return normalized.slice(index)
  return normalized
}
