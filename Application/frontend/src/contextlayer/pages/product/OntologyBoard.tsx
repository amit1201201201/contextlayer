import { Fragment, useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  ArrowRight,
  Boxes,
  BookOpen,
  Check,
  Database,
  FileText,
  Gavel,
  Link2,
  Loader2,
  Minus,
  RefreshCw,
  Pencil,
  Plus,
  Search,
  Sigma,
  Tags,
  Trash2,
} from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, Section, Segmented, cx } from '../../components/ui'
import { MetricStrip, StatTile } from '../../components/patterns'

/**
 * The product's ontology, as a BOARD rather than a stack.
 *
 * What this replaces: every entity, rule, glossary term and metric rendered as
 * a full-width card, one under the next, 264 of them. Nothing was wrong with
 * the data — you simply could not see it. There was no count to orient by, no
 * way to reach the metrics without scrolling past two hundred rules, and no
 * answer to "what does this product actually model" short of reading all of it.
 *
 * Three things fix that, and they are the same three the reference layout uses:
 *
 * · a COUNT ROW, so the shape of the vocabulary is the first thing on screen;
 * · TABS, so each kind is a place you go rather than a depth you scroll to;
 * · an OVERVIEW that samples each kind, so the landing tab answers the question
 *   without committing you to a list.
 *
 * ── On colour ─────────────────────────────────────────────────────────────
 * The reference tints each count card a different hue. This does not: the
 * palette is the product's own — ink on paper, brand orange for the one thing
 * that matters on a given surface — because six differently-coloured cards
 * would say six things are different in kind when they are six counts of the
 * same thing. The icons carry the distinction instead.
 */

/** The node types this product's meaning is made of, in reading order. */
const KINDS = [
  { key: 'Entity', label: 'Entities', icon: Boxes,
    blurb: 'The things this business talks about.' },
  { key: 'Metric', label: 'Metrics', icon: Sigma,
    blurb: 'Numbers, with the contract that makes them reproducible.' },
  { key: 'Attribute', label: 'Attributes', icon: Tags,
    blurb: 'Properties of the things above, and the values they take.' },
  { key: 'Glossary Term', label: 'Glossary', icon: BookOpen,
    blurb: 'Terms the documents define.' },
  { key: 'Business Rule', label: 'Rules', icon: Gavel,
    blurb: 'Obligations the documents state.' },
  // "Tables", not "Sources". Sitting next to a Documents tab, "Sources" read
  // as the parent of both — so a reader looking for their PDF opened it.
  { key: 'Source Table', label: 'Tables', icon: Database,
    blurb: 'The physical tables this meaning is grounded in.' },
  { key: 'Document', label: 'Documents', icon: FileText,
    blurb: 'The files the meaning was read out of.' },
] as const

//: RELATIONSHIPS IS NOT A CONCEPT KIND, and is kept out of `KINDS` for that
//: reason. Everything in `KINDS` is a row in `helix_concepts` with a node type;
//: a relationship is an EDGE BETWEEN two of them. Adding it to that list would
//: have made the count strip offer a seventh kind of thing to define and the
//: editor offer to author one, neither of which is true.
//: Kinds a build DISCOVERS rather than authors. Their presence proves the
//: sources were read; it does not mean the business has been modelled.
const DISCOVERED_KINDS = new Set(['Source Table', 'Document'])

//: Kinds that stay on screen even at zero, because their absence is a finding.
//: A product with no Entities has not been modelled; a product with no
//: Attributes has simply not needed one yet.
const ALWAYS_SHOWN = new Set(['Entity', 'Metric', 'Glossary Term', 'Business Rule'])

type TabKey = 'overview' | 'relationships' | (typeof KINDS)[number]['key']

