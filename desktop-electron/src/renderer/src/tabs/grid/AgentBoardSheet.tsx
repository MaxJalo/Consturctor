import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { apiPost } from '../../agentPlatform/api/client'
import { TodayTilesStrip } from './HomeToday'
import {
  boardIsEmpty,
  FrameErrorGate,
  frameHeight,
  frameSrc,
  serviceNote,
  tileFigures,
  tileHint,
  tileTooltip,
  type BoardArea,
  type BoardTile,
  type BoardTone
} from './agentBoard'
import { useAgentBoard } from './useAgentBoard'
import './agentBoard.css'

const TONE_WORDS: Record<Exclude<BoardTone, ''>, string> = {
  green: 'в норме',
  yellow: 'внимание',
  red: 'плохо'
}

function AgentTile({ tile }: { tile: BoardTile }): React.JSX.Element {
  const { main, rest } = tileFigures(tile)
  const hint = tileHint(tile)
  return (
    <div className={`ht-metric agent-board-tile${tile.tone ? ` is-${tile.tone}` : ''}`} title={tileTooltip(tile)}>
      <span className="ht-metric-value">
        <span className="agent-board-main">{main}</span>
        {rest ? <span className="agent-board-rest">{rest}</span> : null}
        {tile.tone ? (
          <i className="agent-board-light" role="img" aria-label={TONE_WORDS[tile.tone]} />
        ) : null}
      </span>
      <span className="ht-metric-label agent-board-label">{tile.title}</span>
      {hint ? <span className="ht-metric-hint agent-board-hint">{hint}</span> : null}
    </div>
  )
}

function AgentArea({
  area,
  base,
  frames
}: {
  area: BoardArea
  base: string
  frames: Map<string, HTMLIFrameElement>
}): React.JSX.Element {
  const frame = useRef<HTMLIFrameElement | null>(null)
  const loaded = useRef(false)
  const src = frameSrc(base, area)
  const data = useRef(area.data)
  const [content, setContent] = useState<number | null>(null)

  useEffect(() => {
    const onMessage = (event: MessageEvent): void => {
      const message = event.data as { type?: unknown; height?: unknown } | null
      if (!message || message.type !== 'board:size' || event.source !== frame.current?.contentWindow) return
      if (typeof message.height === 'number' && Number.isFinite(message.height)) setContent(message.height)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [])

  const sendData = useCallback((): void => {
    frame.current?.contentWindow?.postMessage({ type: 'board:data', data: data.current }, '*')
  }, [])

  const bindFrame = useCallback(
    (element: HTMLIFrameElement | null) => {
      frame.current = element
      if (!element) return
      frames.set(area.id, element)
      return () => {
        if (frames.get(area.id) === element) frames.delete(area.id)
      }
    },
    [area.id, frames]
  )

  useEffect(() => {
    loaded.current = false
  }, [src])

  useEffect(() => {
    data.current = area.data
    if (loaded.current) sendData()
    // Данные новые, только когда вырос data_rev: каждый опрос листа приносит тот же JSON новым объектом.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [area.data_rev, sendData])

  const note = serviceNote(area.service)
  const live = area.service.state === 'running'
  return (
    <section className={`ht-card agent-board-area${area.width === 'full' ? ' is-full' : ''}`}>
      <div className="ht-card-h">
        <h2>{area.title}</h2>
        <span className="ht-quiet agent-board-owner" title={`Область ведёт агент «${area.agent.title}»`}>
          {live ? <i className="agent-board-live" role="img" aria-label="Данные обновляет сервис агента" /> : null}
          {area.agent.title}
        </span>
      </div>
      {note ? <p className="ht-note">{note}</p> : null}
      <iframe
        key={src}
        ref={bindFrame}
        className="agent-board-frame"
        title={area.title}
        src={src}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        style={{ height: frameHeight(content, area.height) }}
        onLoad={() => {
          loaded.current = true
          sendData()
        }}
      />
    </section>
  )
}

/** Лист «ИИ-агенты»: плитки и области ведут агенты платформы инструментами board.*, человек лист смотрит. */
export function AgentBoardSheet({ active }: { active: boolean }): React.JSX.Element {
  const { board, base, error } = useAgentBoard(active)
  const frames = useMemo(() => new Map<string, HTMLIFrameElement>(), [])
  const areas = useRef<BoardArea[]>([])

  useEffect(() => {
    areas.current = board?.areas ?? []
  }, [board])

  useEffect(() => {
    const gate = new FrameErrorGate()
    const onMessage = (event: MessageEvent): void => {
      const message = event.data as { type?: unknown; message?: unknown } | null
      if (!message || message.type !== 'board:error') return
      const area = areas.current.find((item) => frames.get(item.id)?.contentWindow === event.source)
      const text = String(message.message ?? '').slice(0, 500)
      if (!area || !gate.allow(area.id, area.code_rev, text)) return
      void apiPost(`/api/v1/board/areas/${area.id}/errors`, { message: text }).catch(() => undefined)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [frames])

  const tiles = board?.tiles ?? []
  return (
    <div className="home-today agent-board">
      <header className="ht-hello">
        <div>
          <h1>Лист ИИ-агентов</h1>
          <p>Плитки и области ведут агенты платформы, здесь их можно только смотреть</p>
        </div>
      </header>
      {error ? <p className="ht-note ht-error agent-board-status">{error}</p> : null}
      {!board && !error ? <p className="ht-note agent-board-status">Загружаем лист агентов…</p> : null}

      {tiles.length ? (
        <TodayTilesStrip watch={tiles.map((tile) => tile.id).join(',')}>
          {tiles.map((tile) => (
            <AgentTile key={tile.id} tile={tile} />
          ))}
        </TodayTilesStrip>
      ) : null}

      {board && boardIsEmpty(board) ? (
        <section className="ht-card agent-board-empty">
          <div className="ht-card-h">
            <h2>Пока пусто</h2>
          </div>
          <p className="ht-note">
            Агенты платформы добавляют сюда плитки план-факт и значения, а ниже — свои области: таблицы, списки,
            календари и окна с живыми данными. Агент пишет сюда, только если его об этом попросить: добавьте в
            задачу «покажи результат на вкладке Сегодня».
          </p>
        </section>
      ) : null}

      {board?.areas.length ? (
        <div className="agent-board-areas">
          {board.areas.map((area) => (
            <AgentArea key={area.id} area={area} base={base} frames={frames} />
          ))}
        </div>
      ) : null}
    </div>
  )
}
