import { useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import {
  ArrowDownToLine,
  CheckCircle2,
  BookOpen,
  FileUp,
  GitFork,
  Layers,
  Loader2,
  Map,
  Pencil,
  Plus,
  Search,
  ShieldCheck,
  Share2,
  FolderTree,
} from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import {
  Badge,
  Chip,
  cx,
  Empty,
  ErrorNote,
  Gate,
  Loading,
  Section,
  Segmented,
} from '../../components/ui'
import { ConceptDrawer } from '../lake/TabGraph'
import { ProductGraph } from './ProductGraph'
import { OkfRepository } from '../lake/OkfRepository'
import { ConceptEditor } from '../atlas/ConceptEditor'
import { NewConcept } from '../atlas/NewConcept'
import { DraftFromDocuments } from '../atlas/DraftFromDocuments'

/**
 * The **product's** Atlas — a resolved overlay, not a second copy.
 *
 * A read walks both layers and keeps the product's row when both define the
 * same path; the lake's row is untouched and still serves every other product.
 * That is what makes *"attrition excludes interns, but only for the Workforce
 * Planning product"* a governed, cited, versioned divergence rather than a
 * duplicated lake.
 *
 * Two design consequences, both load-bearing:
 *
 * 1. **Layer is shown on every row, never inferred.** A steward who cannot see
 *    that a definition is inherited will edit it believing the blast radius is
 *    one product, when it is all of them.
 * 2. **Forking is explicit and one-directional.** There is no "edit inherited"
 *    that silently copies — you fork, and then you own it, including the
 *    maintenance. The lake keeps its own definition and every other product
 *    still resolves it.
 */
export function ProductAtlas() {
  const { productId, lakeId, overview, reload: reloadOverview } = useOutletContext<any>()
  // WHO IS LOOKING, carried down to the repository. Read-only is enforced by a
  // `<fieldset disabled>` around the whole product, and `Segmented` renders
  // spans on purpose so a disabled fieldset cannot take a VIEW switcher away —
  // walking somebody else's product is the point of the read-only review. But
  // Read/Edit/Source is not only a view switcher, so it needs telling.
  const canEdit = overview?.can_edit !== false
  // The repository opens first here for the same reason it does at the lake:
  // a compile produces an OKF bundle, and the first thing a reviewer should
  // see is the bundle. This was added to the lake Atlas and not to this one,
  // so a product owner still landed on the card list the repository replaced.
  // Four READING faces. The decision faces -- Proposals,
  // Assists -- are gone: they asked the same person to settle the same body of
  // work three times, one row at a time, after they had already answered the
  // questions that mattered at Compose. What is left is a repository to read
  // and ONE decision, on the bar above.
  const [face, setFace] = useState<
    // `conflicts` removed with the tab: identity questions no longer gate a
    // build, so a queue here would list settled decisions and offer to take
    // them again. The one approval is at the product, in My work.
    'repository' | 'workbench' | 'glossary' | 'graph'
  >('repository')

  // CONFLICTS IS BACK, AND ONLY WHEN IT HAS WORK.
  //
  // The three decision faces were removed because they asked the same person to
  // settle the same body of work three times, after they had already answered
  // the questions that mattered at Compose. That reasoning holds for a build
  // somebody is standing in front of.
  //
  // It does not hold for a Pulse refresh. A scheduled rebuild raises identity
  // questions with nobody at Compose — there is no dialog open and no one to
  // ask — so the run stops and says "settle them in Atlas". Until now Atlas had
  // nowhere to settle them: the queue is rendered at the LAKE and without a
  // product id, and these proposals carry one, so they were invisible on every
  const [layer, setLayer] = useState<'all' | 'own' | 'inherited'>('all')
  const [q, setQ] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  // The file route into this layer: read the documents rather than type forms.
  const [drafting, setDrafting] = useState(false)
  const [forking, setForking] = useState<string | null>(null)
  const [forkError, setForkError] = useState<HelixError | null>(null)
  const [reviewing, setReviewing] = useState<string | null>(null)
  //: Per-concept refusal text, shown in place. The server's reason for refusing
  //: a review is the most useful sentence on this screen and belongs next to
  //: the row it refused, not in a toast that vanishes.
  const [reviewNote, setReviewNote] = useState<Record<string, string>>({})

  const { data, error, loading, reload } = useApi<any>(
    () => api.productConcepts(productId, { q: q || undefined, layer: layer === 'all' ? undefined : layer }),
    [productId, q, layer],
  )

  const concepts: any[] = data?.concepts ?? []
  const counts = data?.counts ?? {}

  /**
   * Record that a second person has read one concept.
   *
   * **One row at a time, and no select-all.** Everywhere else this product
   * hands you a pack and asks what is wrong; here the act IS the reading, and
   * a control that made it effortless to claim four hundred concepts read
   * would make the record worthless.
   *
   * `POST /lakes/{id}/concepts:verify` matches on `lake_id` alone and has
   * always accepted product-scoped concepts. It appends to the OKF `verified`
   * list, which is what `trust.trust_tier` reads — so this is the only way a
   * concept ever reports `human-reviewed`.
   */
  async function markReviewed(conceptId: string) {
    setReviewing(conceptId)
    setReviewNote((n) => ({ ...n, [conceptId]: '' }))
    try {
      const r: any = await api.verifyInLake(lakeId, { concept_ids: [conceptId] })
      const refused = (r.refused ?? [])[0]
      if (refused) {
        // Self-review is refused by the server, on purpose. Surfacing its
        // explanation verbatim teaches the rule; "failed" would teach nothing.
        setReviewNote((n) => ({
          ...n,
          [conceptId]: refused.explanation ?? refused.reason ?? 'Refused.',
        }))
      } else {
        reload()
      }
    } catch (e) {
      setReviewNote((n) => ({
        ...n,
        [conceptId]: (e as HelixError)?.message ?? 'Could not record that.',
      }))
    } finally {
      setReviewing(null)
    }
  }

  async function fork(conceptId: string) {
    setForking(conceptId)
    setForkError(null)
    try {
      await api.forkConcept(productId, conceptId)
      reload()
      reloadOverview?.()
    } catch (e) {
      setForkError(e as HelixError)
    } finally {
      setForking(null)
    }
  }

  return (
    <div className="space-y-5">
      <AtlasApproval productId={productId} onApproved={() => { reload(); reloadOverview?.() }} />

      {/* THE OVERLAY STRIP WAS HERE — "N own · N inherited" and the sentence
          explaining that this product's meaning wins over the lake's on a
          shared path. Removed by product decision. The Atlas still MARKS each
          row's layer, which is where a steward reads the same fact about the
          concept actually in front of them. */}

      <Section
        title={
          face === 'workbench'
            ? 'Product Atlas — Workbench'
            : face === 'repository'
              ? 'Context Repository'
              : face === 'graph'
                ? 'Concept Graph'
                : 'Product Glossary'
        }
        icon={
          face === 'workbench' ? (
            <Map size={15} />
          ) : face === 'repository' ? (
            <FolderTree size={15} />
          ) : face === 'graph' ? (
            <Share2 size={15} />
          ) : (
            <BookOpen size={15} />
          )
        }
        sub={
          face === 'workbench'
            ? 'Every concept this product resolves, with the layer it came from.'
            : face === 'repository'
              ? "This product's compiled bundle exactly as it ships."
              : face === 'graph'
                ? 'The same concepts as a canvas.'
                : 'Definition, owner, and what the term is NOT.'
        }
        right={
          <div className="flex items-center gap-2">
            <Segmented
              value={face}
              onChange={setFace}
              options={[
                {
                  value: 'repository',
                  label: 'Repository',
                  title: "This product's OKF bundle as files — tree, rendered concept, frontmatter",
                },
                /* WORKBENCH AND GLOSSARY ARE HIDDEN, NOT DELETED. Their
                   `face` values, their branches in the title/icon/sub triplet
                   and the whole table below all still exist — putting either
                   line back restores the tab exactly as it was. Only the strip
                   stops offering them. */
                // Graph was a sibling tab. It is the SAME concepts this table
                // lists, drawn as a canvas — two tabs for one collection is how
                // a steward curates in one and never notices the other.
                { value: 'graph', label: 'Graph', title: 'The same concepts, as a canvas' },
                // Present only while something is open — see the comment on
              ]}
            />
            <button
              className="btn btn-light !px-3 !py-1.5 !text-[12px]"
              onClick={() => setDrafting(true)}
              title="Let the model read this lake's documents and draft terms, rules and metrics into THIS product's layer — each with its cited sentence. You keep the ones that are right."
            >
              <FileUp size={13} /> From documents
            </button>
            <button
              className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
              onClick={() => setCreating(true)}
            >
              <Plus size={13} /> Author
            </button>
          </div>
        }
        bodyClass="p-0"
      >
        {/* The graph face short-circuits the table's own toolbar: a search box
            and a layer filter that drive a list are not controls the canvas
            answers to, and leaving them on screen above it implies they are. */}
        {face === 'repository' ? (
          <div className="p-1">
            <OkfRepository lakeId={lakeId} productId={productId} canEdit={canEdit} />
          </div>
        ) : face === 'graph' ? (
          <div className="p-1">
            <ProductGraph />
          </div>
        ) : (
        <>
        <div className="flex flex-wrap items-center gap-2 border-b border-ink-900/[0.06] px-5 py-3">
          <div className="relative min-w-[220px] flex-1">
            <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-300" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search this product's meaning…"
              className="field-input w-full !py-1.5 !pl-8 text-[12.5px]"
            />
          </div>
          <Segmented
            value={layer}
            onChange={setLayer}
            options={[
              { value: 'all', label: 'All' },
              { value: 'own', label: 'Own' },
              { value: 'inherited', label: 'Inherited' },
            ]}
          />
        </div>

        {loading && <Loading rows={4} />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}
        {forkError && (
          <div className="p-5">
            <ErrorNote error={forkError} />
          </div>
        )}

        {data && concepts.length === 0 && (
          <Empty
            icon={<Map size={19} />}
            title={
              layer === 'own'
                ? 'This product defines nothing of its own yet.'
                : layer === 'inherited'
                  ? 'Nothing inherited — the lake has no shared meaning yet.'
                  : 'No meaning resolves for this product yet.'
            }
            detail={
              layer === 'own'
                ? 'That is a normal and often correct state: a product that agrees with its lake entirely should own nothing. Fork a concept only when this product genuinely needs it to mean something different.'
                : 'Compile the lake on its Compose tab, or run a product-scoped compile from this product\'s Compose tab to build meaning this product owns outright.'
            }
          />
        )}

        {concepts.length > 0 && (
          <ul className="stagger divide-y divide-ink-900/[0.05]">
            {concepts.map((c) => (
              <li
                key={c.id}
                className={cx(
                  'group px-5 py-3.5 transition-colors hover:bg-paper',
                  // Own concepts carry a left rule. Scanning a long list, the
                  // question is almost always "what do I actually own here?"
                  c.layer === 'product' && 'border-l-2 border-l-brand-500 bg-brand-50/25',
                )}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    className="text-left font-serif text-[16px] text-ink-900 hover:text-brand-600"
                    onClick={() => setOpen(c.path)}
                  >
                    {c.title || c.path.split('/').pop()}
                  </button>
                  <Chip variant="light">{c.type}</Chip>

                  {c.layer === 'product' ? (
                    <Badge
                      tone="brand"
                      title="Defined by this product. Editing it affects this product and nothing else."
                    >
                      <ArrowDownToLine size={10} /> own
                    </Badge>
                  ) : (
                    <Badge
                      tone="muted"
                      title="Resolved from the lake's shared layer. An edit in the lake changes this and every other product that has not forked it."
                    >
                      <Layers size={10} /> inherited
                    </Badge>
                  )}

                  {c.overrides_lake && (
                    <Chip
                      variant="brand"
                      title="The lake also defines this path. Its definition is intact and still serves every other product — this one simply resolves to yours."
                    >
                      overrides lake
                    </Chip>
                  )}

                  {c.sensitivity && c.sensitivity !== 'internal' && (
                    <Badge tone={c.sensitivity === 'pii' ? 'danger' : 'warn'}>{c.sensitivity}</Badge>
                  )}
                  {c.via_autopilot && (
                    <Chip variant="light" title="Drafted by the Autopilot on a person's behalf; a human still verifies it.">
                      via autopilot
                    </Chip>
                  )}

                  {/* One reading, recorded. Shown only for concepts this
                      product OWNS: an inherited one is the lake's to review,
                      and recording it from here would claim a reading on
                      behalf of every other product resolving it. */}
                  {c.layer === 'product' && (
                    <button
                      className="btn btn-light ml-auto !px-2.5 !py-1 !text-[11.5px] opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100"
                      onClick={() => markReviewed(c.id)}
                      disabled={reviewing === c.id}
                      title="Record that you have read this concept and it is right. You cannot review your own authorship."
                    >
                      {reviewing === c.id ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <ShieldCheck size={12} />
                      )}
                      Mark as reviewed
                    </button>
                  )}

                  {/* Own concepts are edited here. An INHERITED one is not:
                      editing it means editing the lake, which changes every
                      other product. Fork it first, and then it is yours. */}
                  {c.layer === 'product' && (
                    <button
                      className="btn btn-light !px-2.5 !py-1 !text-[11.5px] opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100"
                      onClick={() => setEditing(c.id)}
                      title="Open the structured editor for this concept type."
                    >
                      <Pencil size={12} /> Edit
                    </button>
                  )}

                  {c.layer === 'lake' && (
                    <button
                      className="btn btn-light ml-auto !px-2.5 !py-1 !text-[11.5px] opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100"
                      onClick={() => fork(c.id)}
                      disabled={forking === c.id}
                      title="Copy this definition down into this product so it can diverge. The lake keeps its own, and every other product still resolves it."
                    >
                      {forking === c.id ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <GitFork size={12} />
                      )}
                      Fork to this product
                    </button>
                  )}
                </div>

                <div className="mt-1 font-mono text-[10.5px] text-ink-400">{c.path}</div>

                {/* The server's own words for why it refused. Maker ≠ checker is
                    enforced in the API, not here, so this reports rather than
                    predicts — and a refusal a reader cannot see is a rule they
                    will assume is broken. */}
                {reviewNote[c.id] && (
                  <div className="mt-1.5 rounded-lg border border-warn/30 bg-warn/[0.07] px-2.5 py-1.5 text-[11px] leading-snug text-ink-700">
                    {reviewNote[c.id]}
                  </div>
                )}

                {face === 'glossary' ? (
                  <>
                    {/* The anti-definition renders ABOVE the definition — it is
                        the correction a reader most needs and the one that
                        similarity search reliably throws away. */}
                    {(c.not_definitions ?? []).length > 0 && (
                      <div className="mt-2 border-l-2 border-warn/40 bg-warn/[0.05] px-3 py-2">
                        {c.not_definitions.map((n: any, i: number) => (
                          <div key={i} className="text-[12px] leading-relaxed text-ink-700">
                            <strong>Not {n.term}</strong>
                            {n.why && <> — {n.why}</>}
                            {n.instead && <span className="text-ink-500"> Instead: {n.instead}</span>}
                          </div>
                        ))}
                      </div>
                    )}
                    {c.description && (
                      <p className="mt-1.5 max-w-3xl text-[12.5px] leading-relaxed text-ink-600">
                        {c.description}
                      </p>
                    )}
                  </>
                ) : (
                  c.description && (
                    <p className="mt-1 max-w-3xl truncate text-[12px] text-ink-500">{c.description}</p>
                  )
                )}
              </li>
            ))}
          </ul>
        )}
        </>
        )}
      </Section>

      {open && (
        <ConceptDrawer
          lakeId={lakeId}
          productId={productId}
          path={open}
          onClose={() => setOpen(null)}
        />
      )}

      {editing && (
        <ConceptEditor
          lakeId={lakeId}
          conceptId={editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            reload()
            reloadOverview?.()
          }}
        />
      )}

      {creating && (
        <NewConcept
          lakeId={lakeId}
          // Authored into THIS product's own layer, not the shared one.
          productId={productId}
          namespaces={[...new Set(concepts.map((c: any) => c.namespace).filter(Boolean))] as string[]}
          onClose={() => setCreating(false)}
          onCreated={(id) => {
            setCreating(false)
            setEditing(id)
            reload()
            reloadOverview?.()
          }}
        />
      )}

      {drafting && (
        <DraftFromDocuments
          lakeId={lakeId}
          // Same rule as authoring: drafts land in this product's own layer.
          productId={productId}
          onClose={() => setDrafting(false)}
          onCreated={() => {
            reload()
            reloadOverview?.()
          }}
        />
      )}
    </div>
  )
}