export function OntologyBoard({
  productId,
  overview,
  onLayerLoaded,
  refreshKey,
}: {
  productId: string
  overview?: any
  /** Whether this product has an authored layer yet, reported once it is known.
   *
   *  The page above needs it to decide what the PRIMARY action is: with a
   *  vocabulary, this board is the page and building is a secondary errand;
   *  with nothing built, the board is six empty cards and the build is the only
   *  thing worth showing. That decision cannot be made before the fetch, and
   *  making it statically got it wrong for every new product. */
  onLayerLoaded?: (hasLayer: boolean) => void
  /** Bumped by the page when a build lands, to force a re-read.
   *
   *  `useApi` keys on its dependency list, and `productId` does not change when
   *  a build finishes — so without this the board kept serving the answer it
   *  fetched when the product was empty, and a completed build showed "done"
   *  above a page that still believed there was nothing to show. */
  refreshKey?: number
}) {
  const [tab, setTab] = useState<TabKey>('overview')
  const [q, setQ] = useState('')
  // PROPOSE MODE IS OFF BY DEFAULT and is a deliberate act to enter. A board
  // that is always editable invites a typo into a published definition; one
  // you have to opt into makes the edit a decision.
  const [proposing, setProposing] = useState(false)
  const [editing, setEditing] = useState<{ kind: string; existing?: any } | null>(null)

  // ONE READ, NOT SIX. The endpoint returns the product's whole overlay, so a
  // tab switch is a filter over data already in hand rather than a round trip
  // — which is what lets the count row and the tabs agree by construction
  // instead of by two requests that can disagree.
  const { data, error, loading, reload } = useApi<any>(
    () => api.productConcepts(productId, { layer: 'all' }),
    [productId, refreshKey],
  )

  const concepts: any[] = data?.concepts ?? []

  // AUTHORED, not merely present. A freshly compiled product already carries
  // its Source Tables and its Documents — 16 concepts on the reference product
  // — so "has concepts" is true the moment COMPILE finishes and says nothing
  // about whether a business layer exists. What the page needs to know is
  // whether anything was MODELLED.
  const authored = useMemo(
    () => concepts.filter((c) => !DISCOVERED_KINDS.has(c.type)).length,
    [concepts],
  )
  useEffect(() => {
    if (data) onLayerLoaded?.(authored > 0)
  }, [data, authored, onLayerLoaded])

  const byKind = useMemo(() => {
    const m = new Map<string, any[]>()
    for (const k of KINDS) m.set(k.key, [])
    for (const c of concepts) {
      const t = c.type
      if (m.has(t)) m.get(t)!.push(c)
    }
    return m
  }, [concepts])

  // Relationships are EDGES, not concepts, so they cannot be counted from the
  // list above. They come from `counts.edges` on the same response — which is
  // where they now live. This previously read `overview.progress.edges`, a
  // field NO endpoint sets, so it fell through to 0 and the card reported
  // "0 typed edges" over a product holding 421 of them. A count that defaults
  // to zero when its source is missing states a fact it has not checked.
  const edgeCount: number = data?.counts?.edges ?? 0

  const filtered = (rows: any[]) =>
    q.trim()
      ? rows.filter((r) =>
          `${r.title ?? ''} ${r.description ?? ''} ${r.path ?? ''}`
            .toLowerCase()
            .includes(q.trim().toLowerCase()),
        )
      : rows

  if (loading) return <Loading rows={6} />
  if (error) return <ErrorNote error={error} />

  return (
    <div className="space-y-4">
      <ResyncBanner productId={productId} />
      {/* ---- the shape of the vocabulary, before any of its contents ------ */}
      {/* A KIND WITH NOTHING IN IT IS NOT A FACT ABOUT THE BUSINESS. `Attribute`
          is the newest class and most builds propose none, so a permanent
          "ATTRIBUTES 0" tile read as a broken feature rather than an empty one.
          Kinds the build DISCOVERS — sources and documents — always stay: a
          product with no documents is worth saying out loud, because the person
          may have expected some. */}
      {/* SIX TILES, NAMED HERE RATHER THAN FILTERED OUT OF `KINDS`.
          The strip used to be whatever survived a filter over the kind list,
          which meant it could not show anything that is not a concept kind and
          had to show every one that is. Two consequences, both fixed here:

          RELATIONSHIPS WAS MISSING. It is the second thing anybody asks of an
          ontology and it is an EDGE, not a kind, so the old strip could never
          carry it — while a Relationships tab sat below offering 52 of them.

          TABLES AND DOCUMENTS WERE TWO TILES ANSWERING ONE QUESTION. "4" and
          "2" beside each other invite a comparison that means nothing; what a
          reader wants is how much this meaning stands on, which is 6. Both
          tabs remain, so either half is still one click away. */}
      <MetricStrip cols={6}>
        <StatTile
          icon={<Boxes size={18} />}
          label="Entities"
          value={byKind.get('Entity')?.length ?? 0}
          tone={tab === 'Entity' ? 'brand' : 'muted'}
          caption="The things this business talks about."
          onClick={() => setTab('Entity')}
        />
        <StatTile
          icon={<Link2 size={18} />}
          label="Relationships"
          value={edgeCount}
          tone={tab === 'relationships' ? 'brand' : 'muted'}
          caption="Typed statements between them."
          onClick={() => setTab('relationships')}
        />
        <StatTile
          icon={<Sigma size={18} />}
          label="Metrics"
          value={byKind.get('Metric')?.length ?? 0}
          tone={tab === 'Metric' ? 'brand' : 'muted'}
          caption="Numbers, with the contract that makes them reproducible."
          onClick={() => setTab('Metric')}
        />
        <StatTile
          icon={<BookOpen size={18} />}
          label="Glossary"
          value={byKind.get('Glossary Term')?.length ?? 0}
          tone={tab === 'Glossary Term' ? 'brand' : 'muted'}
          caption="Terms the documents define."
          onClick={() => setTab('Glossary Term')}
        />
        <StatTile
          icon={<Gavel size={18} />}
          label="Rules"
          value={byKind.get('Business Rule')?.length ?? 0}
          tone={tab === 'Business Rule' ? 'brand' : 'muted'}
          caption="Obligations the documents state."
          onClick={() => setTab('Business Rule')}
        />
        <StatTile
          icon={<Database size={18} />}
          label="Sources"
          value={
            (byKind.get('Source Table')?.length ?? 0) + (byKind.get('Document')?.length ?? 0)
          }
          tone={tab === 'Source Table' || tab === 'Document' ? 'brand' : 'muted'}
          caption="Tables and documents this meaning was read from."
          onClick={() => setTab('Source Table')}
        />
      </MetricStrip>

      {/* ---- actions, then tabs ------------------------------------------- */}
      {/* TWO ROWS, MEASURED RATHER THAN GUESSED. Seven tabs need 1396px; this
          bar has 1348 at a 1600px viewport and 1028 at 1280. Sharing one line
          with the search field and the propose button, the strip overflowed at
          every width below ~1850 and quietly clipped "Documents" — a tab that
          exists, is reachable by scrolling, and looked like it had been cut off
          by a bug. Giving the tabs the full width costs one row and removes the
          whole class of problem. */}
      <div className="rounded-2xl border border-ink-900/[0.07] bg-paper">
        <div className="flex flex-wrap items-center justify-end gap-2 px-4 py-2">
          <button
            className={cx('btn !text-[12px]', proposing ? 'btn-brand' : 'btn-light')}
            onClick={() => setProposing((v) => !v)}
          >
            <Pencil size={13} />
            {proposing ? 'Done proposing' : 'Propose ontology'}
          </button>
          <label className="relative">
            <Search
              size={14}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-400"
            />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search this ontology…"
              className="w-64 rounded-lg border border-ink-900/[0.12] bg-white py-1.5 pl-8 pr-3 text-[12.5px] outline-none transition focus:border-pwc-logo-bright/60"
            />
          </label>
        </div>
        <nav className="tabstrip border-t border-ink-900/[0.06] px-4 pb-1 pt-1">
          <button
            onClick={() => setTab('overview')}
            className={cx('subtab', tab === 'overview' && 'subtab-active')}
          >
            <Link2 size={14} strokeWidth={2} />
            Overview
          </button>
          {KINDS.filter(
            (k) =>
              DISCOVERED_KINDS.has(k.key) ||
              ALWAYS_SHOWN.has(k.key) ||
              (byKind.get(k.key)?.length ?? 0) > 0,
          ).map((k) => (
            <Fragment key={k.key}>
              <button
                onClick={() => setTab(k.key)}
                className={cx('subtab', tab === k.key && 'subtab-active')}
              >
                <k.icon size={14} strokeWidth={2} />
                {k.label}
                <span className="ml-0.5 rounded-full bg-ink-900/[0.06] px-1.5 py-px font-mono text-[10px] text-ink-600">
                  {byKind.get(k.key)?.length ?? 0}
                </span>
              </button>
              {/* Straight after Entities, because a relationship is read as
                  "this entity, to that one" — putting it at the end of the row
                  separates it from the only tab that makes it legible. */}
              {k.key === 'Entity' && (
                <button
                  onClick={() => setTab('relationships')}
                  className={cx('subtab', tab === 'relationships' && 'subtab-active')}
                >
                  <Link2 size={14} strokeWidth={2} />
                  Relationships
                  <span className="ml-0.5 rounded-full bg-ink-900/[0.06] px-1.5 py-px font-mono text-[10px] text-ink-600">
                    {edgeCount}
                  </span>
                </button>
              )}
            </Fragment>
          ))}
        </nav>
      </div>

      {tab === 'overview' ? (
        <Overview
          byKind={byKind}
          edgeCount={edgeCount}
          productId={productId}
          onOpen={setTab}
        />
      ) : tab === 'relationships' ? (
        <RelationshipList
          productId={productId}
          q={q}
          total={edgeCount}
          proposing={proposing}
          onChanged={reload}
        />
      ) : (
        <ConceptList
          kind={KINDS.find((k) => k.key === tab)!}
          rows={filtered(byKind.get(tab) ?? [])}
          total={byKind.get(tab)?.length ?? 0}
          proposing={proposing}
          productId={productId}
          onEdit={(existing) => setEditing({ kind: tab as string, existing })}
          onNew={() => setEditing({ kind: tab as string })}
          onChanged={reload}
        />
      )}

      {editing && (
        <ConceptEditor
          productId={productId}
          kind={editing.kind}
          existing={editing.existing}
          onClose={() => setEditing(null)}
          onSaved={reload}
        />
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
/** The landing tab: a sample of each kind, so the page answers before it lists. */
function Overview({
  byKind,
  edgeCount,
  productId,
  onOpen,
}: {
  byKind: Map<string, any[]>
  edgeCount: number
  productId: string
  onOpen: (k: TabKey) => void
}) {
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      {/* ATTRIBUTES IS NOT ON THE OVERVIEW. Nothing in this product authors one
          — the synthesis passes propose entities, relationships, metrics,
          glossary and rules, and none of them emits an Attribute — so the card
          was a permanent "No attributes yet." occupying half a row above the
          Glossary. The kind is still in `KINDS`, so its tab and its editor are
          untouched and the card returns the day something fills it. */}
      {KINDS.filter((k) => k.key !== 'Attribute').map((k) => {
        const rows = byKind.get(k.key) ?? []
        return (
          /* `tone="brand"` TINTS THE ICON WELL. Every card on this page was a
             grey glyph in a grey well under a grey header strip, six times over
             — a page of identical rectangles where nothing said which kind you
             were looking at until you read the word. The icon is the one thing
             that distinguishes them, so it is the one thing given colour.
             THE COUNT IS ALWAYS SHOWN. It used to appear only as "View all N"
             once a kind had more than five, so the cards that mattered least
             were the only ones carrying a number, and a card with four rows
             gave no total at all. */
          <Section
            key={k.key}
            title={k.label}
            icon={<k.icon size={15} />}
            tone="brand"
            sub={k.blurb}
            bodyClass="p-0"
            right={
              <div className="flex items-center gap-2">
                <Chip variant="light">{rows.length}</Chip>
                {rows.length > 5 && (
                  <button
                    className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                    onClick={() => onOpen(k.key)}
                  >
                    View all
                  </button>
                )}
              </div>
            }
          >
            {rows.length === 0 ? (
              <Empty title={`No ${k.label.toLowerCase()} yet.`} />
            ) : (
              <ul className="divide-y divide-ink-900/[0.05]">
                {rows.slice(0, 5).map((c) => (
                  <li key={c.id ?? c.path} className="px-4 py-2.5">
                    <div className="flex items-baseline gap-2">
                      <span className="truncate text-[13px] font-semibold text-ink-900">
                        {c.title ?? c.path}
                      </span>
                      {c.layer === 'product' && <Chip variant="light">own</Chip>}
                    </div>
                    {c.description && (
                      <p className="mt-0.5 line-clamp-1 text-[12px] text-ink-600">
                        {c.description}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </Section>
        )
      })}

      {/* A COUNT WAS NOT AN ANSWER. This card used to render "421 typed edges"
          and nothing else, which tells somebody the wiring exists without
          letting them read a single thing it says. The five statements below
          are what the other cards give for their own kind: a sample you can
          judge, and a way to see the rest. */}
      {/* FULL WIDTH, unlike the six concept cards. A concept row is a title
          and a line of description; a relationship row is two titles AND the
          verb between them, so at half width every one of the three truncated
          — "Absence during perfor…" → "grounded_in" → "Leave_and_Absence_P…"
          is not a statement anybody can read. It is also the last card, so the
          column beside it was empty anyway. */}
      <div className="xl:col-span-2">
        <RelationshipDefinitions
          productId={productId}
          total={edgeCount}
          onViewAll={() => onOpen('relationships')}
        />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
/** One kind, as a table. The thing the stack of cards was not. */
function ConceptList({
  kind,
  rows,
  total,
  proposing,
  productId,
  onEdit,
  onNew,
  onChanged,
}: {
  kind: (typeof KINDS)[number]
  rows: any[]
  total: number
  proposing: boolean
  productId: string
  onEdit: (c: any) => void
  onNew: () => void
  onChanged: () => void
}) {
  // Only the authored kinds get controls. Source Tables and Documents are
  // discovered, and offering an Add on them would promise something the
  // server refuses -- a button that fails is worse than one that is absent.
  const editable = proposing && EDITABLE_KINDS.includes(kind.key)
  return (
    <Section
      title={kind.label}
      icon={<kind.icon size={15} />}
      sub={kind.blurb}
      bodyClass="p-0"
      right={
        <div className="flex items-center gap-2">
          {rows.length !== total && (
            <Chip variant="light">
              {rows.length} of {total}
            </Chip>
          )}
          {editable && (
            <button className="btn btn-brand !px-2.5 !py-1 !text-[11.5px]" onClick={onNew}>
              {/* `kind.key`, NOT a de-pluralised label: stripping the "s"
                  off "Entities" produced "New Entitie". The key is also the
                  node type the server stores, so the button names the thing
                  it is about to create. */}
              <Plus size={12} /> New {kind.key}
            </button>
          )}
        </div>
      }
    >
      {rows.length === 0 ? (
        <Empty title="Nothing matches that search." />
      ) : (
        <table className="tbl">
          <thead>
            <tr>
              <th>Name</th>
              <th>Description</th>
              <th className="!text-right">Layer</th>
              <th className="!text-right">Lifecycle</th>
              {editable && <th className="!text-right">Edit</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <tr key={c.id ?? c.path}>
                <td className="max-w-[18rem]">
                  <div className="truncate text-[13px] font-semibold text-ink-900">
                    {c.title ?? c.path}
                  </div>
                  {c.path && (
                    <div className="truncate font-mono text-[10.5px] text-ink-400">{c.path}</div>
                  )}
                </td>
                <td className="max-w-[34rem]">
                  <span className="line-clamp-2 text-[12.5px] text-ink-600">
                    {c.description ?? '—'}
                  </span>
                </td>
                <td className="!text-right">
                  {c.layer ? <Chip variant="light">{c.layer}</Chip> : '—'}
                </td>
                <td className="!text-right">
                  {c.lifecycle ? (
                    <Badge tone={c.lifecycle === 'draft' ? 'warn' : 'muted'}>{c.lifecycle}</Badge>
                  ) : (
                    '—'
                  )}
                </td>
                {editable && (
                  <td className="!text-right">
                    <RowActions
                      productId={productId}
                      concept={c}
                      onEdit={() => onEdit(c)}
                      onChanged={onChanged}
                    />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Section>
  )
}

// ---------------------------------------------------------------------------
/**
 * The re-sync prompt.
 *
 * Shown only when something has actually moved since the last build, and it
 * says WHAT moved rather than "changes detected" — a banner that cannot tell
 * you what it noticed is a banner people learn to dismiss.
 *
 * `stale_vectors` is called out separately because it is the one that changes
 * an ANSWER: a concept whose text moved but whose vector did not is retrieved
 * by wording nobody wrote any more. The other counts are bookkeeping by
 * comparison.
 */
function ResyncBanner({ productId }: { productId: string }) {
  const { data, reload } = useApi<any>(() => api.ontologySyncStatus(productId), [productId])
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<any>(null)
  const [err, setErr] = useState<any>(null)

  if (!data?.stale && !result) return null

  const stale = data?.stale_vectors ?? 0
  const changed = data?.changed ?? 0
  const edges = data?.edges_changed ?? 0

  async function run() {
    setBusy(true)
    setErr(null)
    try {
      setResult(await api.ontologyResync(productId))
      reload?.()
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded-2xl border border-warn/30 bg-warn/[0.06] px-4 py-3">
      {err && <ErrorNote error={err} />}
      <div className="flex flex-wrap items-center gap-3">
        <RefreshCw size={15} className="shrink-0 text-ink-700" />
        <div className="min-w-0 flex-1 text-[12.5px] leading-relaxed text-ink-700">
          {result ? (
            result.ran ? (
              <>
                <strong className="text-ink-900">Re-synced.</strong>{' '}
                {result.stages
                  ?.map((s: any) => `${s.stage}: ${s.detail}`)
                  .join(' · ')}
              </>
            ) : (
              <>
                <strong className="text-ink-900">Nothing to do.</strong> {result.why}
              </>
            )
          ) : (
            <>
              <strong className="text-ink-900">This product's meaning has moved.</strong>{' '}
              {stale > 0 && (
                <>
                  {stale} concept{stale === 1 ? '' : 's'} would be retrieved by text they no
                  longer say.{' '}
                </>
              )}
              {changed > 0 && <>{changed} edited since the last build. </>}
              {edges > 0 && <>{edges} relationship{edges === 1 ? '' : 's'} changed. </>}
              Re-sync updates only what moved — it reads no source and re-runs no extraction.
            </>
          )}
        </div>
        {!result && (
          <button className="btn btn-brand !text-[12px]" disabled={busy} onClick={run}>
            {busy ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            {busy ? 'Re-syncing…' : 'Re-sync this product'}
          </button>
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
/** Which kinds a person may author. Mirrors `EDITABLE_KINDS` on the server.
 *
 *  Source Table and Document are absent from BOTH lists on purpose: they are
 *  discovered, so a hand-authored one would claim a physical origin it does
 *  not have and the next discovery would duplicate or contradict it. The
 *  server refuses them; this list is why the button never offers them. */
const EDITABLE_KINDS = ['Entity', 'Metric', 'Glossary Term', 'Business Rule', 'Attribute']

/**
 * The editor drawer.
 *
 * Deliberately small: a path, a title, a description and a body. Everything
 * else a concept carries — sensitivity, ownership, certification — is a
 * STEWARDSHIP decision with its own surface and its own approval, and putting
 * them in a quick-edit form is how a definition gets published at the wrong
 * sensitivity by someone who was fixing a typo.
 */
function ConceptEditor({
  productId,
  kind,
  existing,
  onClose,
  onSaved,
}: {
  productId: string
  kind: string
  existing?: any
  onClose: () => void
  onSaved: () => void
}) {
  const [path, setPath] = useState(existing?.path ?? '')
  const [title, setTitle] = useState(existing?.title ?? '')
  const [description, setDescription] = useState(existing?.description ?? '')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<any>(null)

  async function save() {
    setBusy(true)
    setErr(null)
    try {
      await api.upsertProductConcept(productId, {
        path: path.trim(),
        node_type: kind,
        title: title.trim() || undefined,
        description: description.trim() || undefined,
      })
      onSaved()
      onClose()
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  // PORTALLED TO `document.body`, and it has to be.
  //
  // `position: fixed` resolves against the VIEWPORT only while no ancestor
  // establishes a containing block. This page's wrapper carries
  // `animate-fade-up`, whose keyframes leave a `transform` on the element --
  // an IDENTITY matrix, which changes nothing visually and changes everything
  // here. The scrim then sized itself to that wrapper (3916px tall) and the
  // dialog centred inside it, 1782px below the fold: the page dimmed, and the
  // form was somewhere nobody would scroll to. Nothing errored.
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-6">
      <div className="w-full max-w-lg rounded-2xl border border-ink-900/[0.08] bg-white p-5 shadow-[0_24px_60px_-24px_rgba(16,18,22,0.4)]">
        <h3 className="heading-intro">
          {existing ? 'Edit' : 'New'} {kind}
        </h3>
        {err && <div className="mt-3"><ErrorNote error={err} /></div>}
        <div className="mt-4 space-y-3">
          <Field label="Path" hint="The identity. Changing it creates a new concept.">
            <input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              disabled={!!existing}
              placeholder="entities/employee"
              className="w-full rounded-lg border border-ink-900/[0.14] px-3 py-2 font-mono text-[12px] outline-none focus:border-pwc-logo-bright/60 disabled:bg-ink-900/[0.03]"
            />
          </Field>
          <Field label="Title">
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="w-full rounded-lg border border-ink-900/[0.14] px-3 py-2 text-[13px] outline-none focus:border-pwc-logo-bright/60"
            />
          </Field>
          <Field label="Description" hint="What retrieval will match on.">
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={4}
              className="w-full rounded-lg border border-ink-900/[0.14] px-3 py-2 text-[13px] outline-none focus:border-pwc-logo-bright/60"
            />
          </Field>
        </div>
        <div className="mt-5 flex items-center justify-end gap-2">
          <button className="btn btn-light !text-[12px]" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            className="btn btn-brand !text-[12px]"
            onClick={save}
            disabled={busy || !path.trim()}
          >
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
            {busy ? 'Saving…' : 'Save as draft'}
          </button>
        </div>
        {/* Said here rather than discovered later: the edit lands, and the
            product keeps serving the old meaning until a re-sync runs. */}
        <p className="mt-3 text-[11.5px] leading-relaxed text-ink-500">
          Saves as a <strong className="text-ink-700">draft</strong>. Retrieval keeps using the
          current text until you re-sync — the banner at the top will say so.
        </p>
      </div>
    </div>,
    document.body,
  )
}

function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <label className="block">
      <span className="mb-1 block text-[11px] font-semibold uppercase tracking-wide text-ink-500">
        {label}
      </span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-ink-400">{hint}</span>}
    </label>
  )
}

// ---------------------------------------------------------------------------
/** Edit and retire, per row.
 *
 *  Retire asks first and says what it means. There is no undo button here
 *  because there is no delete underneath — the row survives and its lifecycle
 *  moves — but "retire" reads like "remove" to most people, so the
 *  confirmation is where that difference gets stated.
 */
function RowActions({
  productId,
  concept,
  onEdit,
  onChanged,
}: {
  productId: string
  concept: any
  onEdit: () => void
  onChanged: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)

  async function retire() {
    setBusy(true)
    try {
      await api.retireProductConcept(productId, concept.id)
      onChanged()
    } finally {
      setBusy(false)
      setConfirming(false)
    }
  }

  if (confirming) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span className="text-[11px] text-ink-600">Retire?</span>
        <button className="btn btn-light !px-2 !py-0.5 !text-[11px]" onClick={() => setConfirming(false)}>
          No
        </button>
        <button className="btn btn-brand !px-2 !py-0.5 !text-[11px]" disabled={busy} onClick={retire}>
          {busy ? <Loader2 size={11} className="animate-spin" /> : 'Yes'}
        </button>
      </span>
    )
  }

  return (
    <span className="inline-flex items-center gap-1">
      <button
        className="rounded-md p-1 text-ink-500 transition hover:bg-ink-900/[0.05] hover:text-ink-900"
        title="Edit"
        onClick={onEdit}
      >
        <Pencil size={13} />
      </button>
      <button
        className="rounded-md p-1 text-ink-500 transition hover:bg-ink-900/[0.05] hover:text-danger"
        title="Retire — the row survives, its lifecycle moves"
        onClick={() => setConfirming(true)}
      >
        <Trash2 size={13} />
      </button>
    </span>
  )
}

// ---------------------------------------------------------------------------
/** The icon for a node type, reusing the tab's own so a subject reads the same
 *  wherever it appears. An unknown type gets the neutral one rather than
 *  nothing — a missing glyph shifts the row and looks like a rendering fault. */
function TypeIcon({ type, size = 14 }: { type?: string; size?: number }) {
  const Icon = KINDS.find((k) => k.key === type)?.icon ?? Link2
  return <Icon size={size} strokeWidth={2} className="shrink-0 text-ink-400" />
}

/** One statement: subject, predicate, object.
 *
 *  The PREDICATE is the only tinted thing in the row. It is the part that
 *  carries the meaning — "Employee → Department" says nothing until you know
 *  whether it is `assigned_to` or `manages` — and it is also the part a reader
 *  scans down the column to group by. Tinting the subjects instead would colour
 *  the half that is already legible.
 */
//: THREE ALIGNED COLUMNS, not a flex row. Laid out with `flex-1` the predicate
//: floated to wherever the subject's title ended, so the middle column — the
//: one a reader scans DOWN to group statements by verb — landed in a different
//: place on every row. A fixed track puts every predicate under the last.
const REL_GRID = 'grid grid-cols-[minmax(0,1fr)_14px_186px_14px_minmax(0,1fr)] items-center gap-2'
//: The same tracks plus a column for the retire control. WRITTEN OUT IN FULL,
//: not derived from the line above with `.replace()`.
//:
//: Tailwind emits CSS for the class strings it can SEE in the source. A class
//: name assembled at runtime is one it never scanned, so no rule is generated,
//: `grid-cols-[…]` resolves to nothing, and the row collapses to a vertical
//: stack — subject, predicate and object each on their own line. It looked like
//: a layout bug and was a build-time one, and the duplication here is the price
//: of the scanner being able to read it.
const REL_GRID_EDIT =
  'grid grid-cols-[minmax(0,1fr)_14px_186px_14px_minmax(0,1fr)_28px] items-center gap-2'

function RelationshipRow({
  r,
  editable = false,
  productId,
  onChanged,
}: {
  r: any
  editable?: boolean
  productId?: string
  onChanged?: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)

  async function retire() {
    if (!productId) return
    setBusy(true)
    try {
      await api.retireProductRelationship(productId, {
        subject_path: r.subject?.path,
        verb: r.predicate?.key,
        object_path: r.object?.path,
      })
      onChanged?.()
    } finally {
      setBusy(false)
      setConfirming(false)
    }
  }

  return (
    <li className={cx(editable ? REL_GRID_EDIT : REL_GRID, 'px-4 py-2.5 text-[13px]')}>
      <span className="flex min-w-0 items-center gap-2">
        <TypeIcon type={r.subject?.type} />
        <span className="truncate font-semibold text-ink-900" title={r.subject?.path}>
          {r.subject?.title ?? r.subject?.path}
        </span>
      </span>
      <ArrowRight size={13} className="text-ink-300" />
      <span
        className="w-fit max-w-full truncate rounded-md bg-pwc-logo-bright/[0.10] px-2 py-0.5 font-mono text-[11.5px] text-pwc-logo-bright"
        title={r.predicate?.inverse ? `inverse: ${r.predicate.inverse}` : undefined}
      >
        {r.predicate?.key}
      </span>
      <ArrowRight size={13} className="text-ink-300" />
      <span className="flex min-w-0 items-center gap-2">
        <TypeIcon type={r.object?.type} />
        <span className="truncate text-ink-800" title={r.object?.path}>
          {r.object?.title ?? r.object?.path}
        </span>
      </span>
      {editable && (
        <span className="justify-self-end">
          {confirming ? (
            <button
              className="rounded-md px-1.5 py-0.5 text-[10.5px] font-semibold uppercase tracking-wide text-danger transition hover:bg-danger/[0.08]"
              disabled={busy}
              onClick={retire}
            >
              {busy ? <Loader2 size={11} className="animate-spin" /> : 'Sure?'}
            </button>
          ) : (
            <button
              className="rounded-md p-1 text-ink-400 transition hover:bg-ink-900/[0.05] hover:text-danger"
              title="Retire this relationship — the row survives, its validity ends"
              onClick={() => setConfirming(true)}
            >
              <Minus size={13} />
            </button>
          )}
        </span>
      )}
    </li>
  )
}

/** The column headers. Named because "Absence rate → sliced_by → Department"
 *  is only obviously a subject-predicate-object triple to somebody who already
 *  knows that is what they are looking at. */
function RelationshipHeader({ editable = false }: { editable?: boolean }) {
  return (
    <div
      className={cx(
        editable ? REL_GRID_EDIT : REL_GRID,
        'border-b border-ink-900/[0.06] px-4 py-2 text-[10.5px] font-semibold uppercase tracking-wide text-ink-500',
      )}
    >
      <span>Subject</span>
      <span />
      <span>Predicate</span>
      <span />
      <span>Object</span>
      {editable && <span />}
    </div>
  )
}

// ---------------------------------------------------------------------------
/** The Overview card: five statements, and the way to the rest. */
function RelationshipDefinitions({
  productId,
  total,
  onViewAll,
}: {
  productId: string
  total: number
  onViewAll: () => void
}) {
  // Five, not the whole set. This card sits beside six others on the landing
  // tab; fetching 405 rows to render five of them would make the slowest thing
  // on the page the one that shows the least.
  const { data, error, loading } = useApi<any>(
    () => api.productRelationships(productId, { limit: 5 }),
    [productId],
  )
  const rows: any[] = data?.relationships ?? []

  return (
    <Section
      title="Relationship Definitions"
      icon={<Link2 size={15} />}
      sub="What this product says connects to what."
      bodyClass="p-0"
      right={
        total > rows.length ? (
          <button className="btn btn-light !px-2.5 !py-1 !text-[11.5px]" onClick={onViewAll}>
            View all {total}
          </button>
        ) : undefined
      }
    >
      {loading && <Loading rows={4} />}
      {error && <div className="p-5"><ErrorNote error={error} /></div>}
      {data && rows.length === 0 && (
        <Empty
          icon={<Link2 size={19} />}
          title="No typed relationships yet."
          detail="They are written by the build, from what the sources and documents state."
        />
      )}
      {rows.length > 0 && (
        <>
          <RelationshipHeader />
          <ul className="divide-y divide-ink-900/[0.05]">
            {rows.map((r, i) => (
              <RelationshipRow
                key={`${r.subject?.path}-${r.predicate?.key}-${r.object?.path}-${i}`}
                r={r}
              />
            ))}
          </ul>
        </>
      )}

    </Section>
  )
}

// ---------------------------------------------------------------------------
/** The Relationships tab: the whole set, searchable.
 *
 *  SEARCH IS SERVER-SIDE here, unlike the concept tabs. Those filter a list the
 *  board already holds — one read serves every tab — but relationships are not
 *  in that payload and there can be thousands of them. Filtering in the browser
 *  would mean fetching all of them to show twelve.
 */
function RelationshipList({
  productId,
  q,
  total,
  proposing,
  onChanged,
}: {
  productId: string
  q: string
  total: number
  proposing: boolean
  onChanged: () => void
}) {
  const [adding, setAdding] = useState(false)
  const query = q.trim()
  // BUSINESS BY DEFAULT. Lineage is 71% of the rows and answers a different
  // question — "where did this come from" rather than "what does this mean" —
  // so it is a deliberate switch rather than the thing you land on.
  const [layer, setLayer] = useState<'business' | 'lineage' | 'all'>('business')
  // FILTER BY THE KIND OF THING ON EACH END. 318 rows is a list nobody reads;
  // "what do my Entities say about each other" is a question with an answer.
  // Filtered in the browser rather than at the server because the rows are
  // already here — a round trip to hide rows already on screen is latency for
  // nothing, and the count beside the filter has to agree with them.
  const [subjectKind, setSubjectKind] = useState<string>('')
  const [objectKind, setObjectKind] = useState<string>('')
  const { data, error, loading } = useApi<any>(
    () => api.productRelationships(productId, { layer, ...(query ? { q: query } : {}) }),
    [productId, query, layer],
  )
  const all: any[] = data?.relationships ?? []
  const rows = useMemo(
    () =>
      all.filter(
        (r) =>
          (!subjectKind || r.subject?.type === subjectKind) &&
          (!objectKind || r.object?.type === objectKind),
      ),
    [all, subjectKind, objectKind],
  )
  //: Only the kinds PRESENT in what came back. Offering a filter that returns
  //: nothing is worse than not offering it — the reader cannot tell an empty
  //: result from a broken one.
  const subjectKinds = useMemo(
    () => Array.from(new Set(all.map((r) => r.subject?.type).filter(Boolean))).sort(),
    [all],
  )
  const objectKinds = useMemo(
    () => Array.from(new Set(all.map((r) => r.object?.type).filter(Boolean))).sort(),
    [all],
  )

  return (
    <Section
      title="Relationship Definitions"
      icon={<Link2 size={15} />}
      sub={
        layer === 'lineage'
          ? 'Where each concept was read out of — the mapping layer, not the meaning.'
          : layer === 'all'
            ? 'Every edge, meaning and lineage together.'
            : 'Subject, predicate, object — one row per statement this product makes.'
      }
      bodyClass="p-0"
      right={
        <div className="flex flex-wrap items-center gap-2">
          <KindFilter
            label="Subject"
            value={subjectKind}
            options={subjectKinds}
            onChange={setSubjectKind}
          />
          <KindFilter
            label="Object"
            value={objectKind}
            options={objectKinds}
            onChange={setObjectKind}
          />
          {proposing && (
            <button
              className="btn btn-brand !px-2.5 !py-1 !text-[11.5px]"
              onClick={() => setAdding(true)}
            >
              <Plus size={12} /> New relationship
            </button>
          )}
          <Segmented
            value={layer}
            onChange={setLayer}
            size="sm"
            ariaLabel="Which relationships to show" 
            options={[
              { value: 'business', label: 'Meaning' },
              { value: 'lineage', label: 'Lineage' },
              { value: 'all', label: 'All' },
            ]}
          />
          {/* BOTH numbers when they differ. "405 relationships" over a list of
              12 is the reading somebody takes away from a search that matched
              12. `total` now comes from the response so it tracks the layer. */}
          {data && (
            <Chip variant="light">
              {rows.length === data.total
                ? `${data.total}`
                : `${rows.length} of ${data.total}`}
            </Chip>
          )}
        </div>
      }
    >
      {loading && <Loading rows={8} />}
      {error && <div className="p-5"><ErrorNote error={error} /></div>}
      {data && rows.length === 0 && (
        <Empty
          icon={<Link2 size={19} />}
          title={query ? `Nothing matches “${query}”.` : 'No typed relationships yet.'}
        />
      )}
      {rows.length > 0 && (
        <>
          <RelationshipHeader editable={proposing} />
          <ul className="divide-y divide-ink-900/[0.05]">
            {rows.map((r, i) => (
              <RelationshipRow
                key={`${r.subject?.path}-${r.predicate?.key}-${r.object?.path}-${i}`}
                r={r}
                editable={proposing}
                productId={productId}
                onChanged={onChanged}
              />
            ))}
          </ul>
        </>
      )}

      {adding && (
        <RelationshipEditor
          productId={productId}
          onClose={() => setAdding(false)}
          onSaved={onChanged}
        />
      )}
    </Section>
  )
}

// ---------------------------------------------------------------------------
/** Filter the relationship list by the node type on one end.
 *
 *  A plain `<select>`, not a segmented control: the option list is whatever
 *  kinds are present, which is six or seven on a built product and one on a new
 *  one. A control whose width depends on the data is a control that reflows the
 *  toolbar every time the data changes.
 */
function KindFilter({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string
  options: string[]
  onChange: (v: string) => void
}) {
  if (options.length < 2) return null
  return (
    <label className="inline-flex items-center gap-1.5 text-[11.5px] text-ink-500">
      <span className="uppercase tracking-wide">{label}</span>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className={cx(
          'rounded-md border bg-white py-1 pl-2 pr-6 text-[12px] text-ink-800 outline-none transition',
          value
            ? 'border-pwc-logo-bright/60 text-ink-900'
            : 'border-ink-900/[0.12] hover:border-ink-900/[0.2]',
        )}
      >
        <option value="">Any</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    </label>
  )
}

// ---------------------------------------------------------------------------
/** State a relationship by hand.
 *
 *  Three fields and no free text for the verb's meaning, because the verb is
 *  the one part that is not this product's to invent: the registry decides what
 *  a relationship may say, and a new verb is proposed by a build and approved
 *  once. Offering a text box here would let one edit widen the organisation's
 *  type system with nothing reviewing it.
 */
function RelationshipEditor({
  productId,
  onClose,
  onSaved,
}: {
  productId: string
  onClose: () => void
  onSaved: () => void
}) {
  const [subject, setSubject] = useState('')
  const [verb, setVerb] = useState('')
  const [object, setObject] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<any>(null)

  // The concepts of this product, so the ends are CHOSEN rather than typed. A
  // typed path that does not exist is refused by the server, which is correct
  // and a poor way to find out.
  const { data: concepts } = useApi<any>(
    () => api.productConcepts(productId, { layer: 'all' }),
    [productId],
  )
  const { data: verbs } = useApi<any>(
    () => api.productRelationships(productId, { layer: 'all' }),
    [productId],
  )

  const options: any[] = useMemo(
    () =>
      (concepts?.concepts ?? [])
        .filter((c: any) => !DISCOVERED_KINDS.has(c.type))
        .sort((a: any, b: any) => String(a.title).localeCompare(String(b.title))),
    [concepts],
  )
  //: Verbs already in use on THIS product. Not the whole registry: an org-wide
  //: list is where another product's vocabulary leaks into this one, and that
  //: is the loop the build's own verb scoping exists to close.
  const verbOptions: string[] = useMemo(
    () =>
      Array.from(
        new Set((verbs?.relationships ?? []).map((r: any) => r.predicate?.key).filter(Boolean)),
      ).sort() as string[],
    [verbs],
  )

  async function save() {
    setBusy(true)
    setErr(null)
    try {
      await api.upsertProductRelationship(productId, {
        subject_path: subject,
        verb,
        object_path: object,
      })
      onSaved()
      onClose()
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/30 p-6">
      <div className="w-full max-w-lg rounded-2xl border border-ink-900/[0.08] bg-white p-5 shadow-[0_24px_60px_-24px_rgba(16,18,22,0.4)]">
        <h3 className="heading-intro">New relationship</h3>
        {err && <div className="mt-3"><ErrorNote error={err} /></div>}
        <div className="mt-4 space-y-3">
          <Field label="Subject" hint="The thing doing the verb.">
            <ConceptSelect value={subject} onChange={setSubject} options={options} />
          </Field>
          <Field label="Predicate" hint="A verb this product already uses.">
            <select
              value={verb}
              onChange={(e) => setVerb(e.target.value)}
              className="w-full rounded-lg border border-ink-900/[0.12] bg-white px-2.5 py-1.5 font-mono text-[12.5px] outline-none transition focus:border-pwc-logo-bright/60"
            >
              <option value="">Choose a verb…</option>
              {verbOptions.map((v) => (
                <option key={v} value={v}>{v}</option>
              ))}
            </select>
          </Field>
          <Field label="Object" hint="The thing the verb is done to.">
            <ConceptSelect value={object} onChange={setObject} options={options} />
          </Field>
        </div>
        <div className="mt-5 flex items-center justify-end gap-2">
          <button className="btn btn-light" onClick={onClose}>Cancel</button>
          <button
            className="btn btn-brand"
            disabled={busy || !subject || !verb || !object || subject === object}
            onClick={save}
          >
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
            Add relationship
          </button>
        </div>
        <p className="mt-3 text-[11.5px] leading-relaxed text-ink-500">
          Retrieval keeps using the current model until you re-sync — the banner
          at the top will say so.
        </p>
      </div>
    </div>,
    document.body,
  )
}

/** A concept picker that shows what KIND each option is, because two concepts
 *  can share a title and only their kind tells them apart on sight. */
function ConceptSelect({
  value,
  onChange,
  options,
}: {
  value: string
  onChange: (v: string) => void
  options: any[]
}) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-lg border border-ink-900/[0.12] bg-white px-2.5 py-1.5 text-[13px] outline-none transition focus:border-pwc-logo-bright/60"
    >
      <option value="">Choose a concept…</option>
      {options.map((c) => (
        <option key={c.path} value={c.path}>
          {c.title} · {c.type}
        </option>
      ))}
    </select>
  )
}
