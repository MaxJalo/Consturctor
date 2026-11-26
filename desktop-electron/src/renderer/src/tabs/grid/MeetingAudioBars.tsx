const CARD_BARS = 24
const DOCK_BARS = 32

function barsFor(levels: number[], count: number): number[] {
  if (levels.length === count) return levels
  if (!levels.length) return Array.from({ length: count }, () => 0.08)
  return Array.from({ length: count }, (_, index) => {
    const start = Math.floor((index * levels.length) / count)
    const end = Math.max(start + 1, Math.floor(((index + 1) * levels.length) / count))
    let peak = 0
    for (let bin = start; bin < end && bin < levels.length; bin += 1) peak = Math.max(peak, levels[bin] || 0)
    return peak || 0.08
  })
}

export function MeetingAudioBars({
  levels,
  variant
}: {
  levels: number[]
  variant: 'card' | 'dock'
}): React.JSX.Element {
  const dock = variant === 'dock'
  const bars = barsFor(levels, dock ? DOCK_BARS : CARD_BARS)
  const scale = dock ? 26 : 32
  return (
    <div className={dock ? 'mad-bars' : 'meeting-audio-bars'} aria-hidden>
      {bars.map((level, index) => (
        <span key={index} style={{ height: `${Math.max(4, Math.round(Math.min(1, level) * scale))}px` }} />
      ))}
    </div>
  )
}
