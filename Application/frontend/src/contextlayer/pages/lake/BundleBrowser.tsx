import { useEffect, useMemo, useState } from 'react'
import {
  Boxes,
  Braces,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileCode,
  FileText,
  Folder,
  FolderOpen,
  FolderTree,
  Link2,
  Package,
  ScrollText,
  Sparkles,
} from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { Attribution, Chip, Empty, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import { Markdown } from '../../components/Markdown'
import { Panel } from '../../components/patterns'

/**
 * The bundle, browsable — a repository view over the OKF export.
 *
 * **Why a file browser and not another report.** Everything else on this screen
 * judges the bundle: conformant or not, N broken links, M triples. None of it
 * answers the question a consumer actually asks first, which is "what is in the
 * thing I am about to download?". A steward who cannot see the file layout
 * cannot tell whether the export is the artefact they meant to ship, and they
 * find out after somebody else unzips it.
 *
 * **Assembled client-side, from endpoints that already exist.** There is no
 * `GET /lakes/{id}/bundle` — `exporter.bundle_for_lake` runs server-side inside
 * the health check and its files are never serialised over HTTP. So the tree is
 * reconstructed from the three reads that *do* expose the bundle's shape:
 *
 *   · `okf/health` → `graph` is keyed by every concept file path the bundle
 *     would contain, which is exactly the concepts/ listing.
 *   · `okf/schemas` → the `_schema/` directory, with real file bodies.
 *   · `concepts` → titles, types and descriptions, which is what the index
 *     files are generated from (`writer.generate_indexes`).
 *
 * The alternative was to render nothing until a bundle endpoint exists. A tree
 * derived from the same rows the exporter reads is not a guess — it is the same
 * assembly, done twice — and the two places where we cannot get file *bytes*
 * (index.md, SKILL.md) say so on the file rather than inventing content.
 */

type Kind = 'md' | 'yaml' | 'json'

/** Where the centre pane gets this file's text from. Not a display concern — it
 *  decides which endpoint (if any) can answer, so it is carried on the node. */
type Origin = 'concept' | 'skill' | 'index' | 'schema'

interface BFile {
  /** Bundle-relative, with the synthetic root folder on the front. */
  path: string
  name: string
  kind: Kind
  origin: Origin
  /** The concept path this file serialises — the key `concepts/detail` wants. */
  conceptPath?: string
  /** For an index.md: the bundle directory it indexes ('' is the bundle root). */
  dir?: string
  title?: string
  nodeType?: string
}

interface Dir {
  name: string
  path: string
  dirs: Dir[]
  files: BFile[]
}

interface ConceptRow {
  path: string
  title?: string | null
  description?: string | null
  type?: string | null
}

/* ------------------------------------------------------------------ tree -- */

function newDir(name: string, path: string): Dir {
  return { name, path, dirs: [], files: [] }
}

/** Place a file at its path, creating intermediate folders. The first segment
 *  is the root folder's own name and is already consumed by `root`. */
function insert(root: Dir, file: BFile) {
  const segs = file.path.split('/')
  segs.shift()
  const leaf = segs.pop()
  if (!leaf) return
  let cur = root
  for (const s of segs) {
    let next = cur.dirs.find((d) => d.name === s)
    if (!next) {
      next = newDir(s, `${cur.path}/${s}`)
      cur.dirs.push(next)
    }
    cur = next
  }
  cur.files.push({ ...file, name: leaf })
}

function countFiles(d: Dir): number {
  return d.files.length + d.dirs.reduce((n, x) => n + countFiles(x), 0)
}

function sortDir(d: Dir): Dir {
  d.dirs.sort((a, b) => a.name.localeCompare(b.name)).forEach(sortDir)
  d.files.sort((a, b) => a.name.localeCompare(b.name))
  return d
}

function extOf(name: string): Kind {
  if (name.endsWith('.json')) return 'json'
  if (name.endsWith('.yaml') || name.endsWith('.yml')) return 'yaml'
  return 'md'
}

function FileGlyph({ kind }: { kind: Kind }) {
  // Extension drives the glyph rather than the folder, because a reader
  // scanning the tree is deciding "can I parse this?", not "where does it live".
  if (kind === 'json') return <Braces size={13} className="shrink-0 text-link" />
  if (kind === 'yaml') return <FileCode size={13} className="shrink-0 text-ink-400" />
  return <FileText size={13} className="shrink-0 text-ink-400" />
}

/* --------------------------------------------------------- reconstruction -- */

/**
 * An `index.md`, rebuilt from the same inputs `writer.generate_indexes` uses.
 *
 * Grouped by node type, entries as `* [Title](rel) - description`, then a
 * Subdirectories section. Rebuilt rather than left blank because an index is
 * the one file in an OKF bundle a consumer reads FIRST (§8 progressive
 * disclosure) — showing an empty pane for it would hide the bundle's front door.
 */
function rebuildIndex(dir: string, rows: ConceptRow[], dirs: string[], bundleName: string): string {
  const here = rows.filter((r) => (r.path.includes('/') ? r.path.slice(0, r.path.lastIndexOf('/')) : '') === dir)
  const subs = dirs.filter((d) => d && (d.includes('/') ? d.slice(0, d.lastIndexOf('/')) : '') === dir)

  const lines: string[] = []
  if (dir === '') {
    lines.push('---', 'okf_version: "0.2"', '---', '', `# ${bundleName}`, '')
    lines.push(
      '> Progressive disclosure. Read this first; open only the concepts a task needs.',
      '',
    )
  }

  const groups = new Map<string, ConceptRow[]>()
  for (const r of here) {
    const t = r.type || 'Concept'
    groups.set(t, [...(groups.get(t) ?? []), r])
  }
  for (const t of [...groups.keys()].sort()) {
    lines.push(`# ${t}`)
    for (const r of groups.get(t)!.sort((a, b) => a.path.localeCompare(b.path))) {
      const rel = dir ? r.path.slice(dir.length + 1) : r.path
      const desc = (r.description || '').replace(/\n/g, ' ').trim()
      lines.push(`* [${r.title || rel}](${rel}.md)${desc ? ` - ${desc}` : ''}`)
    }
    lines.push('')
  }

  if (subs.length) {
    lines.push('# Subdirectories')
    for (const sd of subs.sort()) {
      const name = sd.slice(sd.lastIndexOf('/') + 1)
      const n = rows.filter((r) => r.path.startsWith(`${sd}/`)).length
      lines.push(`* [${name}](${name}/index.md) - ${n} concepts`)
    }
    lines.push('')
  }

  return lines.join('\n').trimEnd() + '\n'
}

/**
 * A concept as the `.md` file it exports as — frontmatter, body, relationships.
 *
 * Mirrors `exporter._body`: an empty body falls back to the description under a
 * `# Definition` heading, and outgoing edges become a `# Relationships` list
 * where the edge TYPE is stated in the prose, because OKF §6.1 is explicit that
 * a markdown link carries no type of its own. Incoming edges are excluded — the
 * bundle stores each relationship once, on the side that asserts it.
 */
const OKF_STATUS: Record<string, string> = {
  draft: 'draft',
  active: 'stable',
  retired: 'deprecated',
}

function conceptFile(d: any): string {
  const fm: string[] = ['---']
  if (d.type) fm.push(`type: ${d.type}`)
  if (d.title) fm.push(`title: ${d.title}`)
  if (d.description) fm.push(`description: ${String(d.description).replace(/\n/g, ' ')}`)
  // Mirrors `exporter._okf_status`, which derives §5.4 status from the
  // lifecycle alone: draft → draft, active → stable, retired → deprecated.
  if (d.lifecycle) fm.push(`status: ${OKF_STATUS[d.lifecycle] ?? 'stable'}`)
  if (d.sensitivity) fm.push(`sensitivity: ${d.sensitivity}`)
  if (Array.isArray(d.not) && d.not.length) {
    fm.push('not:')
    for (const n of d.not) fm.push(`  - ${n}`)
  }
  fm.push('---', '')

  const parts: string[] = []
  const body = String(d.body ?? '').trim()
  if (body) parts.push(body)
  else if (d.description) parts.push(`# Definition\n\n${String(d.description).trim()}`)

  const out = (d.edges ?? []).filter((e: any) => e.direction === 'out')
  if (out.length) {
    const lines = ['# Relationships', '']
    for (const e of out) {
      lines.push(`* ${String(e.edge_type).replace(/_/g, ' ')} — [${e.other_title || e.other_path}](/${e.other_path}.md)`)
    }
    parts.push(lines.join('\n'))
  }

  return `${fm.join('\n')}${parts.join('\n\n').trim()}\n`
}

/* ------------------------------------------------------------------ copy -- */

function CopyPath({ value }: { value: string }) {
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      title="Copy path"
      onClick={() => {
        void navigator.clipboard?.writeText(value)
        setDone(true)
        window.setTimeout(() => setDone(false), 1400)
      }}
      className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-ink-400 transition hover:bg-ink-900/[0.05] hover:text-ink-700"
    >
      {done ? <Check size={12} className="text-ok" /> : <Copy size={12} />}
    </button>
  )
}

