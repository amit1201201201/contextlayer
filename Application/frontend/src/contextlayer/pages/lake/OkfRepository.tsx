import { useCallback, useEffect, useMemo, useState } from 'react'
import CodeMirror from '@uiw/react-codemirror'
import { markdown } from '@codemirror/lang-markdown'
import {
  BadgeCheck,
  Binary,
  BookOpen,
  Boxes,
  Check,
  ChevronRight,
  Cpu,
  FileCode2,
  FileText,
  Folder,
  FolderOpen,
  Gavel,
  Link2,
  Loader2,
  Maximize2,
  Minimize2,
  Pencil,
  RotateCcw,
  Ruler,
  ScrollText,
  Search,
  Shapes,
  ShieldAlert,
  Sparkles,
  Table2,
  Users,
  X,
} from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, Segmented, cx } from '../../components/ui'
import { Markdown } from '../../components/Markdown'
import { InsightNote, Meter, Panel } from '../../components/patterns'

/**
 * The Context Repository — the OKF bundle as a repository, not as cards.
 *
 * ── What was wrong with the card view ─────────────────────────────────────
 * A compile turns a lake's sources into an OKF v0.2 bundle: a hierarchical
 * directory of Markdown concept files with YAML frontmatter, where the file
 * path IS the concept id. The Atlas rendered that as a flat list of cards, one
 * per concept, with a drawer per card. So a reviewer with 122 concepts to check
 * opened 122 drawers, never saw the shape of the thing they were approving, and
 * had no way to read a concept in the format it actually ships in.
 *
 * A bundle is a repository. It should be read like one.
 *
 * ── The three panes ───────────────────────────────────────────────────────
 *   left    the tree, exactly as the bundle is laid out on disk
 *   centre  the file — rendered, edited, or as raw bytes
 *   right   what the frontmatter says about it, as fields rather than YAML
 *
 * ── Why the files are real ────────────────────────────────────────────────
 * Every byte here comes from `GET /lakes/{id}/bundle`, which serialises the
 * same objects `write_bundle` puts on disk. The previous browser on this data
 * RECONSTRUCTED a plausible tree from the health check's link graph — a second
 * implementation of the exporter, written in TypeScript, guaranteed to drift.
 * The two files it could not reconstruct at all were drawn as placeholders.
 * Nothing here is inferred: if a file is in this tree, it is in the export.
 *
 * ── Editing ───────────────────────────────────────────────────────────────
 * A concept file is editable and saves back to the concept it came from — the
 * file is the interface, the graph is the store. `index.md` and `log.md` are
 * generated from their neighbours and are read-only, which the UI says on the
 * file rather than discovering by discarding somebody's afternoon.
 */

/* ------------------------------------------------------------------ types -- */

interface BundleFile {
  path: string
  kind: 'concept' | 'index' | 'log'
  type?: string | null
  title?: string
  text?: string
  body?: string
  frontmatter?: Record<string, any>
  editable?: boolean
  generated_from?: string
  warnings?: string[]
  concept_id?: string
}

interface TreeNode {
  name: string
  path: string
  file?: BundleFile
  children: TreeNode[]
}

/* ------------------------------------------------------- the type grammar -- */

/**
 * How each OKF type presents itself.
 *
 * The spec makes `type` the only required frontmatter field and deliberately
 * declines to fix a taxonomy — producers choose descriptive values, consumers
 * route on them and **must tolerate unknown ones**. So this is a lookup with a
 * fallback that renders unknown types as first-class rather than as an error:
 * a bundle from somebody else's toolchain is supposed to open here.
 *
 * `fields` are the frontmatter keys worth promoting into the header for that
 * type. A key that is absent is simply not drawn — no empty rows, no "—".
 */
const TYPE_GRAMMAR: Record<
  string,
  { icon: typeof FileText; tint: string; label: string; fields: string[] }