/**
 * The whole Atlas, approved once.
 *
 * **Four gates became one.** Settling identity questions one drawer at a time,
 * verifying concepts one row at a time, compiling, then publishing behind a
 * second acknowledgement asked the same person for four decisions about the
 * same work in the same sitting. Nobody reviews the fourth; they click it to
 * reach the thing they were trying to do, which is test the product.
 *
 * The count shown here is read on the SAME predicate the server refuses on, so
 * this bar cannot promise an approval the server will decline.
 */
function AtlasApproval({
  productId,
  onApproved,
}: {
  productId: string
  onApproved: () => void
}) {
  const { data, loading, reload } = useApi<any>(
    () => api.atlasApprovalStatus(productId),
    [productId],
  )
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<HelixError | null>(null)
  const [done, setDone] = useState<any>(null)

  if (loading || !data) return null

  // `approve()` lived here and published to Dev. Its only caller was the
  // button removed above; a handler with no control is dead weight that reads
  // like a feature. The act itself is unchanged and belongs to Release.

  if (data.approved && !done) {
    return (
      <div className="flex items-center gap-3 rounded-xl border border-emerald-600/20 bg-emerald-50/60 px-4 py-3">
        <CheckCircle2 size={16} className="text-emerald-600" />
        <span className="text-[12.5px] text-ink-800">
          <strong>Published</strong> — this product is at Dev.
        </span>
        <Chip variant="brand">{data.concept_count} concepts</Chip>
      </div>
    )
  }

  const blocked = (data.blocking_failures ?? []).length > 0

  /* NOTHING TO REPORT, NOTHING TO SHOW.
     This strip existed to carry a publish button that has since moved to
     Release, and what it kept was a shield icon and a concept count — a number
     the Repository header states again two inches below it, on the bundle it
     actually describes. A full-width bar restating a count is a bar that pushes
     the thing somebody came to read further down the page.
     It still renders the moment it has something a steward must act on: a
     blocking failure, the result of a publish, or an error. Those are events,
     not decoration. */
  if (!blocked && !done && !err) return null

  return (
    <div className="rounded-xl border border-ink-900/[0.08] bg-paper px-4 py-3">
      <div className="flex flex-wrap items-center gap-3">
        <ShieldCheck size={16} className="text-brand-600" />
        <span className="text-[12.5px] text-ink-800">
          <strong>{data.concept_count}</strong> concepts
          {data.questions_outstanding > 0 && (
            <>
              {' · '}
              <strong>{data.questions_outstanding}</strong> question
              {data.questions_outstanding === 1 ? '' : 's'} answered at the recommendation
            </>
          )}
        </span>
        <div className="flex-1" />
        {/* PUBLISHING DOES NOT LIVE HERE ANY MORE.

            There were two publish controls for one product — this one on the
            Atlas and the release track's — and two doors onto one act is how
            somebody publishes twice, or publishes from the screen that does
            less. Release is the screen that owns the lifecycle: it shows the
            versions, the stage, the approval state and the promotion, and the
            Atlas shows what the meaning IS.

            The endpoint is untouched and still reachable from Release. Only
            the duplicate door is gone. */}
      </div>

      {blocked && (
        <div className="mt-2 text-[12px] text-rose-700">
          Blocked: {(data.blocking_failures ?? []).join(', ')}
        </div>
      )}

      {done && (
        <div className="mt-2 text-[12px] text-ink-700">
          {done.meaning_applied ? (
            <>Published to Dev — {done.questions_settled} question(s) settled.</>
          ) : (
            /* Never render this as success. A pack that published without its
               decisions applied sends somebody to the Playground to debug
               answers against a graph that never received them. */
            <span className="text-amber-700">
              Published to Dev, but the decisions were not applied — {done.apply_refusal}
            </span>
          )}
        </div>
      )}

      {err && <ErrorNote error={err} />}
    </div>
  )
}
