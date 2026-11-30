// Невидимое окно «Видео экрана»: пишет все мониторы в один кадр и каждые 30 секунд отдаёт
// главному процессу законченный WebM. Каждый фрагмент — отдельная запись со своим заголовком,
// чтобы сервер и Gemini могли открыть его сам по себе.

const bridge = window.api.screenWatch
const MIME_TYPES = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']

let config = null
let stream = null
let recorder = null
let timer = 0
let drawTimer = 0
let stopping = false
let mime = 'video/webm'
const tiles = []

function report(state) {
  bridge.recorderState(state).catch(() => undefined)
}

function evenSize(value) {
  const rounded = Math.max(2, Math.round(value))
  return rounded - (rounded % 2)
}

function releaseCapture() {
  if (drawTimer) window.clearInterval(drawTimer)
  drawTimer = 0
  while (tiles.length) {
    const tile = tiles.pop()
    tile.video.srcObject = null
    tile.video.remove()
    for (const track of tile.stream.getTracks()) track.stop()
  }
  if (stream) for (const track of stream.getTracks()) track.stop()
  stream = null
}

function finish() {
  releaseCapture()
  report({ recording: false })
}

function watchTrack(track) {
  if (!track) return
  track.onended = () => {
    if (stopping) return
    clearTimeout(timer)
    report({ recording: false, restart: true, error: 'Экран перестал записываться' })
  }
}

function captureSource(sourceId, limits) {
  const mandatory = {
    chromeMediaSource: 'desktop',
    chromeMediaSourceId: sourceId,
    maxFrameRate: config.fps
  }
  if (limits) {
    mandatory.maxWidth = limits.maxWidth
    mandatory.maxHeight = limits.maxHeight
  }
  return navigator.mediaDevices.getUserMedia({ audio: false, video: { mandatory } })
}

async function captureSourceRetry(sourceId) {
  try {
    return await captureSource(sourceId)
  } catch {
    await new Promise((resolve) => window.setTimeout(resolve, 400))
    return captureSource(sourceId)
  }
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

// All monitors share one frame, placed as they sit on the virtual desktop.
async function startComposite(screens) {
  const minX = Math.min(...screens.map((item) => item.bounds.x))
  const minY = Math.min(...screens.map((item) => item.bounds.y))
  const maxX = Math.max(...screens.map((item) => item.bounds.x + item.bounds.width))
  const maxY = Math.max(...screens.map((item) => item.bounds.y + item.bounds.height))
  const totalW = Math.max(1, maxX - minX)
  const totalH = Math.max(1, maxY - minY)
  const scale = Math.min(1, config.compositeMaxWidth / totalW, config.compositeMaxHeight / totalH)
  const canvas = document.createElement('canvas')
  canvas.width = evenSize(totalW * scale)
  canvas.height = evenSize(totalH * scale)
  const ctx = canvas.getContext('2d')
  for (const scr of screens) {
    let captured
    try {
      captured = await captureSourceRetry(scr.id)
    } catch {
      continue
    }
    const video = document.createElement('video')
    video.muted = true
    video.playsInline = true
    video.srcObject = captured
    try {
      await video.play()
    } catch {
      // a hidden window may reject play(); the frames still arrive
    }
    tiles.push({ video, stream: captured, bounds: scr.bounds })
    watchTrack(captured.getVideoTracks()[0])
  }
  if (!tiles.length) throw new Error('ни один экран не открылся')
  const draw = () => {
    ctx.fillStyle = '#000'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    for (const tile of tiles) {
      if (!tile.video.videoWidth) continue
      ctx.drawImage(
        tile.video,
        Math.round((tile.bounds.x - minX) * scale),
        Math.round((tile.bounds.y - minY) * scale),
        Math.round(tile.bounds.width * scale),
        Math.round(tile.bounds.height * scale)
      )
    }
  }
  draw()
  drawTimer = window.setInterval(draw, Math.max(50, Math.round(1000 / config.fps)))
  stream = canvas.captureStream(config.fps)
}

async function start() {
  config = await bridge.recorderInit()
  const screens = (config && config.screens) || []
  if (!config || (!config.sourceId && !screens.length)) {
    report({ recording: false, restart: true, error: 'Не найден экран для записи' })
    return
  }
  try {
    if (screens.length > 1) {
      await startComposite(screens)
      config.bitrate = Math.min(4_000_000, config.bitrate * screens.length)
    } else {
      stream = await captureSource(config.sourceId || screens[0].id, config)
      watchTrack(stream.getVideoTracks()[0])
    }
  } catch (error) {
    releaseCapture()
    report({ recording: false, restart: true, error: `Экран не записывается: ${error?.message || error}` })
    return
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