> = {
  Entity: {
    icon: Boxes,
    tint: '#D04A02',
    label: 'Entity',
    fields: ['aliases', 'grounded_in', 'attributes', 'relationships', 'source'],
  },
  Metric: {
    icon: Ruler,
    tint: '#B26A00',
    label: 'Metric',
    fields: ['formula', 'recipe', 'unit', 'grain', 'dimensions', 'grounded_in'],
  },
  'Business Rule': {
    icon: Gavel,
    tint: '#C42618',
    label: 'Business Rule',
    fields: ['condition', 'severity', 'applies_to', 'evidence', 'enforcement'],
  },
  BusinessRule: {
    icon: Gavel,
    tint: '#C42618',
    label: 'Business Rule',
    fields: ['condition', 'severity', 'applies_to', 'evidence', 'enforcement'],
  },
  Policy: {
    icon: ScrollText,
    tint: '#5B6472',
    label: 'Policy',
    fields: ['effective_from', 'owner', 'clauses', 'rules'],
  },
  'Glossary Term': {
    icon: BookOpen,
    tint: '#1F7A6C',
    label: 'Glossary Term',
    fields: ['aliases', 'not', 'owner', 'grounded_in'],
  },
  GlossaryTerm: {
    icon: BookOpen,
    tint: '#1F7A6C',
    label: 'Glossary Term',
    fields: ['aliases', 'not', 'owner', 'grounded_in'],
  },
  OntologyClass: {
    icon: Shapes,
    tint: '#7D7D7D',
    label: 'Ontology Class',
    fields: ['parent', 'properties', 'relationships', 'constraints'],
  },
  'Source Table': {
    icon: Table2,
    tint: '#697079',
    label: 'Source Table',
    fields: ['columns', 'connection', 'schema', 'grounded_in'],
  },
  Document: {
    icon: FileText,
    tint: '#697079',
    label: 'Document',
    fields: ['source', 'pages', 'extracted_chars'],
  },
  Skill: {
    icon: Sparkles,
    tint: '#D04A02',
    label: 'Skill',
    fields: ['inputs', 'outputs', 'model'],
  },
  Index: { icon: Folder, tint: '#969ca5', label: 'Index', fields: [] },
  Log: { icon: ScrollText, tint: '#969ca5', label: 'Log', fields: [] },
}

function grammarFor(type?: string | null) {
  return (
    (type && TYPE_GRAMMAR[type]) || {
      icon: FileCode2,
      tint: '#697079',
      // An unknown type is shown as itself. The spec requires consumers to
      // tolerate types they do not know, and rendering one as "Unknown" is a
      // refusal dressed up as a label.
      label: type || 'Concept',
      fields: [],
    }
  )
}

/* ------------------------------------------------------------------- tree -- */

function buildTree(files: BundleFile[]): TreeNode {
  const root: TreeNode = { name: '', path: '', children: [] }
  for (const f of files) {
    const parts = f.path.split('/')
    let node = root
    for (let i = 0; i < parts.length - 1; i++) {
      const dir = parts.slice(0, i + 1).join('/')
      let next = node.children.find((c) => c.path === dir && !c.file)
      if (!next) {
        next = { name: parts[i], path: dir, children: [] }
        node.children.push(next)
      }
      node = next
    }
    node.children.push({ name: parts[parts.length - 1], path: f.path, file: f, children: [] })
  }
  const sort = (n: TreeNode) => {
    n.children.sort((a, b) => {
      // Directories first, then index.md ahead of its siblings — the order the
      // bundle is meant to be read in.
      const ad = a.file ? 1 : 0
      const bd = b.file ? 1 : 0
      if (ad !== bd) return ad - bd
      if (a.name === 'index.md') return -1
      if (b.name === 'index.md') return 1
      return a.name.localeCompare(b.name)
    })
    n.children.forEach(sort)
  }
  sort(root)
  return root
}

/* ------------------------------------------------------------------- page -- */

