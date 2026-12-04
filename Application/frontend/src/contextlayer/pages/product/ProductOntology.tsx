import { useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import { Library } from 'lucide-react'
import { api, useApi } from '../../lib/api'
import { OntologyAgent } from './OntologyAgent'
import { OntologyBoard } from './OntologyBoard'
import { OntologyStudio } from './OntologyStudio'
import { Empty, ErrorNote, Loading, Section, Chip } from '../../components/ui'
import { ObjectMark } from '../../components/BrandMark'
import { PackDetail } from '../lake/TabOntology'

/**
 * Ontology packs, adopted into **this product's own meaning layer**.
 *
 * The complaint this answers: having chosen to compile meaning per product, a
 * creator was still sent back to the lake to adopt a vocabulary — and whatever
 * they adopted landed in the shared layer every product inherits, which is the
 * opposite of what "product-owned meaning" means.
 *
 * The backend never had this limitation. `preview_pack` and `propose_import`
 * have both taken `product_id` since the overlay landed, and
 * `helix_sub_ontologies` carries the column. Nothing in the frontend passed it
 * and no tab existed to pass it from — so this is a wiring job, not an
 * architectural one.
 *
 * **The same `PackDetail` component serves both doors.** A second copy would be
 * two implementations of one decision, which is the mistake that has already
 * cost this codebase a duplicated mediation path.
 */
/**
 * Whether the published-pack path appears: the "borrow a vocabulary" card, the
 * scoring caption and the pack list. Off — see the note beside them.
 */
const SHOW_PACKS = false

export function ProductOntology() {
  const { productId, lakeId, overview } = useOutletContext<any>()
  const [selected, setSelected] = useState<string | null>(null)
  // `null` until the board has read the layer. Three states, not two: rendering
  // the "nothing modelled yet" case while the fetch is in flight makes every
  // visit to a built product flash the build prompt first.
  const [hasLayer, setHasLayer] = useState<boolean | null>(null)
  //: Bumped when a build lands. The board is what decides whether this page
  //: shows the vocabulary or the build card, and it decides from a fetch keyed
  //: on `productId` — which does not change when a build completes. Without a
  //: nudge the page stayed on the build card after a successful build.
  const [builtAt, setBuiltAt] = useState(0)

  const packs = useApi<any>(() => api.ontologyPacks(), [])

  if (selected) {
    return (
      <PackDetail
        lakeId={lakeId}
        productId={productId}
        packKey={selected}
        onBack={() => setSelected(null)}
      />
    )
  }

  const items: any[] = packs.data?.packs ?? []
  const bound = overview?.source_selection

  return (
    <div className="space-y-5">
      {/* WHAT THIS PRODUCT ALREADY MEANS, before what it could still accept.
          The synthesis review below is a queue — it exists only while there is
          something to approve — and it was the whole page, so a product with a
          settled vocabulary showed 264 unaccepted cards and no way to read the
          vocabulary itself. The board is the standing view; the studio is the
          inbox in front of it. */}
      {/* THE BOARD ONLY EXISTS ONCE THERE IS SOMETHING TO PUT ON IT.
          Rendering it always meant a product that had never been modelled
          opened on a row of zeros, seven empty tabs and a Propose control over
          nothing — a page describing an absence in six different ways, with the
          one control that fixes it below the fold. Until the model is built,
          the build IS the page.

          `hidden` rather than unmounted: the board is what REPORTS whether a
          layer exists, so unmounting it would remove the only thing that can
          tell this page to show it. It fetches once and stays quiet. */}
      <div className={hasLayer ? undefined : 'hidden'} aria-hidden={!hasLayer}>
        <OntologyBoard
          productId={productId}
          overview={overview}
          onLayerLoaded={setHasLayer}
          refreshKey={builtAt}
        />
      </div>

      {/* ONCE THE MODEL IS BUILT, THE BUILD IS NOT ON THIS PAGE.
          It sat here as a "Build & review proposals" bar under the board, which
          is a second door to a decision already taken — and it invites a
          re-build, which on this pipeline means a fresh pack that supersedes
          the one on screen. Editing a built model is what this page is for now,
          and that lives on the sections themselves.

          The studio is still rendered, in full, for a product with NOTHING
          modelled: there it is the only thing worth doing. */}
      {hasLayer === false && (
        <OntologyStudio
          lakeId={lakeId}
          productId={productId}
          onDone={() => {
            packs.reload?.()
            setBuiltAt((n) => n + 1)
          }}
        />
      )}

      {/* THE PACK PATH IS HIDDEN, NOT DELETED — see `SHOW_PACKS`.
          Borrowing a published vocabulary, the fit caption that explains how
          packs are scored, and the published-packs list are one feature in
          three parts, so they are gated together: leaving the list without the
          caption would strand a low match rate with no explanation of what it
          is measured against. No pack is published to this organisation today,
          so all three rendered as an explanation followed by an empty state. */}
      {SHOW_PACKS && (
      <OntologyAgent
        lakeId={lakeId}
        productId={productId}
        packs={items}
        onDone={() => packs.reload?.()}
      />
      )}

      {/* Fit is scored against the sources THIS product reads. Saying so up
          front stops the obvious misreading of a low match rate — the pack is
          not a poor fit for the business, it is a fit for the data connected. */}
      {SHOW_PACKS && bound && (
        <div className="panel flex flex-wrap items-center gap-2 px-4 py-3 text-[12px] text-ink-600">
          <ObjectMark kind="connection" size={20} />
          <span>
            Packs are scored against the{' '}
            <strong className="text-ink-800">{bound.bound}</strong> source
            {bound.bound === 1 ? '' : 's'} this product compiles from
            {bound.explicit ? '' : ' (all of them — no selection made yet)'}.
          </span>
        </div>
      )}

      {SHOW_PACKS && (
      <Section
        title="Published packs"
        icon={<Library size={15} />}
        sub="Everything the build proposes is written as a draft you can edit in the Atlas."
        bodyClass="p-0"
      >
        {packs.loading && <Loading rows={4} />}
        {packs.error && (
          <div className="p-5">
            <ErrorNote error={packs.error} />
          </div>
        )}
        {packs.data && items.length === 0 && (
          <Empty
            icon={<Library size={19} />}
            title="No packs published to this organisation."
          />
        )}
        {items.length > 0 && (
          <ul className="divide-y divide-ink-900/[0.05]">
            {items.map((p) => (
              <li key={p.key}>
                <button
                  type="button"
                  onClick={() => setSelected(p.key)}
                  className="flex w-full items-center gap-3 px-5 py-3 text-left transition hover:bg-paper-50"
                >
                  <ObjectMark kind="ontology" size={26} />
                  <div className="min-w-0 flex-1">
                    <div className="text-[13px] font-semibold text-ink-900">{p.title}</div>
                    <div className="truncate text-[11.5px] text-ink-500">{p.description}</div>
                  </div>
                  <Chip variant="light">{p.concepts ?? p.item_count ?? '—'} concepts</Chip>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>
      )}
    </div>
  )
}