/* ------------------------------------------------------------------ rows -- */

function FolderRow({
  dir,
  depth,
  open,
  toggle,
  selected,
  onSelect,
}: {
  dir: Dir
  depth: number
  open: Set<string>
  toggle: (p: string) => void
  selected: string | null
  onSelect: (f: BFile) => void
}) {
  const isOpen = open.has(dir.path)
  const n = countFiles(dir)
  return (
    <>
      {/* SPANS, NOT BUTTONS, throughout this tree. A product you do not own
          renders inside a disabled `<fieldset>`, which makes descendant form
          controls inert — correct for Generate, wrong for opening a file. An
          approver who cannot expand `entities/` or read `employee.md` cannot
          see what they are being asked to approve, which is the entire reason
          they were let in. A span is not a form control, so the fieldset does
          not reach it. */}
      <span
        role="treeitem"
        aria-expanded={isOpen}
        tabIndex={0}
        onClick={() => toggle(dir.path)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(dir.path) }
        }}
        className="flex w-full cursor-pointer items-center gap-1.5 rounded-md py-1 pr-2 text-left transition hover:bg-ink-900/[0.035]"
        style={{ paddingLeft: 6 + depth * 12 }}
      >
        {isOpen ? (
          <ChevronDown size={12} className="shrink-0 text-ink-400" />
        ) : (
          <ChevronRight size={12} className="shrink-0 text-ink-400" />
        )}
        {isOpen ? (
          <FolderOpen size={13} className="shrink-0 text-link" />
        ) : (
          <Folder size={13} className="shrink-0 text-link" />
        )}
        <span className="truncate text-[12px] font-medium text-ink-800">{dir.name}</span>
        <span className="figure ml-auto shrink-0 rounded-full bg-ink-900/[0.05] px-1.5 py-px text-[10px] font-semibold text-ink-500">
          {n}
        </span>
      </span>
      {isOpen && (
        <>
          {dir.dirs.map((d) => (
            <FolderRow
              key={d.path}
              dir={d}
              depth={depth + 1}
              open={open}
              toggle={toggle}
              selected={selected}
              onSelect={onSelect}
            />
          ))}
          {dir.files.map((f) => (
            <span
              key={f.path}
              role="treeitem"
              aria-selected={selected === f.path}
              tabIndex={0}
              onClick={() => onSelect(f)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(f) }
              }}
              title={f.title || f.name}
              className={cx(
                'flex w-full cursor-pointer items-center gap-1.5 rounded-md py-1 pr-2 text-left transition',
                selected === f.path
                  ? 'bg-brand-50 text-link'
                  : 'text-ink-600 hover:bg-ink-900/[0.035]',
              )}
              style={{ paddingLeft: 18 + (depth + 1) * 12 }}
            >
              <FileGlyph kind={f.kind} />
              <span className="truncate text-[12px]">{f.name}</span>
            </span>
          ))}
        </>
      )}
    </>
  )
}

