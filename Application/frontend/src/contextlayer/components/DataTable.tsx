import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react'
import { cx, Skeleton } from './ui'

/**
 * DataTable — windowed, keyset-paginated, keyboard-operable.
 *
 * The requirement is that it survives 50,000 rows, and that requirement is what
 * dictates every structural decision here:
 *
 * · **It is a grid, not a `<table>`.** Only the rows inside the viewport plus a
 *   small overscan are mounted; a row therefore has to be absolutely
 *   positionable, which `<tbody>` will not do. ARIA grid roles carry the
 *   semantics the element no longer does.
 * · **Pagination is keyset, never offset.** `onLoadMore` is handed the last row
 *   you already have. Offset pagination over a table somebody else is writing
 *   to skips and duplicates rows, which on an audit surface is a defect that
 *   looks exactly like data.
 * · **Selection is honest.** The header checkbox selects the rows that have
 *   actually been loaded and says so. A control claiming to have selected
 *   50,000 rows it has never seen is claiming something untrue.
 * · **The identity column is pinned.** Scrolling sideways through forty columns
 *   and losing which object you are on is how the wrong thing gets approved.
 * · **It scrolls inside its own box.** The page body never scrolls sideways.
 */

export interface Column<T> {
  key: string
  header: ReactNode
  /** px. Columns are fixed-width because a windowed row cannot measure itself. */
  width?: number
  align?: 'left' | 'right' | 'center'
  /** Pin to the left edge. Mark exactly one column — the object's identity. */
  sticky?: boolean
  sortable?: boolean
  cell: (row: T, index: number) => ReactNode
  /** Plain text, for the row's accessible name and the cell's title. */
  text?: (row: T) => string
}

export interface DataTableProps<T> {
  rows: T[]
  columns: Column<T>[]
  rowKey: (row: T) => string
  /** Viewport height in px. The table scrolls inside it; the page does not. */
  height?: number
  rowHeight?: number
  loading?: boolean
  /** Rendered in place of the body when there are no rows and none are loading. */
  empty?: ReactNode
  caption?: string

  // ---- keyset pagination -------------------------------------------------
  hasMore?: boolean
  loadingMore?: boolean
  /** Handed the last loaded row, which is the keyset cursor. */
  onLoadMore?: (after: T | undefined) => void

  // ---- selection ---------------------------------------------------------
  selectable?: boolean
  selected?: string[] | Set<string>
  onSelectedChange?: (next: string[]) => void

  // ---- interaction -------------------------------------------------------
  /** Enter or double-click. Detail views are routes, so this navigates. */
  onRowActivate?: (row: T) => void
  sort?: { key: string; dir: 'asc' | 'desc' }
  onSortChange?: (next: { key: string; dir: 'asc' | 'desc' }) => void
  className?: string
}

const SELECT_W = 40
const DEFAULT_W = 168

