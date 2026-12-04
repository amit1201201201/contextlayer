import { useMemo, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronLeft,
  CircleAlert,
  Layers,
  Library,
  Loader2,
  Scale,
  Search,
  Target,
  TriangleAlert,
  Unlink,
} from 'lucide-react'

import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Section, cx } from '../../components/ui'
import { InductionPanel } from '../atlas/InductionPanel'

/**
 * The Ontology Hub — starting a lake from a published vocabulary rather than
 * from an empty page.
 *
 * A steward opening a new Context Lake faces the hardest screen in the product:
 * nothing, and a prompt to define meaning. This answers it with packs mined
 * from sources that already encode a domain, so the first act is *reviewing* a
 * domain model rather than inventing one.
 *
 * The screen is three steps and the order is load-bearing:
 *
 * · **Browse** by domain, because a steward arrives knowing their vertical and
 *   not our pack keys.
 * · **Preview against this lake** — the only screen where the lake matters, and
 *   the only place the interesting question gets answered: what does this
 *   collide with? Collisions render side by side with what the lake already
 *   holds, and default to being kept.
 * · **Adopt**, which is the only step that writes.
 *
 * The counts on a pack card are deliberately concept AND relationship. A
 * vocabulary that ships 300 terms and no relationships is a word list, and a
 * steward comparing two packs needs to see which one carries structure.
 */

type Ctx = { lakeId: string }

interface PackSummary {
  key: string
  title: string
  domain: string
  description: string
  provenance: string
  concept_count: number
  edge_count: number
  source_urls: string[]
  licence: { name: string; holder: string | null; share_alike: boolean | null; warning?: string }
}

interface DomainGroup {
  domain: string
  packs: PackSummary[]
  concept_count: number
}

interface Collision {
  path: string
  pack_title: string
  existing_title: string
  existing_description: string | null
}

interface PreviewShape {
  pack_key: string
  pack_title: string
  summary: string
  new_concepts: Array<{
    path: string
    title: string
    node_type: string
    description: string | null
  }>
  collisions: Collision[]
  edges: Array<{ edge_type: string; from: string; to: string }>
  unresolvable_edges: Array<{ edge_type: string; from: string; to: string }>
}

export default function TabOntology() {
  const { lakeId } = useOutletContext<Ctx>()
  const [selected, setSelected] = useState<string | null>(null)

  if (selected) {
    return <PackDetail lakeId={lakeId} packKey={selected} onBack={() => setSelected(null)} />
  }
  return <Catalogue lakeId={lakeId} onOpen={setSelected} />
}

// --------------------------------------------------------------------------
//  1 · Browse
// --------------------------------------------------------------------------
function Catalogue({ lakeId, onOpen }: { lakeId: string; onOpen: (k: string) => void }) {
  const { data, error, loading } = useApi<any>(() => api.ontologyPacks(), [])
  const imports = useApi<any>(() => api.ontologyImports(lakeId), [lakeId])
  const [q, setQ] = useState('')

  const adopted = useMemo(() => {
    const m = new Map<string, string>()
    for (const i of imports.data?.imports ?? []) m.set(i.pack_key, i.state)
    return m
  }, [imports.data])

  const groups: DomainGroup[] = useMemo(() => {
    const all: DomainGroup[] = data?.domains ?? []
    const needle = q.trim().toLowerCase()
    if (!needle) return all
    return all
      .map((g) => ({
        ...g,
        packs: g.packs.filter(
          (p) =>
            p.title.toLowerCase().includes(needle) ||
            p.domain.toLowerCase().includes(needle) ||
            p.description.toLowerCase().includes(needle),
        ),
      }))
      .filter((g) => g.packs.length > 0)
  }, [data, q])

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
        <Library size={16} className="text-brand-600" />
        <span className="text-[12.5px] leading-relaxed text-ink-600">
          Published vocabularies you can adopt into this lake. Adopting one creates concepts you
          then own and edit — it is a starting point, not a dependency.
        </span>
        {data && (
          <span className="ml-auto shrink-0 text-[11.5px] text-ink-500">
            <span className="figure">{data.totals.packs}</span> packs ·{' '}
            <span className="figure">{data.totals.concepts.toLocaleString()}</span> concepts ·{' '}
            <span className="figure">{data.totals.edges.toLocaleString()}</span> relationships
          </span>
        )}
      </div>

      {/* Induction first: adopting a published pack and reading meaning off
          your own data answer the same question from opposite directions, and
          the one that uses YOUR data deserves to be seen before the catalogue. */}
      <InductionPanel lakeId={lakeId} />

      {error && <ErrorNote error={error} />}
      {loading && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Reading the catalogue…
        </div>
      )}

      {data && (
        <>
          <label className="relative block">
            <Search
              size={14}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-400"
            />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Filter by vertical, title or description"
              className="w-full rounded-lg border border-ink-900/[0.10] bg-paper py-2 pl-9 pr-3 text-[12.5px] outline-none placeholder:text-ink-400 focus:border-brand-500"
            />
          </label>

          {groups.length === 0 && (
            <Empty title="Nothing matches that" detail="Clear the filter to see every pack." />
          )}

          {groups.map((g) => (
            <Section
              key={g.domain}
              title={g.domain}
              icon={<Layers size={15} />}
              sub={`${g.packs.length} pack${g.packs.length === 1 ? '' : 's'} · ${g.concept_count.toLocaleString()} concepts`}
            >
              <div className="grid gap-3 md:grid-cols-2">
                {g.packs.map((p) => (
                  <PackCard
                    key={p.key}
                    pack={p}
                    state={adopted.get(p.key)}
                    onOpen={() => onOpen(p.key)}
                  />
                ))}
              </div>
            </Section>
          ))}
        </>
      )}
    </div>
  )
}

