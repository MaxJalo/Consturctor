import { useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { TileArrow } from './HomeToday'
import './agentBoard.css'

type Sheet = 'today' | 'agents'
type Move = { from: Sheet; to: Sheet }
type Edges = { top: number; left: number; right: number }

const MOVE_MS = 420
const EASING = 'cubic-bezier(0.22, 0.61, 0.36, 1)'
const EDGE_GAP = 12

function scrollerOf(element: HTMLElement | null): HTMLElement | null {
  return element?.closest<HTMLElement>('.orch-grid') ?? null
}

function prefersReducedMotion(): boolean {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
}

/** Середина видимой части вкладки по высоте и её края: там висят стрелки, как бы ни прокрутили лист. */
function useScrollerEdges(root: RefObject<HTMLElement | null>): Edges | null {
  const [edges, setEdges] = useState<Edges | null>(null)
  useLayoutEffect(() => {
    const scroller = scrollerOf(root.current)
    if (!scroller) return
    const measure = (): void => {
      const rect = scroller.getBoundingClientRect()
      const next = {
        top: Math.round(rect.top + rect.height / 2),
        left: Math.round(rect.left + EDGE_GAP),
        right: Math.round(rect.left + scroller.clientLeft + scroller.clientWidth - EDGE_GAP)
      }
      setEdges((prev) =>
        prev && prev.top === next.top && prev.left === next.left && prev.right === next.right ? prev : next
      )
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(scroller)
    window.addEventListener('resize', measure)
    return () => {
      observer.disconnect()
      window.removeEventListener('resize', measure)
    }
  }, [root])
  return edges
}

/**
 * Два листа вкладки «Сегодня»: свой и лист ИИ-агентов. Стрелка справа уводит на лист агентов, слева — обратно.
 * Лист агентов монтируется при первом переходе и дальше живёт скрытым, как и «Сегодня», пока открыт другой.
 */
export function TodaySheets({
  children,
  agents
}: {
  children: ReactNode
  agents: (active: boolean) => ReactNode
}): React.JSX.Element {
  const root = useRef<HTMLDivElement>(null)
  const track = useRef<HTMLDivElement>(null)
  const [sheet, setSheet] = useState<Sheet>('today')
  const [move, setMove] = useState<Move | null>(null)
  const [agentsMounted, setAgentsMounted] = useState(false)
  const scrolls = useRef<Record<Sheet, number>>({ today: 0, agents: 0 })
  const landing = useRef<{ animation: Animation | null; scrollTop: number } | null>(null)
  const edges = useScrollerEdges(root)

  const go = (to: Sheet): void => {
    if (move || to === sheet) return
    setAgentsMounted(true)
    setMove({ from: sheet, to })
  }

  useLayoutEffect(() => {
    if (!move) return
    const scroller = scrollerOf(root.current)
    const current = scroller?.scrollTop ?? 0
    scrolls.current[move.from] = current
    const target = scrolls.current[move.to]
    const land = (animation: Animation | null): void => {
      landing.current = { animation, scrollTop: target }
      setSheet(move.to)
      setMove(null)
    }
    const element = track.current
    if (!element || typeof element.animate !== 'function' || prefersReducedMotion()) {
      land(null)
      return
    }
    // Входящий лист встаёт там, где его прокрутили в прошлый раз, относительно текущей прокрутки вкладки.
    const incoming = element.querySelector<HTMLElement>(`[data-sheet="${move.to}"]`)
    if (incoming) incoming.style.transform = `translateY(${current - target}px)`
    const forward = move.to === 'agents'
    const animation = element.animate(
      [
        { transform: forward ? 'translateX(0)' : 'translateX(-100%)' },
        { transform: forward ? 'translateX(-100%)' : 'translateX(0)' }
      ],
      { duration: MOVE_MS, easing: EASING, fill: 'forwards' }
    )
    animation.onfinish = () => land(animation)
  }, [move])

  useLayoutEffect(() => {
    const done = landing.current
    if (!done || move) return
    landing.current = null
    track.current?.querySelectorAll<HTMLElement>('[data-sheet]').forEach((element) => {
      element.style.transform = ''
    })
    done.animation?.cancel()
    const scroller = scrollerOf(root.current)
    if (scroller) scroller.scrollTop = done.scrollTop
  }, [sheet, move])

  const shown = (name: Sheet): boolean => sheet === name || move?.from === name || move?.to === name
  const onToday = sheet === 'today'

  return (
    <div className={`today-sheets${move ? ' is-moving' : ''}${onToday ? '' : ' is-agents'}`} ref={root}>
      <div className="today-sheets-track" ref={track}>
        <div className={`today-sheet${shown('today') ? '' : ' is-parked'}`} data-sheet="today" aria-hidden={!onToday || undefined}>
          {children}
        </div>
        {agentsMounted ? (
          <div
            className={`today-sheet${shown('agents') ? '' : ' is-parked'}`}
            data-sheet="agents"
            aria-hidden={onToday || undefined}
          >
            {agents(sheet === 'agents' || move?.to === 'agents')}
          </div>
        ) : null}
      </div>
      {edges ? (
        <button
          type="button"
          className={`ht-metrics-arrow today-sheets-arrow ${onToday ? 'is-next' : 'is-back'}`}
          style={{ top: edges.top, left: onToday ? edges.right : edges.left }}
          aria-label={onToday ? 'Открыть «ИИ-агенты сегодня»' : 'Вернуться к листу «Сегодня»'}
          title={onToday ? 'ИИ-агенты сегодня' : 'Сегодня'}
          onClick={() => go(onToday ? 'agents' : 'today')}
        >
          <TileArrow dir={onToday ? 'right' : 'left'} />
        </button>
      ) : null}
    </div>
  )
}
