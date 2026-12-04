import { useState } from 'react'
import { Link, useNavigate, useOutletContext } from 'react-router-dom'
import { Database, Info, Layers, Settings, Sparkles, Trash2, UserRound } from 'lucide-react'
import { Chip, Section } from '../../components/ui'
import { DeleteProductDialog } from '../../components/DeleteProductDialog'
import { StewardshipEditor } from '../../components/TrustPanel'

/**
 * Product settings — and, as importantly, the settings that are **not** here.
 *
 * Connections bind to the lake, not the product, so they are not editable from
 * this page. That is a real constraint of the model rather than an omission,
 * and saying so beats leaving someone to hunt for a control that should not
 * exist: two products reading the same warehouse and disagreeing about what a
 * row in it means is the *point*, and it only works if the connection is one
 * shared fact.
 */
export function ProductSettings() {
  const { productId, overview, reload } = useOutletContext<any>()
  const product = overview?.product ?? {}
  const lake = product.lake ?? {}
  const sources: any[] = overview?.sources ?? []
  const navigate = useNavigate()
  const [confirming, setConfirming] = useState(false)

  return (
    <div className="grid gap-5 lg:grid-cols-2">
      {confirming && (
        <DeleteProductDialog
          productId={productId}
          productName={product.name}
          onClose={() => setConfirming(false)}
          onDone={(message, res) => {
            setConfirming(false)
            if (res.product_deleted) navigate(`/lakes/${lake.id ?? ''}/products`, { state: { toast: message } })
            else reload()
          }}
        />
      )}
      <Section title="Identity" icon={<Settings size={15} />}>
        <dl className="space-y-2.5 text-[12.5px]">
          <Row label="Name" value={product.name} />
          <Row label="Key" value={product.key} mono />
          <Row label="Product id" value={productId} mono />
          <Row label="Listing" value={product.listing_state} />
          <Row
            label="Owns meaning layer"
            value={product.owns_meaning_layer ? 'yes' : 'no — selector over the lake only'}
          />
        </dl>
        <p className="mt-3 border-t border-ink-900/[0.06] pt-2.5 text-[11.5px] leading-relaxed text-ink-400">
          A product that owns no meaning layer is a curated selection of the lake's shared meaning.
          Both shapes are valid; the second is cheaper to maintain, because there is nothing to
          re-decide when the lake's definition moves.
        </p>
      </Section>

      <Section
        title="Ownership & stewardship"
        icon={<UserRound size={15} />}
        sub="The face on the asset — what stops a knowledge layer rotting."
      >
        <StewardshipEditor
          productId={productId}
          ownerUserId={product.owner_user_id ?? null}
          stewardUserId={product.steward_user_id ?? null}
          onSaved={reload}
        />
      </Section>

      <Section title="Parent lake" icon={<Layers size={15} />}>
        <dl className="space-y-2.5 text-[12.5px]">
          <Row label="Lake" value={lake.name} />
          <Row label="Lake key" value={lake.key} mono />
        </dl>
        <Link to={`/lakes/${lake.id}`} className="btn btn-light mt-3 !text-[12px]">
          <Layers size={13} /> Open the lake cockpit
        </Link>
        <p className="mt-3 text-[11.5px] leading-relaxed text-ink-400">
          Shared meaning, sources and the reconciliation queue live there. Changing a shared concept
          affects every product in this lake that has not forked it.
        </p>
      </Section>

      <Section
        title="Sources — bound at the lake"
        icon={<Database size={15} />}
        className="lg:col-span-2"
      >
        <div className="flex flex-wrap gap-1.5">
          {sources.length === 0 ? (
            <span className="text-[12.5px] text-ink-500">
              No active connection on this lake yet.
            </span>
          ) : (
            sources.map((s) => (
              <Chip key={s.id} variant="light">
                {s.name} · {s.kind}
              </Chip>
            ))
          )}
        </div>
        <div className="mt-3 flex items-start gap-2 border-t border-ink-900/[0.06] pt-3">
          <Info size={13} className="mt-0.5 shrink-0 text-ink-400" />
          <p className="text-[11.5px] leading-relaxed text-ink-500">
            Connections are managed in{' '}
            <Link to="/catalogue/connections" className="text-link hover:underline">
              Catalogue → Connections
            </Link>{' '}
            and read by every product in the lake. A product owns its <em>meaning</em>, never its
            connections — which is exactly what lets two products read the same warehouse and
            disagree about what a row in it means.
          </p>
        </div>
      </Section>

      <Section title="Where to go next" icon={<Sparkles size={15} />} className="lg:col-span-2">
        <div className="flex flex-wrap gap-2">
          <Link to={`/products/${productId}/compose`} className="btn btn-light !text-[12px]">
            Compose this product's layer
          </Link>
          <Link to={`/products/${productId}/atlas`} className="btn btn-light !text-[12px]">
            Curate its Atlas
          </Link>
          <Link to={`/products/${productId}/release`} className="btn btn-light !text-[12px]">
            Publish to Dev, then freeze
          </Link>
        </div>
      </Section>

      <Section title="Delete this product" icon={<Trash2 size={15} />} tone="danger" className="lg:col-span-2">
        <p className="text-[12.5px] leading-relaxed text-ink-600">
          Delete some of its versions, or the whole product. A deleted version stops serving and
          every grant and share on it is revoked.
          <strong className="text-ink-800"> The lake's shared layer stays</strong>, and so do its
          concepts, history and ledger entries.
        </p>
        <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
          Anything in Prod needs the product's name typed; an owner's Prod deletion waits for a
          workspace admin to approve.
        </p>
        <button
          className="btn btn-light mt-3 hover:!border-danger hover:!text-danger"
          onClick={() => setConfirming(true)}
        >
          <Trash2 size={14} /> Delete product
        </button>
      </Section>
    </div>
  )
}

function Row({ label, value, mono }: { label: string; value?: string; mono?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <dt className="shrink-0 text-ink-500">{label}</dt>
      <dd className={mono ? 'truncate font-mono text-[11px] text-ink-800' : 'text-ink-800'}>
        {value ?? '—'}
      </dd>
    </div>
  )
}