function PackCard({
  pack,
  state,
  onOpen,
}: {
  pack: PackSummary
  state?: string
  onOpen: () => void
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      className="group flex w-full flex-col rounded-xl border border-ink-900/[0.08] bg-paper p-4 text-left transition hover:border-pwc-logo-bright/60 hover:shadow-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500"
    >
      <div className="flex items-start gap-2">
        <BookOpen size={15} className="mt-0.5 shrink-0 text-brand-600" />
        <span className="text-[13px] font-semibold leading-snug text-ink-800">{pack.title}</span>
        {state === 'accepted' && (
          <Badge tone="ok" className="ml-auto shrink-0">
            Adopted
          </Badge>
        )}
        {state === 'proposed' && (
          <Badge tone="warn" className="ml-auto shrink-0">
            Proposed
          </Badge>
        )}
      </div>

      <p className="mt-2 line-clamp-3 text-[11.5px] leading-relaxed text-ink-500">
        {pack.description}
      </p>

      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        <Chip variant="ink">
          <span className="figure">{pack.concept_count}</span> concepts
        </Chip>
        {/* Relationships shown beside concepts, never instead of them: a pack
            with 300 terms and no edges is a word list, and the difference is
            invisible if only one number is on the card. */}
        <Chip variant={pack.edge_count > 0 ? 'ink' : 'hollow'}>
          <span className="figure">{pack.edge_count}</span> relationships
        </Chip>
        {/* Share-alike is a constraint on what a customer deliverable may be
            licensed as, so it belongs where packs are compared — not in a
            NOTICE file read after the fact. */}
        {pack.licence?.share_alike && <Chip variant="hollow">{pack.licence.name}</Chip>}
        <span className="ml-auto flex items-center gap-1 text-[11px] text-ink-400 transition group-hover:text-brand-600">
          Preview <ArrowRight size={12} />
        </span>
      </div>
    </button>
  )
}

