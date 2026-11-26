// Плашка «Идёт запись экрана» в левом нижнем углу: видна, даже когда окно Конструктора закрыто.

const bridge = window.api.screenWatch
const badge = document.getElementById('badge')
const title = document.getElementById('title')
const hint = document.getElementById('hint')
const pauseButton = document.getElementById('pause')
const stopButton = document.getElementById('stop')
const away = document.getElementById('away')
const awayText = document.getElementById('away-text')
const awayCancel = document.getElementById('away-cancel')

let current = null
let busy = false
let asking = false

function clock(ms) {
  if (!ms) return ''
  return new Date(ms).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

function dayText(status) {
  const index = status.days.indexOf(status.day)
  const number = index >= 0 ? index + 1 : Math.max(1, status.days.length)
  return `день ${number} из ${status.daysTotal}`
}

function openAsk() {
  if (asking) {
    awayText.focus()
    return
  }
  asking = true
  badge.classList.add('asking')
  away.hidden = false
  awayText.value = ''
  void bridge.pausePrompt(true).then(() => awayText.focus())
}

function closeAsk() {
  if (!asking) return
  asking = false
  badge.classList.remove('asking')
  away.hidden = true
  awayText.value = ''
  void bridge.pausePrompt(false)
}

function render(status) {
  current = status
  if (status?.paused && asking) closeAsk()
  if (!status || !status.armed) return
  let tone = 'idle'
  let text = 'Наблюдение включено'
  if (status.paused) {
    tone = 'paused'
    text = status.pausedAt ? `Запись на паузе с ${clock(status.pausedAt)}` : 'Запись на паузе'
  } else if (status.recording) {
    tone = 'live'
    text = 'Идёт запись экрана'
  } else if (status.locked) {
    text = 'Пауза — компьютер заблокирован'
  } else if (status.error) {
    text = 'Запись готовится…'
  }
  badge.className = `badge ${tone}${asking ? ' asking' : ''}`
  title.textContent = text
  hint.textContent =
    status.paused && status.pausedComment
      ? status.pausedComment
      : status.error && !status.paused
        ? status.error
        : `Конструктор · ${dayText(status)}`
  hint.title = hint.textContent
  pauseButton.title = status.paused ? 'Продолжить запись' : 'Поставить на паузу'
  pauseButton.disabled = busy
  stopButton.disabled = busy
}

async function act(action) {
  if (busy) return
  busy = true
  render(current)
  try {
    const next = await action()
    if (next) current = next
  } catch {
    /* состояние придёт следующей рассылкой */
  } finally {
    busy = false
    render(current)
  }
}

pauseButton.addEventListener('click', () => {
  if (current?.paused) act(() => bridge.pause(false))
  else openAsk()
})
stopButton.addEventListener('click', () => act(() => bridge.stop()))
awayCancel.addEventListener('click', () => closeAsk())
away.addEventListener('submit', (event) => {
  event.preventDefault()
  const note = awayText.value.trim()
  if (busy) return
  act(async () => {
    const next = await bridge.pause(true, note)
    closeAsk()
    return next
  })
})
awayText.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeAsk()
  }
})
bridge.onAskPause(() => openAsk())

// A short press on the caption opens Constructor. A drag moves the plaque and stays there.
badge.addEventListener('pointerdown', (event) => {
  if (asking) return
  if (event.button !== 0 || (event.target instanceof Element && event.target.closest('button, form'))) return
  const start = { sx: event.screenX, sy: event.screenY }
  let origin = null
  let queued = null
  let frame = 0
  let dragged = false
  badge.classList.add('dragging')
  badge.setPointerCapture(event.pointerId)
  const flush = () => {
    frame = 0
    if (!origin || !queued) return
    bridge.moveTo(origin.x + queued.x - start.sx, origin.y + queued.y - start.sy)
  }
  const onMove = (ev) => {
    if (Math.abs(ev.screenX - start.sx) + Math.abs(ev.screenY - start.sy) > 4) dragged = true
    queued = { x: ev.screenX, y: ev.screenY }
    if (!frame) frame = requestAnimationFrame(flush)
  }
  const onUp = () => {
    badge.classList.remove('dragging')
    badge.removeEventListener('pointermove', onMove)
    badge.removeEventListener('pointerup', onUp)
    badge.removeEventListener('pointercancel', onUp)
    if (frame) cancelAnimationFrame(frame)
    flush()
    if (!dragged) void bridge.openMain()
  }
  badge.addEventListener('pointermove', onMove)
  badge.addEventListener('pointerup', onUp)
  badge.addEventListener('pointercancel', onUp)
  bridge.bounds().then((box) => {
    if (box) origin = { x: box.x, y: box.y }
  })
})

bridge.onStatus(render)
bridge.status().then(render)