export function OkfRepository({
  lakeId,
  productId,
  embedded = true,
  canEdit = true,
}: {
  lakeId: string
  productId?: string
  /** Embedded in a tab, or already the whole page. */
  embedded?: boolean
  /**
   * MAY THIS PERSON EDIT AT ALL, which `editable` does not answer.
   *
   * Read-only is enforced by a `<fieldset disabled>` around the whole product,
   * and `Segmented` deliberately renders spans so a disabled fieldset cannot
   * reach a VIEW switcher — walking a product you do not own has to keep
   * working, which is the point of the read-only review.
   *
   * Read / Edit / Source is not purely a view switcher. `Edit` opens a writable
   * editor, so it escaped the fieldset along with the harmless switchers and a
   * reviewer opening somebody else's product could click into it. The per-file
   * `editable` flag did not catch it: that says the FILE can be edited, never
   * that the reader may.
   */
  canEdit?: boolean
}) {
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<HelixError | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [mode, setMode] = useState<'read' | 'edit' | 'source'>('read')
  const [q, setQ] = useState('')
  const [full, setFull] = useState(false)
  const [draft, setDraft] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState<string | null>(null)
  const [open, setOpen] = useState<Set<string>>(new Set())

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const d: any = await api.okfBundle(lakeId, productId)
      setData(d)
      setError(null)
      // Top level only. Fully collapsed makes the reader click before the tree
      // has told them anything; fully expanded on a 135-file bundle is a wall
      // of filenames with the shape lost inside it. The first level names the
      // domains, which is the thing a newcomer is actually looking for.
      const dirs = new Set<string>()
      for (const f of d.files ?? []) {
        const parts = f.path.split('/')
        if (parts.length > 1) dirs.add(parts[0])
      }
      setOpen(dirs)
      if (!selected) {
        const first = (d.files ?? []).find((f: BundleFile) => f.kind === 'concept')
        setSelected(first?.path ?? (d.files ?? [])[0]?.path ?? null)
      }
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lakeId, productId])

  useEffect(() => {
    void load()
  }, [load])

  // Escape leaves full-screen, because a view that fills the window and traps
  // you in it is the reason people distrust full-screen modes.
  useEffect(() => {
    if (!full) return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setFull(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [full])

  const files: BundleFile[] = data?.files ?? []
  const filtered = useMemo(() => {
    const n = q.trim().toLowerCase()
    if (!n) return files
    return files.filter(
      (f) =>
        f.path.toLowerCase().includes(n) ||
        (f.title ?? '').toLowerCase().includes(n) ||
        (f.type ?? '').toLowerCase().includes(n) ||
        (f.text ?? '').toLowerCase().includes(n),
    )
  }, [files, q])

  const tree = useMemo(() => buildTree(filtered), [filtered])
  const current = files.find((f) => f.path === selected) ?? null

  useEffect(() => {
    setDraft(null)
    setSaved(null)
    setMode((m) => (m === 'edit' ? 'read' : m))
    // Reveal whatever was selected — following a link into a collapsed folder
    // and landing on a file you cannot see in the tree is disorienting.
    if (selected) {
      const parts = selected.split('/')
      setOpen((s0) => {
        const next = new Set(s0)
        for (let i = 0; i < parts.length - 1; i++) next.add(parts.slice(0, i + 1).join('/'))
        return next
      })
    }
  }, [selected])

  async function save() {
    if (!current || draft == null) return
    setSaving(true)
    try {
      await api.saveOkfFile(lakeId, { path: current.path, text: draft })
      setSaved(current.path)
      setDraft(null)
      await load()
      setMode('read')
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setSaving(false)
    }
  }

  const shell = (
    <div
      className={cx(
        'flex min-h-0 flex-col',
        full
          ? 'fixed inset-0 z-[90] bg-page'
          : 'surface-card overflow-hidden',
      )}
    >
      {/* ---- the repository bar ------------------------------------- */}
      <div className="grad-steel-r flex flex-wrap items-center gap-3 border-b border-ink-900/[0.08] px-4 py-2.5">
        <span className="grad-ember grid h-8 w-8 shrink-0 place-items-center rounded-lg text-link ring-1 ring-inset ring-white/60">
          <Folder size={15} />
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[12.5px] font-semibold text-ink-900">
              {/* SPELLED OUT. "OKF v0.2" told a reader the version of a format
                  they had never heard of; the name says what it is. The version
                  is still on the conformance badge below, which is the one
                  place it decides anything. */}
              {data ? 'Open Knowledge Format bundle' : 'Reading the bundle…'}
            </span>
            {data && (
              <Chip variant={productId ? 'brand' : 'light'}>
                {productId ? 'this product' : 'the lake'}
              </Chip>
            )}
          </div>
          <div className="text-[11px] text-ink-500">
            {data
              ? `${data.counts.files} files · ${data.counts.concepts} concepts · ${Math.round((data.counts.bytes ?? 0) / 1024)} kB`
              : ''}
          </div>
        </div>

        <div className="relative ml-2 min-w-[180px] flex-1 sm:max-w-[300px]">
          <Search
            size={14}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-400"
          />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search files and contents…"
            className="input-search w-full"
            aria-label="Search the repository"
          />
        </div>

        {data?.conformance && (
          <Badge
            tone={data.conformance.conformant ? 'ok' : 'danger'}
            icon={<BadgeCheck size={11} />}
            title={
              data.conformance.conformant
                ? 'The three conformance rules of OKF §11 all pass.'
                : `${(data.conformance.errors ?? []).length} conformance error(s).`
            }
          >
            {data.conformance.conformant ? 'OKF conformant' : 'not conformant'}
          </Badge>
        )}

        <div className="ml-auto flex items-center gap-2">
          <Segmented
            size="sm"
            ariaLabel="View mode"
            value={mode}
            onChange={(m) => {
              setMode(m)
              if (m === 'edit' && current) setDraft(current.text ?? '')
            }}
            options={[
              { value: 'read', label: 'Read', title: 'Rendered, the way it ships' },
              {
                value: 'edit',
                label: 'Edit',
                title: canEdit
                  ? 'Edit the file; it saves back to the concept'
                  : 'This product belongs to someone else — you can read it, not change it.',
                // TWO DIFFERENT QUESTIONS, and only one of them was asked.
                // `editable` is a property of the FILE — `index.md` and
                // `log.md` are generated and cannot be written whoever you are.
                // `canEdit` is a property of the READER. A reviewer opening
                // somebody else's product for the read-only review passed the
                // first and should never have passed the second.
                disabled: !current?.editable || !canEdit,
              },
              { value: 'source', label: 'Source', title: 'The exact bytes' },
            ]}
          />
          {/* Also a span: making the reader bigger is not an edit, and a
              disabled fieldset would otherwise take full screen away from the
              one person who most needs to read carefully. */}
          <span
            role="button"
            tabIndex={0}
            className="btn btn-light !px-2 !py-1.5 cursor-pointer"
            onClick={() => setFull((f) => !f)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFull((f) => !f) }
            }}
            title={full ? 'Leave full screen (Esc)' : 'Full screen'}
          >
            {full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </span>
        </div>
      </div>

      {loading && !data && (
        <div className="p-6">
          <Loading rows={6} />
        </div>
      )}
      {error && (
        <div className="p-5">
          <ErrorNote error={error} />
        </div>
      )}

      {/* A definite height, not `flex-1`.
          `flex-1` is `flex: 1 1 0%`, and in a column flex container that basis
          wins over `height` — the grid then GREW to fit its content, so a
          135-file tree stretched the page to 4,700px and no pane ever
          scrolled. The frame is fixed; the panes scroll inside it. */}
      {data && (
        <div
          className={cx(
            'grid min-h-0 divide-x divide-ink-900/[0.07]',
            'grid-cols-1 lg:grid-cols-[268px_minmax(0,1fr)] xl:grid-cols-[268px_minmax(0,1fr)_296px]',
          )}
          style={{ height: full ? 'calc(100vh - 53px)' : 620 }}
        >
          {/* ---- the tree --------------------------------------------- */}
          <div className="min-h-0 overflow-y-auto bg-paper-50/60">
            <div className="px-3 py-2 text-[10px] font-semibold uppercase tracking-[0.11em] text-ink-400">
              Knowledge
            </div>
            {tree.children.length === 0 ? (
              <div className="px-4 py-6 text-center text-[12px] text-ink-400">
                Nothing matches that.
              </div>
            ) : (
              <ul className="pb-4">
                {tree.children.map((n) => (
                  <TreeRow
                    key={n.path}
                    node={n}
                    depth={0}
                    open={open}
                    onToggle={(p) =>
                      setOpen((s) => {
                        const next = new Set(s)
                        next.has(p) ? next.delete(p) : next.add(p)
                        return next
                      })
                    }
                    selected={selected}
                    onSelect={setSelected}
                  />
                ))}
              </ul>
            )}
          </div>

          {/* ---- the file ---------------------------------------------- */}
          <div className="min-h-0 overflow-y-auto">
            {!current ? (
              <div className="p-8">
                <Empty title="Pick a file." />
              </div>
            ) : (
              <FileView
                file={current}
                mode={mode}
                draft={draft}
                onDraft={setDraft}
                saving={saving}
                savedPath={saved}
                onSave={save}
                onDiscard={() => {
                  setDraft(current.text ?? '')
                }}
                onOpenPath={(p) => {
                  if (files.some((f) => f.path === p)) setSelected(p)
                }}
              />
            )}
          </div>

          {/* ---- the context rail --------------------------------------- */}
          <div className="hidden min-h-0 overflow-y-auto bg-paper-50/60 xl:block">
            <ContextRail file={current} bundle={data} onOpenPath={setSelected} files={files} />
          </div>
        </div>
      )}
    </div>
  )

  if (!embedded) return shell
  return (
    <>
      {/* When full-screen the shell is fixed, so the flow keeps a placeholder
          rather than collapsing the page behind it. */}
      {full && <div className="surface-card h-[620px] opacity-0" aria-hidden />}
      {shell}
    </>
  )
}

