// Невидимое окно «Видео экрана»: пишет основной экран и каждые 30 секунд отдаёт главному процессу
// законченный WebM. Каждый фрагмент — отдельная запись со своим заголовком, чтобы сервер и Gemini
// могли открыть его сам по себе.

const bridge = window.api.screenWatch
const MIME_TYPES = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']

let config = null
let stream = null
let recorder = null
let timer = 0
let stopping = false
let mime = 'video/webm'

function report(state) {
  bridge.recorderState(state).catch(() => undefined)
}

function finish() {
  if (stream) for (const track of stream.getTracks()) track.stop()
  stream = null
  report({ recording: false })
}

function startFragment() {
  if (stopping || !stream) return
  const parts = []
  const startedAt = Date.now()
  const rec = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: config.bitrate })
  recorder = rec
  rec.ondataavailable = (event) => {
    if (event.data && event.data.size) parts.push(event.data)
  }
  rec.onstop = () => {
    const durationMs = Date.now() - startedAt
    new Blob(parts, { type: mime })
      .arrayBuffer()
      .then((data) => (data.byteLength ? bridge.fragment(data, { startedAt, durationMs, mime }) : null))
      .catch((error) => report({ recording: !stopping, error: `Фрагмент не сохранён: ${error}` }))
      .finally(() => {
        if (stopping && recorder === rec) finish()
      })
  }
  rec.onerror = (event) => {
    clearTimeout(timer)
    report({ recording: false, restart: true, error: `Ошибка записи: ${event.error?.name || 'неизвестно'}` })
  }
  rec.start(1000)
  timer = window.setTimeout(() => {
    if (rec.state !== 'inactive') rec.stop()
    startFragment()
  }, config.fragmentMs)
}

async function start() {
  config = await bridge.recorderInit()
  if (!config || !config.sourceId) {
    report({ recording: false, restart: true, error: 'Не найден экран для записи' })
    return
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        mandatory: {
          chromeMediaSource: 'desktop',
          chromeMediaSourceId: config.sourceId,
          maxFrameRate: config.fps,
          maxWidth: config.maxWidth,
          maxHeight: config.maxHeight
        }
      }
    })
  } catch (error) {
    report({ recording: false, restart: true, error: `Экран не записывается: ${error?.message || error}` })
    return
  }
  const [track] = stream.getVideoTracks()
  if (track) {
    // Сменился монитор или разрешение — главный процесс переоткроет окно с новым экраном.
    track.onended = () => {
      if (stopping) return
      clearTimeout(timer)
      report({ recording: false, restart: true, error: 'Экран перестал записываться' })
    }
  }
  mime = MIME_TYPES.find((type) => MediaRecorder.isTypeSupported(type)) || 'video/webm'
  if (stopping) {
    finish()
    return
  }
  startFragment()
  report({ recording: true })
}

bridge.onRecorderStop(() => {
  stopping = true
  clearTimeout(timer)
  if (recorder && recorder.state !== 'inactive') recorder.stop()
  else finish()
})

void start()