// --------------------------------------------------------------------------
//  2 · Preview against this lake, then adopt
// --------------------------------------------------------------------------
export function PackDetail({
  lakeId,
  productId,
  packKey,
  onBack,
}: {
  lakeId: string
  /** Set to adopt into a PRODUCT's own meaning layer rather than the lake's
   *  shared one. The backend has accepted this on both preview and propose
   *  since the overlay landed; nothing ever passed it. */
  productId?: string
  packKey: string
  onBack: () => void
}) {
  const pack = useApi<any>(() => api.ontologyPack(packKey), [packKey])
  const preview = useApi<PreviewShape>(
    () => api.ontologyPreview(lakeId, packKey, productId),
    [lakeId, packKey, productId],
  )

  // A collision defaults to being KEPT — the lake's own definition wins unless
  // a human says otherwise. Overwriting an authored concept with a stock one is
  // the single worst thing this feature could do, so it is never the default.
  const [overwrite, setOverwrite] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<HelixError | null>(null)
  const [done, setDone] = useState<any>(null)

  const collisions = preview.data?.collisions ?? []
  const fit: any = (preview.data as any)?.fit
  const newConcepts = preview.data?.new_concepts ?? []

  /**
   * Which concepts to actually adopt.
   *
   * `null` means "not chosen yet" and resolves to the fit report's
   * recommendation — the concepts this estate's own schema evidences. That is
   * the whole point: a pack is a vocabulary the world agrees on, not a
   * description of this business, and adopting all 72 of Schema.org Health into
   * a lake that evidences fifteen puts fifty-seven concepts in the graph that
   * nothing grounds and every retrieval ranks past.
   */
  const [chosen, setChosen] = useState<Set<string> | null>(null)
  const recommended: string[] = fit?.recommended_paths ?? []
  const selected =
    chosen ?? new Set<string>(fit ? recommended : newConcepts.map((c) => c.path))

  const byPath: Record<string, any> = {}
  for (const c of fit?.concepts ?? []) byPath[c.path] = c

  // Two reasons to skip: the lake's own definition wins a collision, or this
  // estate shows no evidence for the concept and the steward left it out.
  const skipPaths = [
    ...collisions.filter((c) => !overwrite.has(c.path)).map((c) => c.path),
    ...newConcepts.filter((c) => !selected.has(c.path)).map((c) => c.path),
  ]

  function toggle(path: string) {
    const next = new Set(selected)
    next.has(path) ? next.delete(path) : next.add(path)
    setChosen(next)
  }

  async function adopt() {
    setBusy(true)
    setErr(null)
    try {
      const proposed: any = await api.proposeOntologyImport(lakeId, {
        pack_key: packKey,
        ...(productId ? { product_id: productId } : {}),
      })
      const result: any = await api.acceptOntologyImport(proposed.import_id, {
        skip_paths: skipPaths,
      })
      setDone(result)
    } catch (e) {
      setErr(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-5">
      <button
        type="button"
        onClick={onBack}
        className="flex items-center gap-1 text-[12px] text-ink-500 transition hover:text-brand-600"
      >
        <ChevronLeft size={14} /> All packs
      </button>

      {pack.error && <ErrorNote error={pack.error} />}
      {preview.error && <ErrorNote error={preview.error} />}
      {(pack.loading || preview.loading) && (
        <div className="flex items-center gap-2 px-1 py-6 text-[12.5px] text-ink-500">
          <Loader2 size={14} className="animate-spin" /> Checking this pack against your lake…
        </div>
      )}

      {pack.data && preview.data && (
        <>
          <Section
            title={pack.data.title}
            icon={<BookOpen size={15} />}
            sub={preview.data.summary}
          >
            <p className="text-[12px] leading-relaxed text-ink-600">{pack.data.description}</p>

            <div className="mt-3 flex flex-wrap items-center gap-1.5">
              {Object.entries(pack.data.node_types as Record<string, number>).map(([t, n]) => (
                <Chip key={t} variant="ink">
                  {t} <span className="figure">{n}</span>
                </Chip>
              ))}
            </div>

            {pack.data.source_urls?.length > 0 && (
              <div className="mt-3 flex items-start gap-2 rounded-lg border border-ink-900/[0.08] bg-ink-900/[0.02] p-3">
                <Scale size={13} className="mt-0.5 shrink-0 text-ink-400" />
                <div className="text-[11.5px] leading-relaxed text-ink-500">
                  {/* Licence is a fact about the artifact, not a footnote. A
                      steward shipping a Schema.org pack into a customer product
                      needs to know it is CC BY-SA before it ships. */}
                  <strong className="text-ink-700">{pack.data.licence?.name}</strong>
                  {pack.data.licence?.holder ? ` — ${pack.data.licence.holder}` : ''}. Sourced
                  from{' '}
                  {pack.data.source_urls.map((u: string, i: number) => (
                    <span key={u}>
                      {i > 0 && ', '}
                      <a
                        href={u}
                        target="_blank"
                        rel="noreferrer"
                        className="text-link underline underline-offset-2"
                      >
                        {u.replace(/^https?:\/\//, '').slice(0, 48)}
                      </a>
                    </span>
                  ))}
                  .
                  {pack.data.licence?.warning && (
                    <span className="mt-1.5 block font-medium text-link">
                      {pack.data.licence.warning}
                    </span>
                  )}
                </div>
              </div>
            )}
          </Section>

          {collisions.length > 0 && (
            <Section
              title={productId ? 'Already in this product' : 'Already in this lake'}
              icon={<TriangleAlert size={15} />}
              sub="Both readings, side by side. Yours is kept unless you say otherwise."
            >
              <div className="space-y-2">
                {collisions.map((c) => (
                  <CollisionRow
                    key={c.path}
                    collision={c}
                    overwrite={overwrite.has(c.path)}
                    onToggle={() =>
                      setOverwrite((prev) => {
                        const next = new Set(prev)
                        if (next.has(c.path)) next.delete(c.path)
                        else next.add(c.path)
                        return next
                      })
                    }
                  />
                ))}
              </div>
            </Section>
          )}

          {preview.data.unresolvable_edges.length > 0 && (
            <Section
              title="Relationships that will not land"
              icon={<Unlink size={15} />}
              sub="Reported rather than dropped quietly — an edge you are not told about is one you believed you were adopting."
            >
              <ul className="space-y-1">
                {preview.data.unresolvable_edges.map((e, i) => (
                  <li key={i} className="text-[11.5px] text-ink-500">
                    <code className="text-ink-600">{e.from}</code>{' '}
                    <span className="text-ink-400">—{e.edge_type}→</span>{' '}
                    <code className="text-ink-600">{e.to}</code>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          {fit && (
            <Section
              title="How much of this pack your data evidences"
              icon={<Target size={15} />}
              sub={fit.headline}
              right={
                <div className="flex items-center gap-2">
                  <button
                    className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                    onClick={() => setChosen(new Set(recommended))}
                  >
                    Evidenced only
                  </button>
                  <button
                    className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                    onClick={() => setChosen(new Set(newConcepts.map((c) => c.path)))}
                  >
                    Everything
                  </button>
                </div>
              }
            >
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone="ok">{fit.counts.grounded} grounded in a table</Badge>
                <Badge tone="brand">{fit.counts.related} seen in a column</Badge>
                <Badge tone="muted">{fit.counts.unevidenced} no counterpart</Badge>
              </div>
              <p className="mt-3 text-[11.5px] leading-relaxed text-ink-500">{fit.note}</p>
            </Section>
          )}

          <Section
            title="What this will create"
            icon={<Layers size={15} />}
            sub={
              fit
                ? `${selected.size} of ${newConcepts.length} concepts selected. Tick anything — an unevidenced concept you intend to model ahead of the data is a legitimate thing to adopt.`
                : `${newConcepts.length} concepts and ${preview.data.edges.length} relationships`
            }
          >
            <div className="max-h-96 overflow-y-auto rounded-lg border border-ink-900/[0.08]">
              <table className="w-full text-left text-[11.5px]">
                <thead className="sticky top-0 bg-ink-900/[0.03] text-ink-500">
                  <tr>
                    {fit && <th className="w-8 px-3 py-2" />}
                    <th className="px-3 py-2 font-medium">Concept</th>
                    <th className="px-3 py-2 font-medium">Type</th>
                    {fit ? (
                      <th className="px-3 py-2 font-medium">Evidence in your sources</th>
                    ) : (
                      <th className="px-3 py-2 font-medium">Path</th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {newConcepts.map((c) => {
                    const f = byPath[c.path]
                    const on = selected.has(c.path)
                    return (
                      <tr
                        key={c.path}
                        className={cx(
                          'border-t border-ink-900/[0.06]',
                          fit && 'cursor-pointer hover:bg-paper-50',
                          fit && !on && 'opacity-45',
                        )}
                        onClick={() => fit && toggle(c.path)}
                      >
                        {fit && (
                          <td className="px-3 py-1.5">
                            <span
                              className={cx(
                                'grid h-3.5 w-3.5 place-items-center rounded border',
                                on
                                  ? 'border-brand-500 bg-brand-500 text-white'
                                  : 'border-ink-900/20',
                              )}
                              aria-hidden
                            >
                              {on && <Check size={9} strokeWidth={3} />}
                            </span>
                          </td>
                        )}
                        <td className="px-3 py-1.5 text-ink-700">{c.title}</td>
                        <td className="px-3 py-1.5">
                          <Chip variant="hollow">{c.node_type}</Chip>
                        </td>
                        {fit ? (
                          <td className="px-3 py-1.5 text-ink-500">
                            <span
                              className={cx(
                                'mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle',
                                f?.tier === 'grounded'
                                  ? 'bg-ok'
                                  : f?.tier === 'related'
                                    ? 'bg-brand-500'
                                    : 'bg-ink-200',
                              )}
                            />
                            {f?.why ?? '—'}
                          </td>
                        ) : (
                          <td className="px-3 py-1.5 font-mono text-[10.5px] text-ink-400">
                            {c.path}
                          </td>
                        )}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </Section>

          {err && <ErrorNote error={err} />}

          {done ? (
            <div className="flex items-start gap-2 rounded-xl border border-ok/30 bg-ok/[0.06] p-4">
              <Check size={16} className="mt-0.5 shrink-0 text-ok" />
              <div className="text-[12.5px] leading-relaxed text-ink-700">
                Adopted. <span className="figure">{done.concepts_written}</span> concepts and{' '}
                <span className="figure">{done.edges_written}</span> relationships are now in{' '}
                {productId ? "this product's own layer" : 'this lake'}, as drafts and yours
                to edit.
                {done.concepts_skipped > 0 && (
                  <>
                    {' '}
                    <span className="figure">{done.concepts_skipped}</span> were skipped because you
                    kept your own definition.
                  </>
                )}
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
              <CircleAlert size={15} className="shrink-0 text-ink-400" />
              <span className="text-[11.5px] leading-relaxed text-ink-500">
                Adopting writes {newConcepts.length - skipPaths.length} concepts into{' '}
                {productId ? "this product's own meaning layer" : 'this lake'} as{' '}
                <strong>drafts</strong>. Nothing is published, and every one is
                editable afterwards.
              </span>
              <button
                type="button"
                onClick={adopt}
                disabled={busy}
                className="btn-brand ml-auto shrink-0 rounded-lg px-4 py-2 text-[12.5px] font-semibold disabled:opacity-60"
              >
                {busy ? (
                  <span className="flex items-center gap-2">
                    <Loader2 size={13} className="animate-spin" /> Adopting…
                  </span>
                ) : (
                  /* The button must name the same destination as the caption
                     above it. Saying "lake" over a sentence that says "this
                     product's own meaning layer" is the one place a reader
                     would reasonably stop trusting either. */
                  `Adopt into this ${productId ? 'product' : 'lake'}`
                )}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}

function CollisionRow({
  collision,
  overwrite,
  onToggle,
}: {
  collision: Collision
  overwrite: boolean
  onToggle: () => void
}) {
  return (
    <div
      className={cx(
        'rounded-lg border p-3 transition',
        overwrite ? 'border-pwc-logo-bright/50 bg-pwc-logo-bright/[0.04]' : 'border-ink-900/[0.08]',
      )}
    >
      <div className="flex items-center gap-2">
        <code className="font-mono text-[10.5px] text-ink-400">{collision.path}</code>
        <button
          type="button"
          onClick={onToggle}
          className="ml-auto rounded-md border border-ink-900/[0.12] px-2.5 py-1 text-[11px] font-medium text-ink-600 transition hover:border-brand-500 hover:text-brand-600"
        >
          {overwrite ? 'Keep mine' : 'Use the pack’s'}
        </button>
      </div>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <div className="rounded-md bg-ink-900/[0.03] p-2">
          <div className="text-[10px] uppercase tracking-wide text-ink-400">In your lake</div>
          <div className="mt-0.5 text-[12px] font-medium text-ink-700">
            {collision.existing_title}
          </div>
          <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-ink-500">
            {collision.existing_description ?? '—'}
          </p>
        </div>
        <div className="rounded-md bg-ink-900/[0.03] p-2">
          <div className="text-[10px] uppercase tracking-wide text-ink-400">In the pack</div>
          <div className="mt-0.5 text-[12px] font-medium text-ink-700">{collision.pack_title}</div>
        </div>
      </div>
    </div>
  )
}