/* ------------------------------------------------------------- tree rows -- */

function TreeRow({
  node,
  depth,
  open,
  onToggle,
  selected,
  onSelect,
}: {
  node: TreeNode
  depth: number
  open: Set<string>
  onToggle: (path: string) => void
  selected: string | null
  onSelect: (path: string) => void
}) {
  const isDir = !node.file
  const isOpen = open.has(node.path)
  const g = grammarFor(node.file?.type)
  const Icon = g.icon
  const active = selected === node.path

  return (
    <li>
      {/* A SPAN, NOT A BUTTON. A product you do not own renders inside a
          disabled `<fieldset>`, which makes descendant FORM CONTROLS inert.
          That is right for Save and Author; it is wrong for opening a file.
          An approver who cannot expand `entities/` or read `employee.md`
          cannot see what they are being asked to approve, which is the whole
          reason they were let into the product at all. A span is not a form
          control, so the fieldset does not reach it — and expanding a folder
          or selecting a file writes nothing either way. */}
      <span
        role="treeitem"
        aria-expanded={isDir ? isOpen : undefined}
        aria-selected={active}
        tabIndex={0}
        onClick={() => (isDir ? onToggle(node.path) : onSelect(node.path))}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            isDir ? onToggle(node.path) : onSelect(node.path)
          }
        }}
        className={cx(
          'flex w-full cursor-pointer items-center gap-1.5 py-[5px] pr-2 text-left transition-colors',
          active ? 'bg-brand-50 text-ink-900' : 'hover:bg-ink-900/[0.035]',
        )}
        style={{ paddingLeft: 10 + depth * 13 }}
      >
        {isDir ? (
          <>
            <ChevronRight
              size={12}
              className={cx('shrink-0 text-ink-400 transition-transform', isOpen && 'rotate-90')}
            />
            {isOpen ? (
              <FolderOpen size={13} className="shrink-0 text-link" />
            ) : (
              <Folder size={13} className="shrink-0 text-ink-400" />
            )}
            <span className="truncate text-[12px] font-medium text-ink-700">{node.name}</span>
            <span className="ml-auto shrink-0 font-mono text-[10px] text-ink-300">
              {node.children.length}
            </span>
          </>
        ) : (
          <>
            <span className="w-3 shrink-0" />
            <Icon size={13} className="shrink-0" style={{ color: g.tint }} />
            <span
              className={cx(
                'truncate text-[12px]',
                active ? 'font-semibold text-ink-900' : 'text-ink-600',
              )}
            >
              {node.name}
            </span>
            {node.file?.editable === false && (
              <span
                className="ml-auto shrink-0 font-mono text-[9px] uppercase tracking-wide text-ink-300"
                title={`Generated from ${node.file.generated_from ?? 'other files'}`}
              >
                gen
              </span>
            )}
          </>
        )}
      </span>
      {isDir && isOpen && (
        <ul>
          {node.children.map((c) => (
            <TreeRow
              key={c.path}
              node={c}
              depth={depth + 1}
              open={open}
              onToggle={onToggle}
              selected={selected}
              onSelect={onSelect}
            />
          ))}
        </ul>
      )}
    </li>
  )
}