/* ----------------------------------------------------------------- panel -- */

export function BundleBrowser({
  lakeId,
  productId,
  fidelity,
  actions,
}: {
  lakeId: string
  productId?: string
  /** Already fetched by the hosting page; passed down rather than re-requested. */
  fidelity?: { triples?: number; concepts?: number; edges?: number } | null
  actions?: React.ReactNode
}) {
  const health = useApi<any>(() => api.okfHealth(lakeId, undefined, productId), [lakeId, productId])
  const schemas = useApi<any>(() => api.okfSchemas(), [])
  // The lake's Atlas is the SHARED layer only — `product_id IS NULL` — while
  // `bundle_for_lake` exports every concept in the lake regardless of layer. On
  // a lake whose meaning is all product-owned the two therefore disagree, and
  // asking the wrong one leaves the tree correct but unlabelled. So the list
  // follows the scope this tab is mounted in.
  const list = useApi<any>(
    () => (productId ? api.productConcepts(productId) : api.concepts(lakeId, { limit: 500 })),
    [lakeId, productId],
  )
  const overview = useApi<any>(() => api.lakeOverview(lakeId), [lakeId])

  const [selected, setSelected] = useState<BFile | null>(null)
  const [view, setView] = useState<'rendered' | 'source'>('rendered')
  const [open, setOpen] = useState<Set<string>>(() => new Set(['concepts']))

  const rows: ConceptRow[] = list.data?.concepts ?? []
  const byPath = useMemo(() => new Map(rows.map((r) => [r.path, r])), [rows])

  const tree = useMemo(() => {
    const graph: Record<string, unknown> = health.data?.graph ?? {}
    // `graph` is keyed by the file path the exporter would write, so it — not
    // the concept list — is the authority on what ships. The concept list only
    // decorates it; a row the exporter skipped must not appear in the tree.
    const files = Object.keys(graph)
    const skillPaths = new Set(
      rows.filter((r) => (r.type || '').toLowerCase() === 'skill').map((r) => r.path),
    )

    const concepts = newDir('concepts', 'concepts')
    const skills = newDir('skills', 'skills')
    const indexes = newDir('indexes', 'indexes')
    const schema = newDir('_schema', '_schema')

    const dirs = new Set<string>([''])
    for (const f of files) {
      const cp = f.replace(/\.md$/, '')
      const meta = byPath.get(cp)
      const d = cp.includes('/') ? cp.slice(0, cp.lastIndexOf('/')) : ''
      let cur = ''
      for (const part of d ? d.split('/') : []) {
        cur = cur ? `${cur}/${part}` : part
        dirs.add(cur)
      }
      insert(concepts, {
        path: `concepts/${f}`,
        name: '',
        kind: 'md',
        origin: 'concept',
        conceptPath: cp,
        title: meta?.title ?? undefined,
        nodeType: meta?.type ?? undefined,
      })
      // A Skill concept ships twice: once at its concept path in the OKF
      // bundle, and once as `skills/<name>/SKILL.md` in the agent bundle
      // (gateway/modes.export_agent_bundle). Listing it in both places is the
      // truth; collapsing it into one would hide from a coding-agent consumer
      // the only path they will ever import.
      if (skillPaths.has(cp)) {
        const name = cp.slice(cp.lastIndexOf('/') + 1)
        insert(skills, {
          path: `skills/${name}/SKILL.md`,
          name: '',
          kind: 'md',
          origin: 'skill',
          conceptPath: cp,
          title: meta?.title ?? undefined,
          nodeType: 'Skill',
        })
      }
    }

    for (const d of dirs) {
      insert(indexes, {
        path: d ? `indexes/${d}/index.md` : 'indexes/index.md',
        name: '',
        kind: 'md',
        origin: 'index',
        dir: d,
      })
    }

    for (const name of Object.keys(schemas.data?.files ?? {})) {
      insert(schema, { path: `_schema/${name}`, name: '', kind: extOf(name), origin: 'schema' })
    }

    return [concepts, skills, indexes, schema].filter((d) => countFiles(d) > 0).map(sortDir)
  }, [health.data, schemas.data, rows, byPath])

  const allDirs = useMemo(() => {
    const out: string[] = []
    for (const f of Object.keys(health.data?.graph ?? {})) {
      const cp = f.replace(/\.md$/, '')
      const d = cp.includes('/') ? cp.slice(0, cp.lastIndexOf('/')) : ''
      let cur = ''
      for (const part of d ? d.split('/') : []) {
        cur = cur ? `${cur}/${part}` : part
        if (!out.includes(cur)) out.push(cur)
      }
    }
    return out
  }, [health.data])

  // First real file, opened for you. An empty centre pane on a browser reads as
  // a failure to load rather than as an invitation to click.
  useEffect(() => {
    if (selected || !tree.length) return
    const first = tree[0]
    const walk = (d: Dir): BFile | null =>
      d.files[0] ?? d.dirs.reduce<BFile | null>((acc, x) => acc ?? walk(x), null)
    const f = walk(first)
    if (f) {
      setSelected(f)
      setOpen((prev) => {
        const next = new Set(prev)
        const segs = f.path.split('/')
        segs.pop()
        let cur = ''
        for (const s of segs) {
          cur = cur ? `${cur}/${s}` : s
          next.add(cur)
        }
        return next
      })
    }
  }, [tree, selected])

  const detail = useApi<any>(
    () => api.conceptDetail(lakeId, selected!.conceptPath!),
    [lakeId, selected?.conceptPath],
    { enabled: Boolean(selected?.conceptPath) },
  )

  // When the Atlas list is empty for this scope the bundle paths are still the
  // truth about what an index would enumerate, so the reconstruction falls back
  // to them rather than rendering an empty document for a bundle that has files.
  const indexRows: ConceptRow[] = useMemo(
    () =>
      rows.length
        ? rows
        : Object.keys(health.data?.graph ?? {}).map((f) => ({ path: f.replace(/\.md$/, '') })),
    [rows, health.data],
  )

  const text = useMemo(() => {
    if (!selected) return ''
    if (selected.origin === 'schema') return String(schemas.data?.files?.[selected.name] ?? '')
    if (selected.origin === 'index')
      return rebuildIndex(
        selected.dir ?? '',
        indexRows,
        allDirs,
        overview.data?.lake?.name ?? 'bundle',
      )
    return detail.data ? conceptFile(detail.data) : ''
  }, [selected, schemas.data, detail.data, indexRows, allDirs, overview.data])

  // JSON has no rendered form. Forcing the toggle rather than offering a dead
  // option keeps the control honest about what it can actually do.
  const canRender = selected?.kind === 'md'
  const effective = canRender ? view : 'source'

  const lake = overview.data?.lake
  const skillCount = rows.filter((r) => (r.type || '').toLowerCase() === 'skill').length
  const described = rows.filter((r) => (r.description || '').trim()).length
  const total = tree.reduce((n, d) => n + countFiles(d), 0)

  const details: Array<{ label: string; value: string; why: string }> = [
    {
      label: 'Linked assets',
      value: String(fidelity?.edges ?? '—'),
      why: 'Accepted relationships. Each exports as a markdown link inside the concept body.',
    },
    {
      // An em dash, not a zero, when the Atlas list came back empty for this
      // scope: "0 definitions" beside a 15-file tree reads as a contradiction,
      // and the honest statement is that this scope cannot answer.
      label: 'Semantic definitions',
      value: rows.length ? String(described) : '—',
      why: 'Concepts carrying a written description. The rest export with a body only.',
    },
    {
      label: 'Skills',
      value: rows.length ? String(skillCount) : '—',
      why: 'Skill concepts, each serialised as a SKILL.md.',
    },
    { label: 'Files', value: String(total), why: 'Everything the tree lists, across all four folders.' },
    {
      label: 'Format',
      value: `OKF v${health.data?.conformance?.checked_version ?? '0.2'}`,
      why: 'The version this bundle is checked against, declared in the root index.',
    },
  ]

  const err = health.error || list.error
  const loading = health.loading || list.loading

  return (
    <Panel
      title="Contents"
      icon={<FolderTree size={16} />}
      sub={lake?.name ? `${lake.name} · ${total} files` : undefined}
      right={actions}
      bodyClass="p-0"
    >
      {err && (
        <div className="p-5">
          <ErrorNote error={err} />
        </div>
      )}
      {loading && !err && (
        <div className="p-5">
          <Loading rows={5} />
        </div>
      )}

      {!loading && !err && (
        <div className="grid lg:grid-cols-[240px_minmax(0,1fr)_260px]">
          {/* ---- left: the tree ---- */}
          <div className="max-h-[620px] overflow-y-auto border-b border-ink-900/[0.06] p-2 lg:border-b-0 lg:border-r">
            {tree.length === 0 ? (
              <Empty icon={<Package size={17} />} title="Nothing to export yet" />
            ) : (
              tree.map((d) => (
                <FolderRow
                  key={d.path}
                  dir={d}
                  depth={0}
                  open={open}
                  toggle={(p) =>
                    setOpen((prev) => {
                      const next = new Set(prev)
                      if (next.has(p)) next.delete(p)
                      else next.add(p)
                      return next
                    })
                  }
                  selected={selected?.path ?? null}
                  onSelect={(f) => setSelected(f)}
                />
              ))
            )}
          </div>

          {/* ---- centre: the file ---- */}
          <div className="min-w-0 border-b border-ink-900/[0.06] lg:border-b-0 lg:border-r">
            <div className="flex items-center gap-2 border-b border-ink-900/[0.06] px-4 py-2.5">
              <FileGlyph kind={selected?.kind ?? 'md'} />
              <code className="truncate font-mono text-[11.5px] text-ink-600">
                {selected?.path ?? '—'}
              </code>
              {selected && <CopyPath value={selected.path} />}
              <div className="ml-auto shrink-0">
                <Segmented
                  size="sm"
                  ariaLabel="File view"
                  value={effective}
                  onChange={setView}
                  options={[
                    { value: 'rendered', label: 'Rendered', disabled: !canRender },
                    { value: 'source', label: 'Source' },
                  ]}
                />
              </div>
            </div>

            <div className="max-h-[560px] overflow-y-auto p-4">
              {detail.loading && selected?.conceptPath ? (
                <Loading rows={4} />
              ) : detail.error && selected?.conceptPath ? (
                <ErrorNote error={detail.error} />
              ) : !selected ? (
                <Empty icon={<FileText size={17} />} title="Pick a file" />
              ) : effective === 'rendered' ? (
                <>
                  {selected.origin !== 'concept' && (
                    <div className="mb-3 flex items-start gap-2 rounded-lg bg-brand-50 px-3 py-2 text-[11.5px] leading-snug text-ink-600">
                      <Sparkles size={12} className="mt-0.5 shrink-0 text-link" />
                      {selected.origin === 'index'
                        ? 'Generated at export from the concepts in this directory.'
                        : 'Version-stamped snapshot of the Skill concept, linked back to it.'}
                    </div>
                  )}
                  <Markdown source={text} showToggle={false} />
                </>
              ) : (
                <pre className="scroll-x rounded-xl border border-ink-900/[0.07] bg-ink-900 p-3 font-mono text-[11.5px] leading-[1.6] text-ink-200">
                  <code>{text || '(no content)'}</code>
                </pre>
              )}
            </div>
          </div>

          {/* ---- right: what this bundle is ---- */}
          <div className="max-h-[620px] overflow-y-auto p-4">
            <div className="flex items-center gap-2">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-brand-50 text-link">
                <Boxes size={16} />
              </span>
              <div className="min-w-0">
                <div className="truncate text-[13px] font-semibold text-ink-900">
                  {lake?.name ?? 'Bundle'}
                </div>
                <div className="text-[11px] text-ink-400">{lake?.key ?? 'okf'}</div>
              </div>
            </div>

            {lake?.description && (
              <p className="mt-3 text-[12px] leading-relaxed text-ink-600">{lake.description}</p>
            )}

            <div className="mt-4 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
              Details
            </div>
            <dl className="mt-2 divide-y divide-ink-900/[0.05]">
              {details.map((d) => (
                <div key={d.label} className="flex items-baseline gap-3 py-1.5" title={d.why}>
                  <dt className="min-w-0 flex-1 truncate text-[12px] text-ink-500">{d.label}</dt>
                  <dd className="figure shrink-0 text-[12.5px] font-semibold text-ink-900">
                    {d.value}
                  </dd>
                </div>
              ))}
            </dl>

            <div className="mt-4 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
              Owners
            </div>
            <div className="mt-2 space-y-1.5">
              <div className="flex items-center gap-2">
                <Chip variant="hollow">owner</Chip>
                <Attribution size="sm" actor={lake?.owner ?? null} />
              </div>
              <div className="flex items-center gap-2">
                <Chip variant="hollow">steward</Chip>
                <Attribution size="sm" actor={lake?.steward ?? null} />
              </div>
            </div>

            {selected?.nodeType && (
              <>
                <div className="mt-4 text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">
                  Selected
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <Chip variant="brand">{selected.nodeType}</Chip>
                  {selected.conceptPath && (
                    <span className="inline-flex items-center gap-1 text-[11px] text-ink-500">
                      <Link2 size={11} className="text-ink-300" />
                      {(detail.data?.edges ?? []).length} edges
                    </span>
                  )}
                </div>
              </>
            )}

            <div className="mt-4 flex items-center gap-1.5 border-t border-ink-900/[0.05] pt-3 text-[11px] text-ink-400">
              <ScrollText size={12} />
              {fidelity?.triples ? `${fidelity.triples.toLocaleString()} triples` : 'RDF projection'}
            </div>
          </div>
        </div>
      )}
    </Panel>
  )
}
