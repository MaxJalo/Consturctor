import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import './createOneCTask.css'

const LIST_MAX_HEIGHT = 280
const LIST_MAX_ITEMS = 200
const SCREEN_GAP = 8

/** Поле ФИО с прокручиваемым списком подсказок (datalist не даёт задать высоту). */
export function FioCombobox({
  value,
  hints,
  placeholder,
  readOnly,
  onChange
}: {
  value: string
  hints: string[]
  placeholder?: string
  readOnly?: boolean
  onChange: (value: string) => void
}): React.JSX.Element {
  const listId = useId()
  const inputRef = useRef<HTMLInputElement | null>(null)
  const listRef = useRef<HTMLUListElement | null>(null)
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const [pos, setPos] = useState({ top: 0, left: 0, width: 0, up: false, capped: false })

  const items = useMemo(() => {
    const words = value.trim().toLowerCase().replace(/ё/g, 'е').split(/\s+/).filter(Boolean)
    if (!words.length) return hints.slice(0, LIST_MAX_ITEMS)
    return hints
      .filter((fio) => {
        const key = fio.toLowerCase().replace(/ё/g, 'е')
        return words.every((word) => key.includes(word))
      })
      .slice(0, LIST_MAX_ITEMS)
  }, [hints, value])

  const place = useCallback((): void => {
    const box = inputRef.current?.getBoundingClientRect()
    if (!box) return
    const up = window.innerHeight - box.bottom < LIST_MAX_HEIGHT + 16 && box.top > LIST_MAX_HEIGHT + 16
    const list = listRef.current
    let width = box.width
    let capped = false
    if (list) {
      const previous = list.style.width
      list.style.width = 'max-content'
      const content = Math.ceil(list.getBoundingClientRect().width)
      list.style.width = previous
      const maxWidth = Math.max(box.width, window.innerWidth - SCREEN_GAP * 2)
      width = Math.min(Math.max(box.width, content), maxWidth)
      capped = content > width + 1
    }
    let left = box.left
    if (left + width > window.innerWidth - SCREEN_GAP) {
      left = Math.max(SCREEN_GAP, window.innerWidth - SCREEN_GAP - width)
    }
    setPos({ top: up ? box.top - 4 : box.bottom + 4, left, width, up, capped })
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    place()
  }, [open, items, place])

  useEffect(() => {
    if (!open) return
    const onMove = (): void => place()
    window.addEventListener('resize', onMove)
    document.addEventListener('scroll', onMove, true)
    return () => {
      window.removeEventListener('resize', onMove)
      document.removeEventListener('scroll', onMove, true)
    }
  }, [open, place])

  useEffect(() => {
    setActive(-1)
  }, [items])

  useEffect(() => {
    if (active < 0) return
    const node = listRef.current?.children[active] as HTMLElement | undefined
    node?.scrollIntoView({ block: 'nearest' })
  }, [active])

  const pick = (fio: string): void => {
    onChange(fio)
    setOpen(false)
  }

  return (
    <>
      <input
        ref={inputRef}
        className="onec-reconnect-input"
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        autoComplete="off"
        value={value}
        placeholder={placeholder}
        readOnly={readOnly}
        onFocus={() => {
          if (!readOnly) setOpen(true)
        }}
        onBlur={() => setOpen(false)}
        onChange={(event) => {
          if (readOnly) return
          onChange(event.target.value)
          setOpen(true)
        }}
        onKeyDown={(event) => {
          if (readOnly) return
          if (event.key === 'ArrowDown') {
            event.preventDefault()
            setOpen(true)
            setActive((current) => Math.min(items.length - 1, current + 1))
          } else if (event.key === 'ArrowUp') {
            event.preventDefault()
            setActive((current) => Math.max(0, current - 1))
          } else if (event.key === 'Enter' && open && active >= 0 && items[active]) {
            event.preventDefault()
            pick(items[active])
          } else if (event.key === 'Escape') {
            setOpen(false)
          }
        }}
      />
      {open && !readOnly && items.length
        ? createPortal(
            <ul
              ref={listRef}
              id={listId}
              role="listbox"
              className={`tc-combo-list${pos.capped ? ' is-capped' : ''}`}
              style={{
                top: pos.top,
                left: pos.left,
                width: pos.width || undefined,
                maxHeight: LIST_MAX_HEIGHT,
                transform: pos.up ? 'translateY(-100%)' : undefined
              }}
            >
              {items.map((fio, index) => (
                <li
                  key={`${fio}-${index}`}
                  role="option"
                  title={fio}
                  aria-selected={index === active}
                  className={index === active ? 'is-active' : undefined}
                  onMouseDown={(event) => {
                    event.preventDefault()
                    pick(fio)
                  }}
                  onMouseEnter={() => setActive(index)}
                >
                  {fio}
                </li>
              ))}
            </ul>,
            document.body
          )
        : null}
    </>
  )
}