/* ------------------------------------------------------------- the file -- */

function FileView({
  file,
  mode,
  draft,
  onDraft,
  saving,
  savedPath,
  onSave,
  onDiscard,
  onOpenPath,
}: {
  file: BundleFile
  mode: 'read' | 'edit' | 'source'
  draft: string | null
  onDraft: (t: string) => void
  saving: boolean
  savedPath: string | null
  onSave: () => void
  onDiscard: () => void
  onOpenPath: (path: string) => void
}) {
  const g = grammarFor(file.type)
  const Icon = g.icon
  const fm = file.frontmatter ?? {}
  const dirty = draft != null && draft !== (file.text ?? '')

  return (
    <div className="min-h-full">
      {/* ---- the type header. This is the part a card view never gave you:
              what KIND of thing this is, stated in its own vocabulary, before
              a single line of prose. ---------------------------------- */}
      <div
        className="relative overflow-hidden border-b border-ink-900/[0.07] px-6 py-5"
        style={{ background: `linear-gradient(135deg, ${g.tint}12, transparent 62%)` }}
      >
        <div className="flex flex-wrap items-start gap-3">
          <span
            className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-paper ring-1 ring-inset ring-ink-900/[0.07]"
            style={{ color: g.tint }}
          >
            <Icon size={18} />
          </span>
          <div className="min-w-0 flex-1">
            <div
              className="text-[10.5px] font-semibold uppercase tracking-[0.14em]"
              style={{ color: g.tint }}
            >
              {g.label}
            </div>
            <h2 className="mt-1 font-serif text-[24px] leading-tight text-ink-900">
              {file.title || file.path.split('/').pop()}
            </h2>
            <div className="mt-1.5 flex flex-wrap items-center gap-2">
              <span className="font-mono text-[11px] text-ink-400">{file.path}</span>
              {fm.status && <Chip variant="light">{String(fm.status)}</Chip>}
              {file.editable === false && (
                <Chip
                  variant="hollow"
                  title={`This file is generated from ${file.generated_from ?? 'other files'}, so an edit here would be overwritten on the next render.`}
                >
                  generated · read-only
                </Chip>
              )}
              {savedPath === file.path && (
                <Badge tone="ok" icon={<Check size={10} />}>
                  saved
                </Badge>
              )}
            </div>
            {fm.description && (
              <p className="mt-3 max-w-[70ch] text-[13px] leading-relaxed text-ink-600">
                {String(fm.description)}
              </p>
            )}
          </div>
        </div>

        {/* The type's own promoted fields — what a Metric or a Rule is
            expected to carry, drawn only where the file actually has it. */}
        {g.fields.some((k) => fm[k] != null) && (
          <div className="mt-4 flex flex-wrap gap-x-6 gap-y-2 border-t border-ink-900/[0.06] pt-3">
            {g.fields
              .filter((k) => fm[k] != null)
              .map((k) => (
                <FrontmatterField key={k} name={k} value={fm[k]} />
              ))}
          </div>
        )}
      </div>

      {(file.warnings ?? []).length > 0 && (
        <div className="px-6 pt-4">
          <InsightNote tone="warn" icon={<ShieldAlert size={14} />}>
            {(file.warnings ?? []).join(' · ')}
          </InsightNote>
        </div>
      )}

      {/* ---- the body ------------------------------------------------ */}
      {mode === 'read' && (
        <div className="px-6 py-5">
          <Markdown
            source={file.body ?? file.text ?? ''}
            showAttributes={false}
            showToggle={false}
            onLinkClick={(href) => onOpenPath(resolveBundlePath(file.path, href))}
          />
          <BodyLinks text={file.body ?? file.text ?? ''} onOpenPath={onOpenPath} basePath={file.path} />
        </div>
      )}

      {mode === 'source' && (
        <div className="p-3">
          <CodeMirror
            value={file.text ?? ''}
            height="520px"
            editable={false}
            extensions={[markdown()]}
            basicSetup={{ lineNumbers: true, foldGutter: true, highlightActiveLine: false }}
          />
        </div>
      )}

      {mode === 'edit' && (
        <div className="p-3">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <button className="btn btn-brand !text-[12px]" disabled={!dirty || saving} onClick={onSave}>
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
              {saving ? 'Saving…' : dirty ? 'Save to the concept' : 'No changes'}
            </button>
            <button className="btn btn-light !text-[12px]" disabled={!dirty} onClick={onDiscard}>
              <RotateCcw size={13} /> Discard
            </button>
            <span className="text-[11.5px] text-ink-500">
              The file is the interface; the concept is the store. Saving writes a new revision and
              is ledgered.
            </span>
          </div>
          <CodeMirror
            value={draft ?? file.text ?? ''}
            height="480px"
            extensions={[markdown()]}
            onChange={onDraft}
            basicSetup={{ lineNumbers: true, foldGutter: true, autocompletion: false }}
          />
        </div>
      )}
    </div>
  )
}