export function DataTable<T>({
  rows,
  columns,
  rowKey,
  height = 420,
  rowHeight = 40,
  loading,
  empty,
  caption,
  hasMore,
  loadingMore,
  onLoadMore,
  selectable,
  selected,
  onSelectedChange,
  onRowActivate,
  sort,
  onSortChange,
  className,
}: DataTableProps<T>) {
  const scroller = useRef<HTMLDivElement>(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [focusRow, setFocusRow] = useState(-1)
  const frame = useRef(0)
  const gridId = useId()

  const selectedSet = useMemo(
    () => (selected instanceof Set ? selected : new Set(selected ?? [])),
    [selected],
  )

  const widths = useMemo(() => columns.map((c) => c.width ?? DEFAULT_W), [columns])
  const totalWidth = useMemo(
    () => widths.reduce((a, b) => a + b, 0) + (selectable ? SELECT_W : 0),
    [widths, selectable],
  )
  const stickyOffset = useMemo(() => {
    // Left offset of each column once the checkbox gutter is accounted for.
    const out: number[] = []
    let x = selectable ? SELECT_W : 0
    for (const w of widths) {
      out.push(x)
      x += w
    }
    return out
  }, [widths, selectable])

  // ---- the window --------------------------------------------------------
  const overscan = 8
  const visibleCount = Math.ceil(height / rowHeight)
  const start = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan)
  const end = Math.min(rows.length, start + visibleCount + overscan * 2)
  const slice = rows.slice(start, end)

  const onScroll = useCallback(() => {
    // rAF-coalesced: a 50k-row scroll fires far more scroll events than React
    // has any business re-rendering for.
    if (frame.current) return
    frame.current = window.requestAnimationFrame(() => {
      frame.current = 0
      const node = scroller.current
      if (!node) return
      setScrollTop(node.scrollTop)
      const remaining = node.scrollHeight - node.scrollTop - node.clientHeight
      if (hasMore && !loadingMore && onLoadMore && remaining < height * 1.5) {
        onLoadMore(rows[rows.length - 1])
      }
    })
  }, [hasMore, height, loadingMore, onLoadMore, rows])

  useEffect(
    () => () => {
      if (frame.current) window.cancelAnimationFrame(frame.current)
    },
    [],
  )

  // ---- selection ---------------------------------------------------------
  const toggle = (key: string) => {
    if (!onSelectedChange) return
    const next = new Set(selectedSet)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    onSelectedChange(Array.from(next))
  }

  const loadedKeys = useMemo(() => rows.map(rowKey), [rows, rowKey])
  const allLoadedSelected = loadedKeys.length > 0 && loadedKeys.every((k) => selectedSet.has(k))
  const someSelected = loadedKeys.some((k) => selectedSet.has(k))

  const toggleAll = () => {
    if (!onSelectedChange) return
    onSelectedChange(allLoadedSelected ? [] : loadedKeys)
  }

  // ---- keyboard ----------------------------------------------------------
  const scrollRowIntoView = (i: number) => {
    const el = scroller.current
    if (!el) return
    const top = i * rowHeight
    if (top < el.scrollTop) el.scrollTop = top
    else if (top + rowHeight > el.scrollTop + el.clientHeight) el.scrollTop = top + rowHeight - el.clientHeight
  }

  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (!rows.length) return
    const move = (to: number) => {
      const clamped = Math.max(0, Math.min(rows.length - 1, to))
      setFocusRow(clamped)
      scrollRowIntoView(clamped)
      e.preventDefault()
    }
    switch (e.key) {
      case 'ArrowDown':
        return move(focusRow < 0 ? 0 : focusRow + 1)
      case 'ArrowUp':
        return move(focusRow < 0 ? 0 : focusRow - 1)
      case 'PageDown':
        return move((focusRow < 0 ? 0 : focusRow) + visibleCount)
      case 'PageUp':
        return move((focusRow < 0 ? 0 : focusRow) - visibleCount)
      case 'Home':
        return move(0)
      case 'End':
        return move(rows.length - 1)
      case ' ':
        if (selectable && focusRow >= 0) {
          e.preventDefault()
          toggle(rowKey(rows[focusRow]))
        }
        return
      case 'Enter':
        if (focusRow >= 0 && onRowActivate) {
          e.preventDefault()
          onRowActivate(rows[focusRow])
        }
        return
      default:
        return
    }
  }

  const headerCell = (c: Column<T>, i: number) => {
    const sorted = sort?.key === c.key
    const inner = (
      <>
        <span className="truncate">{c.header}</span>
        {c.sortable && (
          <span className={cx('shrink-0 text-[9px]', sorted ? 'text-brand-600' : 'text-ink-300')} aria-hidden="true">
            {sorted ? (sort?.dir === 'asc' ? '▲' : '▼') : '↕'}
          </span>
        )}
      </>
    )
    return (
      <div
        key={c.key}
        role="columnheader"
        aria-sort={sorted ? (sort?.dir === 'asc' ? 'ascending' : 'descending') : c.sortable ? 'none' : undefined}
        className={cx('dt-cell h-9 shrink-0', c.sticky && 'dt-sticky bg-paper-50')}
        style={{ width: widths[i], left: c.sticky ? stickyOffset[i] : undefined }}
      >
        {c.sortable && onSortChange ? (
          <button
            type="button"
            onClick={() =>
              onSortChange({ key: c.key, dir: sorted && sort?.dir === 'asc' ? 'desc' : 'asc' })
            }
            className="flex min-w-0 items-center gap-1 uppercase tracking-[0.08em] hover:text-ink-700"
          >
            {inner}
          </button>
        ) : (
          <span className="flex min-w-0 items-center gap-1 uppercase tracking-[0.08em]">{inner}</span>
        )}
      </div>
    )
  }

  const showEmpty = !loading && rows.length === 0

  return (
    <div className={cx('min-w-0 overflow-hidden rounded-xl border border-ink-900/[0.07] bg-paper', className)}>
      {selectable && selectedSet.size > 0 && (
        <div className="flex items-center justify-between gap-3 border-b border-ink-900/[0.06] bg-brand-50 px-3 py-2 text-[12px]">
          <span className="font-medium text-ink-800 tabular">
            {selectedSet.size.toLocaleString()} selected
            {hasMore && <span className="ml-1.5 font-normal text-ink-500">of the rows loaded so far</span>}
          </span>
          <button
            type="button"
            onClick={() => onSelectedChange?.([])}
            className="font-semibold text-brand-600 hover:underline"
          >
            Clear
          </button>
        </div>
      )}

      <div
        ref={scroller}
        onScroll={onScroll}
        onKeyDown={onKeyDown}
        role="grid"
        aria-label={caption}
        aria-rowcount={hasMore ? -1 : rows.length}
        aria-colcount={columns.length}
        aria-busy={loading || undefined}
        tabIndex={0}
        id={`dt${gridId}`}
        className="scroll-x relative overflow-y-auto outline-none"
        style={{ height }}
      >
        <div style={{ width: totalWidth, minWidth: '100%' }}>
          {/* ---- header ---- */}
          <div role="row" className="dt-head flex" style={{ width: totalWidth }}>
            {selectable && (
              <div
                role="columnheader"
                className="dt-sticky flex h-9 shrink-0 items-center justify-center bg-paper-50"
                style={{ width: SELECT_W, left: 0 }}
              >
                <input
                  type="checkbox"
                  checked={allLoadedSelected}
                  ref={(el) => {
                    if (el) el.indeterminate = someSelected && !allLoadedSelected
                  }}
                  onChange={toggleAll}
                  aria-label={`Select the ${loadedKeys.length} rows loaded`}
                  title={`Select the ${loadedKeys.length} rows loaded so far`}
                  className="h-[14px] w-[14px] rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
                />
              </div>
            )}
            {columns.map(headerCell)}
          </div>

          {/* ---- body ---- */}
          {loading ? (
            <div className="space-y-px p-3">
              {Array.from({ length: Math.min(8, Math.ceil(height / rowHeight)) }).map((_, i) => (
                <div key={i} className="flex items-center gap-3 py-1.5">
                  <Skeleton w={140} h={11} />
                  <Skeleton w={92} h={11} />
                  <Skeleton w={64} h={11} />
                </div>
              ))}
            </div>
          ) : showEmpty ? (
            <div className="sticky left-0" style={{ width: '100%' }}>
              {empty ?? (
                <p className="px-4 py-10 text-center text-[12.5px] text-ink-400">
                  Nothing here yet. This is an empty collection, not a failed query.
                </p>
              )}
            </div>
          ) : (
            <div style={{ height: rows.length * rowHeight, position: 'relative' }}>
              {slice.map((row, i) => {
                const index = start + i
                const key = rowKey(row)
                const isSelected = selectedSet.has(key)
                return (
                  <div
                    key={key}
                    role="row"
                    aria-rowindex={index + 1}
                    aria-selected={selectable ? isSelected : undefined}
                    onClick={() => setFocusRow(index)}
                    onDoubleClick={() => onRowActivate?.(row)}
                    className={cx(
                      'dt-row absolute left-0 flex items-stretch',
                      isSelected && 'dt-row-selected',
                      focusRow === index && 'dt-row-focus',
                      onRowActivate && 'cursor-pointer',
                    )}
                    style={{ top: index * rowHeight, height: rowHeight, width: totalWidth }}
                  >
                    {selectable && (
                      <div
                        className="dt-sticky flex shrink-0 items-center justify-center"
                        style={{ width: SELECT_W, left: 0 }}
                      >
                        <input
                          type="checkbox"
                          checked={isSelected}
                          onChange={() => toggle(key)}
                          onClick={(e) => e.stopPropagation()}
                          aria-label={`Select row ${index + 1}`}
                          className="h-[14px] w-[14px] rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
                        />
                      </div>
                    )}
                    {columns.map((c, ci) => (
                      <div
                        key={c.key}
                        role="gridcell"
                        title={c.text?.(row)}
                        className={cx(
                          'dt-cell shrink-0',
                          c.sticky && 'dt-sticky',
                          c.align === 'right' && 'justify-end text-right tabular',
                          c.align === 'center' && 'justify-center',
                        )}
                        style={{ width: widths[ci], left: c.sticky ? stickyOffset[ci] : undefined }}
                      >
                        <span className="min-w-0 truncate">{c.cell(row, index)}</span>
                      </div>
                    ))}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>

      {/* Infinite scroll alone strands anyone not using a mouse wheel, so the
          cursor advance is also an ordinary, focusable button. */}
      {(hasMore || loadingMore) && (
        <div className="flex items-center justify-center gap-3 border-t border-ink-900/[0.06] bg-paper-50 px-3 py-2">
          <button
            type="button"
            disabled={loadingMore}
            onClick={() => onLoadMore?.(rows[rows.length - 1])}
            className="btn btn-light btn-sm"
          >
            {loadingMore ? 'Loading…' : 'Load more'}
          </button>
          <span className="font-mono text-[11px] text-ink-400 tabular">{rows.length.toLocaleString()} loaded</span>
        </div>
      )}
    </div>
  )
}
