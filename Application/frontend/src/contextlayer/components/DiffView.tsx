import { useMemo, useState, type ReactNode } from 'react'
import { cx, Eyebrow, TONE } from './ui'
import { splitFrontmatter } from './Markdown'

/**
 * DiffView — a semantic diff, deliberately not a text diff.
 *
 * A character-level diff of a context document answers the wrong question. A
 * reviewer approving a change is not asking *which bytes moved*; they are
 * asking three things, and this component answers exactly those three:
 *
 * · **Attributes** — which typed fields changed, and from what to what. A
 *   certification going from advisory to gold is a governance event; a red/green
 *   line-diff renders it as one deleted line and one added line, and the
 *   reviewer has to reconstruct the meaning themselves.
 * · **Body** — which *sections* were added, removed or rewritten, keyed by
 *   heading. Reflowing a paragraph rewrites every line of a text diff and
 *   changes nothing anybody cares about.
 * · **Links** — which references were added or dropped. Losing a link is how a
 *   document quietly stops being traceable, and it is the change most likely to
 *   be scrolled past in a wall of red and green.
 *
 * Comparison is by exact structural match — heading for heading, block for
 * block. Where nothing matches, the section reads as rewritten, which is the
 * honest answer.
 */

export interface DocLink {
  id: string
  label: string
  href?: string
  kind?: string
}

export interface SemanticDoc {
  frontmatter?: Record<string, unknown>
  body?: string
  links?: DocLink[]
}

/** Builds a comparable document from raw markdown. YAML in, structure out. */
export function docFromMarkdown(src: string): SemanticDoc {
  const parsed = splitFrontmatter(src ?? '')
  const links: DocLink[] = []
  const re = /\[([^\]]+)\]\(([^)\s]+)\)/g
  let m: RegExpExecArray | null
  while ((m = re.exec(parsed.body))) {
    links.push({ id: `${m[1]}→${m[2]}`, label: m[1], href: m[2] })
  }
  return { frontmatter: parsed.frontmatter, body: parsed.body, links }
}

type Change = 'added' | 'removed' | 'changed' | 'unchanged'

/**
 * Resolved at call time. `ui.tsx` re-exports this module, so reading `TONE`
 * into a module-scope const would run while `ui` is still evaluating.
 */
function changeColor(change: Change): string {
  return change === 'added' ? TONE.ok : change === 'removed' ? TONE.danger : change === 'changed' ? TONE.warn : TONE.muted
}

const CHANGE_MARK: Record<Change, string> = {
  added: '+',
  removed: '−',
  changed: '~',
  unchanged: '·',
}