/**
 * One value from a frontmatter list, as a person would read it.
 *
 * `String(v)` on an object is `[object Object]`, and that is what the
 * Repository showed for every attribute an entity has: six identical chips
 * saying nothing, in the panel whose entire job is to say where a business
 * name lives. The list was the right shape and the renderer only handled
 * strings.
 *
 * Deliberately structural, not domain-specific. It looks for the shapes OKF
 * frontmatter actually uses — a named thing, a mapped thing, a triple — and
 * falls back to the keys rather than to `[object Object]`, because a reader
 * who sees `name, maps_to, semantic_role` at least knows what they are
 * looking at.
 */
function readable(v: any): string {
  if (v === null || v === undefined) return '—'
  if (typeof v !== 'object') return String(v)
  if (Array.isArray(v)) return v.map(readable).join(', ')

  // `Employee number → …employees.employee_no` — an attribute, which is the
  // commonest object in this position by a wide margin.
  const label = v.name ?? v.title ?? v.label ?? v.term ?? v.key
  const target = v.maps_to ?? v.column ?? v.path ?? v.resource
  if (label && target) return `${label} → ${target}`
  if (label) return String(label)

  // `Employee assigned_to Department` — a relationship.
  if (v.from && v.to) return `${v.from} ${v.verb ?? '→'} ${v.to}`
  if (target) return String(target)

  const keys = Object.keys(v)
  return keys.length ? `{ ${keys.slice(0, 4).join(', ')} }` : '{}'
}

