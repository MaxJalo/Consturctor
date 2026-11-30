import { desktopCapturer, screen } from 'electron'

export interface CaptureScreen {
  id: string
  bounds: Electron.Rectangle
  scaleFactor: number
  primary: boolean
}

// A zero thumbnail makes Windows return only the primary monitor.
const THUMBNAIL = { width: 150, height: 150 }
let primarySource: Electron.DesktopCapturerSource | null = null

export function primaryCaptureSource(): Electron.DesktopCapturerSource | null {
  return primarySource
}

/** Every connected monitor as a capture source, placed on the virtual desktop. */
export async function captureScreens(): Promise<CaptureScreen[]> {
  const displays = screen.getAllDisplays()
  const primary = screen.getPrimaryDisplay()
  const sources = await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: THUMBNAIL })
  const used = new Set<number>()
  const list: CaptureScreen[] = []
  const pending: Electron.DesktopCapturerSource[] = []

  const add = (sourceId: string, display: Electron.Display): void => {
    used.add(display.id)
    list.push({
      id: sourceId,
      bounds: display.bounds,
      scaleFactor: display.scaleFactor,
      primary: display.id === primary.id
    })
  }

  for (const source of sources) {
    const display = displays.find((item) => source.display_id !== '' && String(item.id) === String(source.display_id))
    if (display && !used.has(display.id)) add(source.id, display)
    else pending.push(source)
  }
  const rest = displays.filter((item) => !used.has(item.id))
  pending.forEach((source, index) => {
    const display = rest[index]
    if (display) add(source.id, display)
  })
  const primaryId = list.find((item) => item.primary)?.id || list[0]?.id
  primarySource = sources.find((item) => item.id === primaryId) || sources[0] || null
  return list
}
