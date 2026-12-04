import { useState } from 'react'
import { Link, useNavigate, useOutletContext } from 'react-router-dom'
import { ArrowRight, Boxes, Loader2, Plus, Trash2, X } from 'lucide-react'
import { BrandMark, ObjectMark } from '../../components/BrandMark'
import { ContextMark } from '../../components/ContextMark'
import { DeleteProductDialog, useMayDeleteProduct } from '../../components/DeleteProductDialog'
import { Toast } from '../../components/Toast'
import { api, useApi, type HelixError } from '../../lib/api'
import { Empty, ErrorNote, Loading, Section, cx, stageApproved } from '../../components/ui'

/**
 * The Products tab — the second half of the hierarchy.
 *
 * **Dev is not a version.** `helix_product_versions` admits only `test` and
 * `prod`, because a version begins life as a frozen Test candidate; Dev *is*
 * the Lake, curated in place and always current. So a product with no versions
 * is not unfinished — it is in Dev, which is the normal state for everything
 * being built. The card says so rather than showing an empty version list that
 * reads as a failure.
 *
 * Several products can live in one Lake, each selecting its own slice of the
 * shared meaning and shipping on its own cadence. That is the reason
 * compilation belongs to the product rather than the Lake.
 */
export function TabProducts() {
  const { lakeId, overview } = useOutletContext<any>()
  const navigate = useNavigate()
  const { data, error, loading, reload } = useApi<any>(() => api.products(), [])
  const [creating, setCreating] = useState(false)
  const [deleting, setDeleting] = useState<any>(null)
  const [toast, setToast] = useState<string | null>(null)
  const mayDelete = useMayDeleteProduct()

  const products: any[] = (data?.products ?? []).filter((p: any) => p.lake_id === lakeId)

  return (
    <div className="space-y-5">
      <Section
        title="Context Products"
        icon={<Boxes size={15} />}
        right={
          <button className="btn btn-brand !px-3 !py-1.5 !text-[12px]" onClick={() => setCreating(true)}>
            <Plus size={13} /> New product
          </button>
        }
        bodyClass="p-0"
      >
        {loading && <Loading rows={3} />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {data && products.length === 0 && (
          /* NO ACTION HERE. "New product" sits in the section header two
             inches above and is present whether or not the list is empty, so a
             second button offered the same thing twice and moved as the list
             filled. */
          <Empty
            icon={<ContextMark />}
            title="No products built from this lake yet."
          />
        )}

        {products.length > 0 && (
          <div className="stagger grid gap-4 p-5 xl:grid-cols-2">
            {products.map((p) => (
              <ProductCard
                key={p.id}
                product={p}
                onDelete={mayDelete(p.owner_user_id) ? () => setDeleting(p) : undefined}
              />
            ))}
          </div>
        )}
      </Section>

      <div className="grid gap-5">
      </div>

      {deleting && (
        <DeleteProductDialog
          productId={deleting.id}
          productName={deleting.name}
          onClose={() => setDeleting(null)}
          onDone={(message) => {
            setDeleting(null)
            setToast(message)
            reload()
          }}
        />
      )}
      {toast && <Toast message={toast} onDone={() => setToast(null)} />}

      {creating && (
        <NewProductDialog
          lakeId={lakeId}
          onClose={() => setCreating(false)}
          onCreated={(id?: string) => {
            setCreating(false)
            reload()
            // Land the user IN the product they just made. Creating a thing
            // and being returned to the list of things is how a product level
            // stays invisible — the next step is always inside it.
            if (id) navigate(`/products/${id}`)
          }}
        />
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ card -- */

/**
 * A product, as an object with a face.
 *
 * This was a list row: name, badges, a trust dial floated to the right margin,
 * and a sentence of explanation about why there was no version yet. Six
 * products made six near-identical horizontal bands, the trust score — the one
 * figure that decides whether to open the thing — sat two hundred pixels from
 * the name it belonged to, and the release position was a chip that read
 * `stage · dev` next to a paragraph saying what that meant.
 *
 * As a card the same facts rank themselves: identity and trust in the header,
 * the release path drawn as a track so *where it is* needs no sentence, and the
 * four doors into the product cockpit along the foot.
 */
function ProductCard({ product: p, onDelete }: { product: any; onDelete?: () => void }) {
  const versions: any[] = p.versions ?? []
  // `stage === 'test'` under a heading reading "UAT" was wrong in BOTH
  // directions: an approved version carries `uat` and showed as "not cut",
  // while a frozen candidate nobody had reviewed lit the chip up. The UAT
  // column holds either, and the note says which.
  // `stageApproved` IS THE RULE, not a re-derivation of it. A UAT candidate
  // and an approved UAT build are the same stage, so the stage alone cannot
  // answer -- and a second copy of that reasoning here is how the two screens
  // start disagreeing about what "approved" means.
  const uat = versions.find((v) => stageApproved(v.stage, v.approved_at) && v.stage === 'uat')
      ?? versions.find((v) => v.stage === 'uat')
  const prod = versions.find((v) => v.stage === 'prod')
  const sources: any[] = p.sources ?? []
  /** Dev always holds; UAT and Prod light up only when a version was cut.
      NO `note`. Each segment used to carry a second line — "the lake, live",
      "not cut", "not serving" — restating in words what the lit or dashed
      segment already says. The `title` on each segment still explains the
      stage on hover, so the detail is available without being permanent. */
  const stages = [
    { key: 'dev', label: 'Dev', on: true },
    { key: 'uat', label: 'UAT', on: !!uat },
    { key: 'prod', label: 'Prod', on: !!prod },
  ]

  return (
    // `relative` is the positioning context for the stretched link below. The
    // whole card opens the product; the six links inside it still work,
    // because each is raised above the overlay rather than fighting it.
    <article className="surface-card surface-card-hover surface-card-brand group relative flex h-full flex-col overflow-hidden">
      <div className="flex items-start gap-3 px-5 pb-4 pt-5">
        <ObjectMark kind="product" size={30} label="" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to={`/products/${p.id}`}
              className="relative z-10 truncate font-serif text-[19px] leading-tight text-ink-900 transition-colors hover:text-brand-600"
            >
              {p.name}
            </Link>
          </div>
          <div className="mt-1 font-mono text-[10.5px] text-ink-400">{p.key}</div>
          {p.description && (
            <p className="mt-2 line-clamp-2 text-[12.5px] leading-relaxed text-ink-500">
              {p.description}
            </p>
          )}
        </div>
        {/* NO TRUST DIAL. A donut reading 50 out of 100, with no legend and no
            way to tell a good 50 from a bad one, is a number that has to be
            explained before it can be used — and the explanation is on the
            product's own Trust panel, one click away. What a card in a list has
            to answer is "which product is this and what does it read". */}
      </div>

      {/* WHAT IT READS. This is the fact the card was missing: a product is
          defined by its sources, and stripping the badges left a card that
          named a thing without saying anything about it. `sources` already
          comes back on this payload, resolved the way the product's own
          Sources tab resolves it — product binding first, else the lake's —
          so this cannot disagree with that screen. */}
      {sources.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-5 pb-4">
          {sources.slice(0, 3).map((s: any) => (
            <span key={s.id} className="flex min-w-0 items-center gap-1.5">
              <BrandMark kind={s.kind} size={14} label="" />
              <span className="truncate text-[11.5px] text-ink-600">{s.name}</span>
            </span>
          ))}
          {sources.length > 3 && (
            <span className="text-[11px] text-ink-400">+{sources.length - 3}</span>
          )}
        </div>
      )}

      {/* The release path, drawn. Where a product sits used to be a chip plus
          two lines of prose; a three-segment track says it without either. */}
      <div className="mt-auto px-5 pb-4">
        <div className="flex items-stretch gap-1.5">
          {stages.map((s, i) => (
            <div key={s.key} className="flex min-w-0 flex-1 items-stretch gap-1.5">
              <div
                className={cx(
                  'min-w-0 flex-1 rounded-lg border px-2.5 py-2 transition-colors',
                  s.on
                    ? 'border-brand-200 bg-brand-50/70'
                    : 'border-dashed border-ink-900/[0.12] bg-paper-50',
                )}
                title={
                  s.key === 'dev'
                    ? 'Dev is the lake itself — always current, never frozen. There is no draft version row.'
                    : s.on
                      ? 'A frozen, immutable version.'
                      : 'No version cut at this stage yet.'
                }
              >
                <div
                  className={cx(
                    'text-[11px] font-semibold leading-none',
                    s.on ? 'text-link' : 'text-ink-400',
                  )}
                >
                  {s.label}
                </div>
              </div>
              {i < stages.length - 1 && (
                <span className="self-center text-[11px] text-ink-300">›</span>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="grad-steel-r flex flex-wrap items-center gap-1 border-t border-ink-900/[0.06] px-4 py-2.5">
        {/* The footer had four links in it and now has one button, which left
            it weighted hard to the right. A creation date is the quietest true
            thing available on this payload and it gives the row a left edge. */}
        {p.created_at && (
          <span className="text-[11px] text-ink-400">
            Created{' '}
            {new Date(p.created_at).toLocaleDateString('en-IN', {
              day: 'numeric',
              month: 'short',
              year: 'numeric',
            })}
          </span>
        )}
        {/* THE STRETCHED LINK. `after:absolute after:inset-0` grows this one
            anchor to cover the whole card, so clicking anywhere opens the
            product — and because it is still an anchor, middle-click,
            ctrl-click and "open in new tab" all behave.
            
            An `onClick` on the article would have taken those away and needed
            `stopPropagation` on all six links inside; this needs neither.
            The overlay sits at the default z, the links above it at z-10. */}
        <Link
          to={`/products/${p.id}`}
          // NOT `relative`. The `::after` is absolutely positioned, so it
          // resolves against the nearest POSITIONED ancestor — the article. Make
          // this anchor relative and the overlay shrinks to the button itself,
          // which is the bug the pattern is one line away from at all times.
          // `.btn` sets no position, so static is what it already is.
          className="btn btn-light ml-auto !px-2.5 !py-1 !text-[11.5px] after:absolute after:inset-0 after:content-['']"
        >
          Open <ArrowRight size={12} />
        </Link>
        {onDelete && (
          // Raised above the stretched link, like the name, so it is a button rather than "open the product".
          <button
            type="button"
            onClick={onDelete}
            title="Delete product"
            aria-label={`Delete ${p.name}`}
            className="btn btn-light relative z-10 !px-2 !py-1 !text-[11.5px] hover:!border-danger hover:!text-danger"
          >
            <Trash2 size={12} />
          </button>
        )}
      </div>
    </article>
  )
}


function NewProductDialog({
  lakeId,
  onClose,
  onCreated,
}: {
  lakeId: string
  onClose: () => void
  onCreated: (id?: string) => void
}) {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  /* OWNS ITS MEANING LAYER, ALWAYS, AND NOT ASKED. This was a checkbox
     defaulting to off. It is now a fixed `true` sent on every create: the
     decision moved out of the dialog, not out of the request — the API still
     takes the flag and the lake-inheriting path still exists, so flipping this
     constant (or restoring the checkbox) changes behaviour with no server
     change. Kept as a named constant rather than inlined into the body so the
     value stays greppable from the API call. */
  const OWNS_MEANING_LAYER = true
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const created: any = await api.createProduct({
        lake_id: lakeId,
        name,
        description,
        owns_meaning_layer: OWNS_MEANING_LAYER,
      } as any)
      onCreated(created?.id ?? created?.product?.id)
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center p-4">
      {/* `.scrim` and `.overlay-card` are the house overlay classes and this
          dialog was hand-rolling both — which is why it read as a flat square.
          `.overlay-card` carries `rounded-2xl` and `shadow-dialog`, and it is
          one of the few classes exempted from the global `border-radius: 0`
          that keeps the rest of the product square. The corners here are
          sanctioned, not a departure from the brand. */}
      <div className="scrim" onClick={onClose} />
      <div className="overlay-card animate-fade-up relative w-full max-w-[520px] overflow-hidden">
        {/* NO RULE UNDER THE HEADER. Three bordered bands stacked — header,
            body, footer — is most of what made this look like a box with
            things in it. The mark and the space around it separate the title
            from the fields; only the footer keeps a rule, because a row of
            buttons does need to be visibly outside the form. */}
        <div className="flex items-center gap-3 px-6 pb-5 pt-6">
          {/* THE SAME GLYPH AS THE SECTION BEHIND IT. `ObjectMark` renders the
              PwC parallelogram, which is the right device in a dense list of
              products but reads as a skewed box on its own at this size — the
              same reason it came off the empty state. `Boxes` is what the
              "Context Products" header two inches behind this dialog already
              uses, so the dialog now looks like it belongs to that section
              rather than introducing a third mark for the same object. */}
          <span
            aria-hidden="true"
            className="grid h-9 w-9 shrink-0 place-items-center bg-brand-50 text-brand-500"
          >
            <Boxes size={18} strokeWidth={1.8} />
          </span>
          <h3 className="heading-intro flex-1 text-[17px] leading-none">New Context Product</h3>
          <button onClick={onClose} className="btn btn-ghost !p-1.5" aria-label="Close">
            <X size={16} />
          </button>
        </div>

        <div className="space-y-5 px-6 pb-6">
          <label className="block">
            <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
              Name
            </span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoFocus
              className="field-input mt-1.5 w-full"
            />
          </label>

          <label className="block">
            <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">
              Description (Optional)
            </span>
            <textarea
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              rows={3}
              className="field-input mt-1.5 w-full"
            />
          </label>

          {error && <ErrorNote error={error} />}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-ink-900/[0.07] bg-paper-50 px-6 py-4">
          <button className="btn btn-light" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-brand" disabled={!name.trim() || busy} onClick={submit}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
            {busy ? 'Creating…' : 'Create product'}
          </button>
        </div>
      </div>
    </div>
  )
}
