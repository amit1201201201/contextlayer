import { useEffect, useId, useRef, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { cx, Eyebrow } from './ui'

/**
 * Drawer — a side panel for one thing.
 *
 * **There is deliberately no `tabs` prop, and there never will be.** The rule
 * from the User Journey document is that every detail view is a route: the
 * moment a panel needs tabs it has become a screen with its own sections, its
 * own deep links and its own back button, and a drawer can give it none of
 * those. Somebody arriving at "the third tab of the drawer that opens from row
 * 12" has no URL to arrive by. If you find yourself wanting tabs here, the
 * answer is a route.
 *
 * A drawer is for a single focused task alongside the list you came from —
 * inspect one connection, edit one binding, read one proposal.
 */

// ---------------------------------------------------------------------------
//  Shared overlay mechanics — also used by ConfirmDialog and JobModal
// ---------------------------------------------------------------------------
const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])'

/**
 * Traps Tab inside the panel, restores focus to whatever opened it, and closes
 * on Escape. An overlay that lets focus wander back to the page underneath is
 * an overlay a screen reader user is standing outside of.
 */
export function useOverlay(
  open: boolean,
  panel: RefObject<HTMLElement>,
  onClose?: () => void,
  opts: { closeOnEscape?: boolean } = {},
) {
  const restoreTo = useRef<HTMLElement | null>(null)
  const closeOnEscape = opts.closeOnEscape ?? true

  useEffect(() => {
    if (!open) return
    restoreTo.current = document.activeElement as HTMLElement | null

    const scrollbar = window.innerWidth - document.documentElement.clientWidth
    const prevOverflow = document.body.style.overflow
    const prevPad = document.body.style.paddingRight
    document.body.style.overflow = 'hidden'
    if (scrollbar > 0) document.body.style.paddingRight = `${scrollbar}px`

    const node = panel.current
    const first = node?.querySelector<HTMLElement>(FOCUSABLE)
    ;(first ?? node)?.focus()

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && closeOnEscape) {
        e.stopPropagation()
        onClose?.()
        return
      }
      if (e.key !== 'Tab') return
      const el = panel.current
      if (!el) return
      const items = Array.from(el.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (i) => i.offsetParent !== null || i === document.activeElement,
      )
      if (!items.length) {
        e.preventDefault()
        el.focus()
        return
      }
      const firstItem = items[0]
      const lastItem = items[items.length - 1]
      if (e.shiftKey && document.activeElement === firstItem) {
        e.preventDefault()
        lastItem.focus()
      } else if (!e.shiftKey && document.activeElement === lastItem) {
        e.preventDefault()
        firstItem.focus()
      }
    }

    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      document.body.style.overflow = prevOverflow
      document.body.style.paddingRight = prevPad
      restoreTo.current?.focus?.()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, closeOnEscape])
}

export function Portal({ children }: { children: ReactNode }) {
  if (typeof document === 'undefined') return null
  return createPortal(children, document.body)
}

// ---------------------------------------------------------------------------
//  Drawer
// ---------------------------------------------------------------------------
export function Drawer({
  open,
  onClose,
  title,
  eyebrow,
  sub,
  footer,
  width = 520,
  side = 'right',
  children,
  className,
  bodyClass,
}: {
  open: boolean
  onClose: () => void
  title: ReactNode
  eyebrow?: string
  sub?: ReactNode
  /** Actions live here, pinned. A long panel whose Save is off-screen has none. */
  footer?: ReactNode
  width?: number
  side?: 'right' | 'left'
  children: ReactNode
  className?: string
  bodyClass?: string
}) {
  const panel = useRef<HTMLDivElement>(null)
  const auto = useId()
  const titleId = `dw${auto}-t`
  const reduce = useReducedMotion()
  useOverlay(open, panel, onClose)

  const dx = side === 'right' ? 24 : -24

  return (
    <Portal>
      <AnimatePresence>
        {open && (
          <motion.div
            className="fixed inset-0 z-drawer"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: reduce ? 0 : 0.15 }}
          >
            <div className="scrim" onClick={onClose} aria-hidden="true" />
            <motion.div
              ref={panel}
              role="dialog"
              aria-modal="true"
              aria-labelledby={titleId}
              tabIndex={-1}
              initial={{ x: dx, opacity: 0 }}
              animate={{ x: 0, opacity: 1 }}
              exit={{ x: dx, opacity: 0 }}
              transition={{ duration: reduce ? 0 : 0.24, ease: [0.16, 1, 0.3, 1] }}
              className={cx(
                'absolute inset-y-0 flex max-w-[92vw] flex-col bg-paper shadow-drawer outline-none',
                side === 'right' ? 'right-0' : 'left-0',
                className,
              )}
              style={{ width }}
            >
              <header className="flex items-start justify-between gap-4 border-b border-ink-900/[0.06] px-5 py-4">
                <div className="min-w-0">
                  {eyebrow && <Eyebrow className="mb-1">{eyebrow}</Eyebrow>}
                  <h2 id={titleId} className="text-[16px] font-semibold leading-tight tracking-tight text-ink-900">
                    {title}
                  </h2>
                  {sub && <p className="mt-1 text-[12.5px] leading-snug text-ink-500">{sub}</p>}
                </div>
                <button
                  type="button"
                  onClick={onClose}
                  aria-label="Close panel"
                  className="-mr-1 -mt-1 shrink-0 rounded-lg p-1.5 text-ink-400 transition-colors duration-150 hover:bg-ink-900/[0.05] hover:text-ink-900"
                >
                  <svg viewBox="0 0 16 16" fill="none" className="h-4 w-4" aria-hidden="true">
                    <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
                  </svg>
                </button>
              </header>

              <div className={cx('min-h-0 flex-1 overflow-y-auto', bodyClass ?? 'px-5 py-4')}>{children}</div>

              {footer && (
                <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-ink-900/[0.06] bg-paper-50 px-5 py-3">
                  {footer}
                </footer>
              )}
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </Portal>
  )
}