function fmt(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (Array.isArray(v)) return v.length ? v.join(', ') : '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

// ---------------------------------------------------------------------------
//  Body sectioning
// ---------------------------------------------------------------------------
interface Section {
  heading: string
  blocks: string[]
}

function sectionsOf(body: string): Section[] {
  const lines = (body ?? '').replace(/\r\n/g, '\n').split('\n')
  const out: Section[] = []
  let current: Section = { heading: '', blocks: [] }
  let buf: string[] = []

  const flush = () => {
    const text = buf.join('\n').trim()
    if (text) current.blocks.push(text)
    buf = []
  }

  for (const line of lines) {
    const h = /^(#{1,4})\s+(.*)$/.exec(line)
    if (h) {
      flush()
      if (current.heading || current.blocks.length) out.push(current)
      current = { heading: h[2].trim(), blocks: [] }
      continue
    }
    if (!line.trim()) flush()
    else buf.push(line)
  }
  flush()
  if (current.heading || current.blocks.length) out.push(current)
  return out
}

// ---------------------------------------------------------------------------
//  Rows
// ---------------------------------------------------------------------------
function Row({
  change,
  title,
  before,
  after,
  children,
}: {
  change: Change
  title: ReactNode
  before?: ReactNode
  after?: ReactNode
  children?: ReactNode
}) {
  const color = changeColor(change)
  return (
    <div
      className="flex gap-3 border-b border-ink-900/[0.05] px-3 py-2.5 last:border-0"
      style={{ background: change === 'unchanged' ? undefined : `${color}0a` }}
    >
      <span
        className="mt-[1px] w-3 shrink-0 text-center font-mono text-[13px] font-bold leading-5"
        style={{ color }}
        aria-hidden="true"
      >
        {CHANGE_MARK[change]}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="text-[12.5px] font-semibold text-ink-800">{title}</span>
          <span className="text-[10.5px] font-semibold uppercase tracking-[0.1em]" style={{ color }}>
            {change}
          </span>
        </div>
        {(before !== undefined || after !== undefined) && (
          <div className="mt-1 grid gap-1 text-[12px] sm:grid-cols-2">
            <div className="min-w-0">
              <span className="mr-1.5 text-[10.5px] uppercase tracking-[0.1em] text-ink-400">was</span>
              <span className="break-words font-mono text-ink-500 line-through decoration-danger/40">{before}</span>
            </div>
            <div className="min-w-0">
              <span className="mr-1.5 text-[10.5px] uppercase tracking-[0.1em] text-ink-400">now</span>
              <span className="break-words font-mono text-ink-900">{after}</span>
            </div>
          </div>
        )}
        {children}
      </div>
    </div>
  )
}

function Pane({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-xl border border-ink-900/[0.07] bg-paper">
      <header className="flex items-center justify-between gap-3 border-b border-ink-900/[0.06] bg-paper-50 px-3 py-2">
        <h3 className="text-[12px] font-semibold uppercase tracking-[0.1em] text-ink-500">{title}</h3>
        <span className="font-mono text-[11px] text-ink-400 tabular">
          {count === 0 ? 'no changes' : `${count} change${count === 1 ? '' : 's'}`}
        </span>
      </header>
      {children}
    </section>
  )
}

// ---------------------------------------------------------------------------
//  DiffView
// ---------------------------------------------------------------------------
export function DiffView({
  before,
  after,
  className,
  showUnchanged: showUnchangedInitial = false,
}: {
  before: SemanticDoc
  after: SemanticDoc
  className?: string
  showUnchanged?: boolean
}) {
  const [showUnchanged, setShowUnchanged] = useState(showUnchangedInitial)

  // ---- attributes ----
  const attrRows = useMemo(() => {
    const a = before.frontmatter ?? {}
    const b = after.frontmatter ?? {}
    const keys = Array.from(new Set([...Object.keys(a), ...Object.keys(b)])).sort()
    return keys.map((k) => {
      const inA = k in a
      const inB = k in b
      const change: Change = !inA ? 'added' : !inB ? 'removed' : fmt(a[k]) === fmt(b[k]) ? 'unchanged' : 'changed'
      return { key: k, change, before: fmt(a[k]), after: fmt(b[k]) }
    })
  }, [before.frontmatter, after.frontmatter])

  // ---- body ----
  const bodyRows = useMemo(() => {
    const a = sectionsOf(before.body ?? '')
    const b = sectionsOf(after.body ?? '')
    const aByHeading = new Map(a.map((s) => [s.heading, s]))
    const bByHeading = new Map(b.map((s) => [s.heading, s]))
    const order = [...b.map((s) => s.heading), ...a.map((s) => s.heading).filter((h) => !bByHeading.has(h))]
    const seen = new Set<string>()

    return order
      .filter((h) => (seen.has(h) ? false : (seen.add(h), true)))
      .map((heading) => {
        const sa = aByHeading.get(heading)
        const sb = bByHeading.get(heading)
        if (!sa) return { heading, change: 'added' as Change, added: sb?.blocks ?? [], removed: [] }
        if (!sb) return { heading, change: 'removed' as Change, added: [], removed: sa.blocks }
        const beforeSet = new Set(sa.blocks)
        const afterSet = new Set(sb.blocks)
        const added = sb.blocks.filter((x) => !beforeSet.has(x))
        const removed = sa.blocks.filter((x) => !afterSet.has(x))
        return {
          heading,
          change: (added.length || removed.length ? 'changed' : 'unchanged') as Change,
          added,
          removed,
        }
      })
  }, [before.body, after.body])

  // ---- links ----
  const linkRows = useMemo(() => {
    const a = before.links ?? []
    const b = after.links ?? []
    const aIds = new Set(a.map((l) => l.id))
    const bIds = new Set(b.map((l) => l.id))
    const rows: { link: DocLink; change: Change }[] = []
    for (const l of b) rows.push({ link: l, change: aIds.has(l.id) ? 'unchanged' : 'added' })
    for (const l of a) if (!bIds.has(l.id)) rows.push({ link: l, change: 'removed' })
    return rows
  }, [before.links, after.links])

  const attrChanges = attrRows.filter((r) => r.change !== 'unchanged')
  const bodyChanges = bodyRows.filter((r) => r.change !== 'unchanged')
  const linkChanges = linkRows.filter((r) => r.change !== 'unchanged')
  const total = attrChanges.length + bodyChanges.length + linkChanges.length

  const visibleAttrs = showUnchanged ? attrRows : attrChanges
  const visibleBody = showUnchanged ? bodyRows : bodyChanges
  const visibleLinks = showUnchanged ? linkRows : linkChanges

  return (
    <div className={cx('min-w-0 space-y-3', className)}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Eyebrow>Semantic diff</Eyebrow>
          <p className="mt-1 text-[12.5px] text-ink-500">
            {total === 0
              ? 'Nothing changed between these two versions.'
              : `${total} change${total === 1 ? '' : 's'} across attributes, body and links.`}
          </p>
        </div>
        <label className="flex cursor-pointer items-center gap-2 text-[12px] text-ink-500">
          <input
            type="checkbox"
            checked={showUnchanged}
            onChange={(e) => setShowUnchanged(e.target.checked)}
            className="h-[14px] w-[14px] rounded border-ink-900/25 text-brand-500 focus:ring-brand-500/40"
          />
          Show unchanged
        </label>
      </div>

      <Pane title="Attributes" count={attrChanges.length}>
        {visibleAttrs.length === 0 ? (
          <p className="px-3 py-4 text-[12px] text-ink-400">No attribute changes.</p>
        ) : (
          visibleAttrs.map((r) => (
            <Row
              key={r.key}
              change={r.change}
              title={<span className="font-mono">{r.key}</span>}
              before={r.change === 'added' ? '—' : r.before}
              after={r.change === 'removed' ? '—' : r.after}
            />
          ))
        )}
      </Pane>

      <Pane title="Body" count={bodyChanges.length}>
        {visibleBody.length === 0 ? (
          <p className="px-3 py-4 text-[12px] text-ink-400">No section changes.</p>
        ) : (
          visibleBody.map((r) => (
            <Row key={r.heading || '(intro)'} change={r.change} title={r.heading || 'Opening section'}>
              {(r.added.length > 0 || r.removed.length > 0) && (
                <div className="mt-1.5 space-y-1">
                  {r.removed.map((blk, i) => (
                    <p
                      key={`r${i}`}
                      className="rounded-md border-l-2 px-2 py-1 text-[12px] leading-snug text-ink-500"
                      style={{ borderColor: TONE.danger, background: `${TONE.danger}0a` }}
                    >
                      {blk}
                    </p>
                  ))}
                  {r.added.map((blk, i) => (
                    <p
                      key={`a${i}`}
                      className="rounded-md border-l-2 px-2 py-1 text-[12px] leading-snug text-ink-800"
                      style={{ borderColor: TONE.ok, background: `${TONE.ok}0a` }}
                    >
                      {blk}
                    </p>
                  ))}
                </div>
              )}
            </Row>
          ))
        )}
      </Pane>

      <Pane title="Links" count={linkChanges.length}>
        {visibleLinks.length === 0 ? (
          <p className="px-3 py-4 text-[12px] text-ink-400">No link changes.</p>
        ) : (
          visibleLinks.map((r) => (
            <Row
              key={`${r.change}-${r.link.id}`}
              change={r.change}
              title={
                <span>
                  {r.link.label}
                  {r.link.kind && <span className="ml-1.5 font-normal text-ink-400">{r.link.kind}</span>}
                </span>
              }
            >
              {r.link.href && <div className="mt-0.5 break-all font-mono text-[11.5px] text-ink-500">{r.link.href}</div>}
            </Row>
          ))
        )}
      </Pane>
    </div>
  )
}
