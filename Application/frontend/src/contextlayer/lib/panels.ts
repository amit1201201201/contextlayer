import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  // Aliased: the unprefixed names would shadow the DOM `PointerEvent` that the
  // window-level move handler below is actually typed against.
  type PointerEvent as ReactPointerEvent,
} from 'react'

/**
 * Panel layout state — persisted, resizable, keyboard-operable.
 *
 * An enterprise shell remembers how somebody left it. A rail that resets to
 * 252px on every reload is a rail that is re-adjusted on every reload, and the
 * people most affected are the ones here all day on a laptop screen.
 *
 * Two primitives, both deliberately small:
 *
 * · `usePersisted` — state that survives a reload, and **fails silently**.
 *   Storage throws in private mode, under quota, and when an enterprise policy
 *   disables it. A layout preference is not worth an error dialog, so every
 *   access is wrapped and a failure simply means the default.
 * · `useResizable` — a drag handle that is also a real, focusable
 *   `role="separator"`. Resize that only works with a mouse is resize that
 *   excludes keyboard users from a decision about their own screen.
 */

function read<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key)
    if (raw === null) return fallback
    return JSON.parse(raw) as T
  } catch {
    // Corrupt JSON from an older build, or storage refused outright.
    return fallback
  }
}

function write<T>(key: string, value: T) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* quota, private mode, policy — never fatal for a layout preference */
  }
}

/**
 * State mirrored into `localStorage`.
 *
 * The write is debounced: a resize drag sets state once per animation frame,
 * and a synchronous `localStorage.setItem` at 60Hz is a measurable jank source
 * on the exact interaction that most needs to feel smooth.
 */
export function usePersisted<T>(key: string, initial: T) {
  const [value, setValue] = useState<T>(() => read(key, initial))

  useEffect(() => {
    const t = window.setTimeout(() => write(key, value), 200)
    return () => window.clearTimeout(t)
  }, [key, value])

  return [value, setValue] as const
}

export interface ResizableOptions {
  /** Storage key. Namespaced by caller, e.g. `helix.rail.width`. */
  key: string
  initial: number
  min: number
  max: number
  /**
   * Which side of the panel the handle sits on. A left-docked rail has its
   * handle on the `right`; a right-docked drawer has it on the `left`. This
   * decides which drag direction grows the panel.
   */
  edge: 'left' | 'right'
  /** Accessible name for the separator, e.g. "Resize navigation". */
  label: string
}

export function useResizable({ key, initial, min, max, edge, label }: ResizableOptions) {
  const [size, setSize] = usePersisted(key, initial)
  const [dragging, setDragging] = useState(false)

  // A stored width outlives the code that set it. If a later build narrows the
  // allowed range, clamp on read rather than trusting what is in storage —
  // otherwise one user is stuck with a 900px rail no version can produce.
  const clamp = useCallback((n: number) => Math.min(max, Math.max(min, Math.round(n))), [min, max])
  useEffect(() => {
    setSize((s) => clamp(s))
  }, [clamp, setSize])

  const frame = useRef<number | null>(null)
  const latest = useRef(size)
  const dir = edge === 'right' ? 1 : -1

  const onPointerDown = useCallback(
    (e: ReactPointerEvent<HTMLDivElement>) => {
      // Ignore secondary buttons: a right-click on the handle should open a
      // context menu, not start an invisible drag.
      if (e.button !== 0) return
      e.preventDefault()

      const startX = e.clientX
      const startSize = size
      setDragging(true)

      // While dragging, the cursor must not flicker as it crosses other
      // elements, and a fast drag must not select the page text it passes over.
      const prevCursor = document.body.style.cursor
      const prevSelect = document.body.style.userSelect
      document.body.style.cursor = 'col-resize'
      document.body.style.userSelect = 'none'

      function onMove(ev: PointerEvent) {
        latest.current = clamp(startSize + dir * (ev.clientX - startX))
        // rAF-throttled, but the frame reads a REF rather than a captured
        // value — so intermediate moves are coalesced to the most recent
        // position instead of the first one seen in this frame.
        if (frame.current === null) {
          frame.current = window.requestAnimationFrame(() => {
            frame.current = null
            setSize(latest.current)
          })
        }
      }

      function stop() {
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', stop)
        window.removeEventListener('pointercancel', stop)
        if (frame.current !== null) {
          window.cancelAnimationFrame(frame.current)
          frame.current = null
          setSize(latest.current)
        }
        document.body.style.cursor = prevCursor
        document.body.style.userSelect = prevSelect
        setDragging(false)
      }

      // Listeners go on `window`, not the handle: a drag that outruns the
      // pointer leaves the 5px handle immediately, and a handle-scoped
      // listener would drop the drag the moment it did.
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', stop)
      window.addEventListener('pointercancel', stop)
    },
    [size, clamp, dir, setSize],
  )

  const onKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLDivElement>) => {
      const step = e.shiftKey ? 48 : 16
      if (e.key === 'ArrowRight') {
        e.preventDefault()
        setSize((s) => clamp(s + dir * step))
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault()
        setSize((s) => clamp(s - dir * step))
      } else if (e.key === 'Home') {
        e.preventDefault()
        setSize(min)
      } else if (e.key === 'End') {
        e.preventDefault()
        setSize(max)
      } else if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        setSize(initial)
      }
    },
    [clamp, dir, initial, min, max, setSize],
  )

  // Double-click restores the default — the standard escape hatch for a panel
  // dragged somewhere unusable.
  const onDoubleClick = useCallback(() => setSize(initial), [initial, setSize])

  useEffect(() => {
    return () => {
      if (frame.current !== null) window.cancelAnimationFrame(frame.current)
    }
  }, [])

  return {
    size,
    setSize,
    dragging,
    separatorProps: {
      role: 'separator' as const,
      'aria-orientation': 'vertical' as const,
      'aria-label': label,
      'aria-valuenow': size,
      'aria-valuemin': min,
      'aria-valuemax': max,
      tabIndex: 0,
      onPointerDown,
      onKeyDown,
      onDoubleClick,
    },
  }
}