/** One promoted frontmatter field, rendered as a field rather than as YAML. */
function FrontmatterField({ name, value }: { name: string; value: any }) {
  const list = Array.isArray(value) ? value : null
  return (
    <div className="min-w-0">
      <div className="text-[9.5px] font-semibold uppercase tracking-[0.11em] text-ink-400">
        {name.replace(/_/g, ' ')}
      </div>
      {list ? (
        <div className="mt-1 flex flex-wrap gap-1">
          {list.slice(0, 6).map((v, i) => (
            <span
              key={i}
              className="rounded bg-paper px-1.5 py-0.5 font-mono text-[10.5px] text-ink-600 ring-1 ring-inset ring-ink-900/[0.07]"
              title={typeof v === 'object' ? JSON.stringify(v) : undefined}
            >
              {readable(v)}
            </span>
          ))}
          {list.length > 6 && (
            <span className="text-[10.5px] text-ink-400">+{list.length - 6} more</span>
          )}
        </div>
      ) : (
        <div className="mt-1 max-w-[36ch] truncate text-[12.5px] text-ink-800">
          {typeof value === 'object' ? JSON.stringify(value) : String(value)}
        </div>
      )}
    </div>
  )
}

/**
 * The concept's outbound links, as navigation.
 *
 * OKF expresses relationships as ordinary Markdown links between concept
 * files, so `[Pay Grade G5](../compensation/pay-grade-g5.md)` is not a
 * hyperlink — it is a semantic edge. Listing them under the body turns the
 * repository into a graph you can walk without leaving the reading view.
 */
/** Resolve a bundle-relative link against the file it appeared in.
 *
 * Shared by the rendered body and the "Links out" chips below it, so the two
 * cannot disagree about where the same href points -- they are two parsers over
 * the same bytes and only one of them used to work.
 */
function resolveBundlePath(basePath: string, href: string): string {
  const stack = basePath.split('/').slice(0, -1)
  for (const part of href.split('#')[0].split('/')) {
    if (part === '..') stack.pop()
    else if (part && part !== '.') stack.push(part)
  }
  return stack.join('/')
}

function BodyLinks({
  text,
  basePath,
  onOpenPath,
}: {
  text: string
  basePath: string
  onOpenPath: (path: string) => void
}) {
  const links = useMemo(() => {
    const out: Array<{ label: string; target: string }> = []
    const re = /\[([^\]]+)\]\(([^)]+\.md)\)/g
    let m: RegExpExecArray | null
    while ((m = re.exec(text))) {
      out.push({ label: m[1], target: resolveBundlePath(basePath, m[2]) })
    }
    return out
  }, [text, basePath])

  if (!links.length) return null
  return (
    <div className="mt-6 border-t border-ink-900/[0.06] pt-4">
      <div className="mb-2 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.11em] text-ink-400">
        <Link2 size={11} /> Links out — each one is a semantic edge
      </div>
      <div className="flex flex-wrap gap-1.5">
        {links.map((l, i) => (
          <button
            key={i}
            onClick={() => onOpenPath(l.target)}
            className="rounded-lg bg-brand-50 px-2 py-1 text-[11.5px] font-medium text-link transition-colors hover:bg-brand-100"
            title={l.target}
          >
            {l.label}
          </button>
        ))}
      </div>
    </div>
  )
}

/* -------------------------------------------------------- the right rail -- */

