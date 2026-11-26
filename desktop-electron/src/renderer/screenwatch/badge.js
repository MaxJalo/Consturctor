// Плашка «Идёт запись экрана» в левом нижнем углу: видна, даже когда окно Конструктора закрыто.

const bridge = window.api.screenWatch
const badge = document.getElementById('badge')
const title = document.getElementById('title')
const hint = document.getElementById('hint')
const pauseButton = document.getElementById('pause')
const stopButton = document.getElementById('stop')

let current = null
let busy = false

function clock(ms) {
  if (!ms) return ''
  return new Date(ms).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

function dayText(status) {
  const index = status.days.indexOf(status.day)
  const number = index >= 0 ? index + 1 : Math.max(1, status.days.length)
  return `день ${number} из ${status.daysTotal}`
}

function render(status) {
  current = status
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
  badge.className = `badge ${tone}`
  title.textContent = text
  hint.textContent = status.error && !status.paused ? status.error : `Конструктор · ${dayText(status)}`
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

pauseButton.addEventListener('click', () => act(() => bridge.pause(!current?.paused)))
stopButton.addEventListener('click', () => act(() => bridge.stop()))

// A short press on the caption opens Constructor. A drag moves the plaque and stays there.
badge.addEventListener('pointerdown', (event) => {
  if (event.button !== 0 || (event.target instanceof Element && event.target.closest('button'))) return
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