function ContextRail({
  file,
  bundle,
  files,
  onOpenPath,
}: {
  file: BundleFile | null
  bundle: any
  files: BundleFile[]
  onOpenPath: (path: string) => void
}) {
  const fm = file?.frontmatter ?? {}
  const conformance = bundle?.conformance ?? {}
  const health = bundle?.health ?? {}
  const unresolved: any[] = bundle?.unresolved_links ?? []

  /** Which files link TO this one. The other half of the edge. */
  const inbound = useMemo(() => {
    if (!file) return []
    const target = file.path
    return files.filter((f) => {
      if (f.path === target || !f.text) return false
      const dir = f.path.split('/').slice(0, -1)
      const re = /\]\(([^)]+\.md)\)/g
      let m: RegExpExecArray | null
      while ((m = re.exec(f.text))) {
        const stack = [...dir]
        for (const p of m[1].split('/')) {
          if (p === '..') stack.pop()
          else if (p !== '.') stack.push(p)
        }
        if (stack.join('/') === target) return true
      }
      return false
    })
  }, [file, files])

  return (
    <div className="space-y-4 p-4">
      <div className="text-[10px] font-semibold uppercase tracking-[0.11em] text-ink-400">
        Context
      </div>

      {file && (
        <>
          <RailBlock label="Type">
            <Chip variant="light">{file.type || '—'}</Chip>
          </RailBlock>

          {Object.keys(fm).filter((k) => !['type', 'title', 'description'].includes(k)).length >
            0 && (
            <RailBlock label="Frontmatter">
              <dl className="space-y-1.5">
                {Object.entries(fm)
                  .filter(([k]) => !['type', 'title', 'description'].includes(k))
                  .slice(0, 10)
                  .map(([k, v]) => (
                    <div key={k} className="text-[11.5px]">
                      <dt className="text-ink-400">{k.replace(/_/g, ' ')}</dt>
                      <dd className="mt-0.5 break-words font-mono text-[10.5px] text-ink-700">
                        {Array.isArray(v)
                          ? `${v.length} value(s)`
                          : typeof v === 'object'
                            ? JSON.stringify(v)
                            : String(v)}
                      </dd>
                    </div>
                  ))}
              </dl>
            </RailBlock>
          )}

          <RailBlock label={`Referenced by · ${inbound.length}`}>
            {inbound.length === 0 ? (
              <p className="text-[11.5px] text-ink-400">
                Nothing links here. Not an error — a leaf concept is ordinary.
              </p>
            ) : (
              <div className="space-y-1">
                {inbound.slice(0, 8).map((f) => (
                  <button
                    key={f.path}
                    onClick={() => onOpenPath(f.path)}
                    className="block w-full truncate rounded px-1.5 py-1 text-left font-mono text-[10.5px] text-ink-600 transition-colors hover:bg-paper hover:text-link"
                  >
                    {f.path}
                  </button>
                ))}
              </div>
            )}
          </RailBlock>
        </>
      )}

      {/* ---- OKF v0.2 conformance, on the bundle rather than the file --- */}
      <div className="rounded-xl border border-ink-900/[0.08] bg-paper p-3">
        <div className="flex items-center gap-2">
          <BadgeCheck
            size={14}
            className={conformance.conformant ? 'text-ok' : 'text-danger'}
          />
          {/* The version stays HERE, and only here: conformance is checked
              against a specific one, so dropping it would leave "conformant"
              without saying conformant to what. */}
          <span className="text-[12px] font-semibold text-ink-900">
            Open Knowledge Format v{bundle?.okf_version ?? '0.2'}
          </span>
          <Badge tone={conformance.conformant ? 'ok' : 'danger'} className="ml-auto">
            {conformance.conformant ? 'conformant' : 'errors'}
          </Badge>
        </div>

        <p className="mt-2 text-[10.5px] leading-relaxed text-ink-500">
          Conformance is the three rules of §11. Health is everything §11 explicitly forbids
          rejecting a bundle for — they are reported apart on purpose.
        </p>

        <div className="mt-3 space-y-2 border-t border-ink-900/[0.06] pt-3">
          <RailStat label="Concepts" value={conformance.concepts ?? bundle?.counts?.concepts} />
          <RailStat label="Files" value={bundle?.counts?.files} />
          <RailStat
            label="Conformance errors"
            value={(conformance.errors ?? []).length}
            tone={(conformance.errors ?? []).length ? 'danger' : 'ok'}
          />
          <RailStat
            label="Unresolved links"
            value={unresolved.length}
            tone={unresolved.length ? 'warn' : 'ok'}
          />
          {typeof health.orphans === 'number' && (
            <RailStat label="Orphans" value={health.orphans} tone={health.orphans ? 'warn' : 'ok'} />
          )}
        </div>

        {(conformance.errors ?? []).length > 0 && (
          <ul className="mt-3 space-y-1 border-t border-ink-900/[0.06] pt-3">
            {(conformance.errors ?? []).slice(0, 5).map((e: any, i: number) => (
              <li key={i} className="text-[10.5px] leading-snug text-danger">
                {typeof e === 'string' ? e : e.message ?? JSON.stringify(e)}
              </li>
            ))}
          </ul>
        )}

        {unresolved.length > 0 && (
          <div className="mt-3 border-t border-ink-900/[0.06] pt-3">
            <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-warn">
              Links that resolve to nothing
            </div>
            <ul className="mt-1 space-y-1">
              {unresolved.slice(0, 5).map((u: any, i: number) => (
                <li key={i} className="break-words font-mono text-[10px] text-ink-500">
                  {u.from} → {u.target}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  )
}

function RailBlock({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-ink-900/[0.08] bg-paper p-3">
      <div className="mb-2 text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
        {label}
      </div>
      {children}
    </div>
  )
}

function RailStat({
  label,
  value,
  tone,
}: {
  label: string
  value: any
  tone?: 'ok' | 'warn' | 'danger'
}) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-[11.5px]">
      <span className="text-ink-500">{label}</span>
      <span
        className={cx(
          'figure font-semibold',
          tone === 'danger'
            ? 'text-danger'
            : tone === 'warn'
              ? 'text-warn'
              : tone === 'ok'
                ? 'text-ok'
                : 'text-ink-900',
        )}
      >
        {value ?? '—'}
      </span>
    </div>
  )
}
