import { useEffect, useMemo, useState } from 'react'
import {
  Binary,
  BrainCircuit,
  Check,
  Cpu,
  Gavel,
  Loader2,
  SlidersHorizontal,
} from 'lucide-react'

import { api, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, cx } from '../../components/ui'
import { Panel } from '../../components/patterns'
import { providerLabel, providerLogo } from '../../../design/assets/providers'

/**
 * The Model Fabric — which models this lake is built with.
 *
 * ── Why this sits beside Bound sources ────────────────────────────────────
 * A compile has exactly two inputs a person chooses: **what it reads** and
 * **what it reasons with**. The first has always been a first-class control on
 * this tab. The second was split between a Catalogue screen a builder never
 * opens — where a platform admin binds one model per slot for the whole
 * organisation — and an `X-Helix-Model` header that applies to one request and
 * is forgotten by the next. Neither could express the sentence people actually
 * say, which is *this lake is built with this model*.
 *
 * So the choice lives here, in the same shape as sources: pick, save, and every
 * model-assisted step in this lake resolves it.
 *
 * ── The resolution ladder, shown rather than described ────────────────────
 * A scope's choice is not the only thing that can answer a slot, so the panel
 * reports where each slot actually resolves from — `lake`, `org` or
 * `fallback`. "Which model ran this" is the question, and a control that shows
 * only what you picked cannot tell you that a slot you never bound is quietly
 * running on an organisation default somebody else set.
 *
 * ── Two decisions, not seven ──────────────────────────────────────────────
 * The platform has seven task slots. Asking a builder to bind seven is asking
 * them to make six decisions they do not have an opinion about, so the control
 * asks the two that matter — **one model to reason with, one to embed with** —
 * and writes them across every slot of the matching kind. The per-slot detail
 * is underneath, for the reader who wants to check it or the rare case that
 * needs one slot to differ.
 *
 * ── The judge is not on this list ─────────────────────────────────────────
 * `eval.judge` cannot be chosen here, at any scope. Whoever can request a
 * promotion must not choose the model that grades it, so the judge resolves
 * from an administrator's binding alone. It is *shown* rather than hidden, with
 * the reason on it — a control that silently omits a slot teaches nothing.
 */
export function ModelFabric({
  lakeId,
  productId,
  className,
  onReadyChange,
}: {
  lakeId: string
  productId?: string
  className?: string
  /**
   * Fires with whether BOTH models are bound — saved, not merely picked in the
   * dropdowns. Compose gates its Generate control on this, so a pending
   * selection must not report ready: pressing Generate on an unsaved choice
   * would compile with whatever was bound before.
   */
  onReadyChange?: (ready: boolean) => void
}) {
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<HelixError | null>(null)
  const [saving, setSaving] = useState(false)
  const [detail, setDetail] = useState(false)

  const [reasoning, setReasoning] = useState<string>('')
  const [embedding, setEmbedding] = useState<string>('')

  async function load() {
    setLoading(true)
    try {
      const d: any = await api.scopeModels(lakeId, productId)
      setData(d)
      setError(null)
      // Seed the pickers from whatever the scope already resolves, so opening
      // the panel and pressing Save is a no-op rather than a silent rebind.
      const slots: any[] = d?.slots ?? []
      const chat = slots.find((s) => s.bindable && !s.embedding && s.bound)
      const embed = slots.find((s) => s.embedding && s.bound)
      setReasoning(chat?.bound?.model?.key ?? '')
      setEmbedding(embed?.bound?.model?.key ?? '')
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lakeId, productId])

  const catalogue: any[] = data?.catalogue ?? []
  const chatModels = useMemo(
    () => catalogue.filter((m) => !m.embedding && m.status === 'active'),
    [catalogue],
  )
  const embedModels = useMemo(
    () => catalogue.filter((m) => m.embedding && m.status === 'active'),
    [catalogue],
  )
  const slots: any[] = data?.slots ?? []

  const current = {
    chat: slots.find((s) => s.bindable && !s.embedding && s.bound)?.bound?.model?.key ?? '',
    embed: slots.find((s) => s.embedding && s.bound)?.bound?.model?.key ?? '',
  }
  const dirty = reasoning !== current.chat || embedding !== current.embed
  const unbound: string[] = data?.unbound ?? []

  /* Both bound AND nothing pending. A choice sitting unsaved in the dropdowns
     is not what a compile would use. */
  const ready = Boolean(current.chat && current.embed && !dirty)
  useEffect(() => {
    onReadyChange?.(ready)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready])

  async function save() {
    setSaving(true)
    setError(null)
    try {
      await api.setScopeModels(
        lakeId,
        {
          reasoning_model_key: reasoning || undefined,
          embedding_model_key: embedding || undefined,
        },
        productId,
      )
      await load()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setSaving(false)
    }
  }

  if (loading && !data) {
    return (
      <Panel title="Model Fabric" icon={<BrainCircuit size={15} />} className={className}>
        <Loading rows={3} />
      </Panel>
    )
  }

  return (
    <Panel
      title="Model Fabric"
      icon={<BrainCircuit size={15} />}
      sub="What this lake reasons with, and what it embeds with."
      className={className}
      tone={unbound.length ? 'warn' : 'brand'}
      right={
        <button
          className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
          onClick={() => setDetail((d) => !d)}
        >
          <SlidersHorizontal size={12} /> {detail ? 'Hide slots' : 'Per-slot detail'}
        </button>
      }
      /* THE RESOLUTION-ORDER FOOTNOTE IS HIDDEN, NOT REMOVED.
         `data.note` still comes down the wire and still says what it said —
         scope before organisation default, after a per-call header, and
         `eval.judge` never bindable here. It is true, and it is a rule nobody
         reading this panel is being asked to act on. The server keeps
         returning it; this panel just stops printing it. */
      footer={undefined}
    >
      {error && (
        <div className="mb-4">
          <ErrorNote error={error} />
        </div>
      )}

      {catalogue.length === 0 ? (
        <Empty
          title="No model is registered in this organisation."
        />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 md:grid-cols-2">
            <ModelPick
              icon={<Cpu size={15} />}
              label="Reasoning model"
              detail="Drafts plans, induces concepts, writes descriptions, answers questions."
              value={reasoning}
              options={chatModels}
              onChange={setReasoning}
              empty="No chat model is registered."
            />
            <ModelPick
              icon={<Binary size={15} />}
              label="Embedding model"
              detail="Writes the vectors this lake is searched by."
              value={embedding}
              options={embedModels}
              onChange={setEmbedding}
              empty="No embedding model is registered."
              /* The re-embed warning was passed here. `ModelPick` still
                 renders a `warn` when given one — the prop is untouched. */
            />
          </div>

          {/* The unbound-slot warning banner was removed on request. `unbound`
              is still computed and still drives the per-slot detail list below,
              so the same information is available where a slot is actually
              named -- it just no longer opens the panel with a paragraph. */}

          <div className="flex flex-wrap items-center gap-2 border-t border-ink-900/[0.06] pt-3">
            <button
              className="btn btn-brand !text-[12px]"
              disabled={saving || (!reasoning && !embedding) || !dirty}
              onClick={save}
            >
              {saving ? <Loader2 size={13} className="animate-spin" /> : <Check size={13} />}
              {/* NEVER "Saved" when nothing is bound.
                * `dirty` is false both when a choice is already in force AND
                * when there is no choice at all, so an unbound lake rendered
                * "Saved" beside two empty dropdowns — which reads as "your
                * models were stored" and means the exact opposite. That is how
                * a build reached the ontology engine with no reasoning model
                * and refused. */}
              {saving
                ? 'Binding…'
                : dirty
                  ? 'Use these models'
                  : current.chat || current.embed
                    ? 'Saved'
                    : 'Choose a model'}
            </button>
          </div>

          {detail && (
            <div className="space-y-1.5 border-t border-ink-900/[0.06] pt-3">
              {slots.map((s) => (
                <SlotRow key={s.key} slot={s} />
              ))}
            </div>
          )}
        </div>
      )}
    </Panel>
  )
}

/* --------------------------------------------------------------- picker -- */

function ModelPick({
  icon,
  label,
  detail,
  value,
  options,
  onChange,
  empty,
  warn,
}: {
  icon: React.ReactNode
  label: string
  detail: string
  value: string
  options: any[]
  onChange: (v: string) => void
  empty: string
  warn?: string
}) {
  const chosen = options.find((o) => o.key === value)
  const logo = providerLogo(chosen?.provider)

  return (
    <div
      className={cx(
        // Same shared card as the method tiles and the lake blocks.
        'hx-card-soft p-4',
        !value && 'border-dashed',
      )}
    >
      <div className="flex items-center gap-2.5">
        {/* THE PROVIDER'S OWN MARK, once one is chosen. Before that, the slot's
            glyph — a plate is not a place to guess a vendor. */}
        <span
          className={cx(
            'grid h-9 w-9 shrink-0 place-items-center overflow-hidden rounded-lg border',
            value
              ? 'border-ink-900/[0.08] bg-white'
              : 'border-ink-900/[0.06] bg-ink-900/[0.03] text-ink-400',
          )}
        >
          {logo ? (
            <img src={logo} alt="" aria-hidden className="h-5 w-5 object-contain" />
          ) : (
            icon
          )}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[12.5px] font-semibold text-ink-900">{label}</div>
          <div className="text-[11px] leading-snug text-ink-500">{detail}</div>
        </div>
      </div>

      {options.length === 0 ? (
        <p className="mt-3 text-[11.5px] text-warn">{empty}</p>
      ) : (
        <>
          <select
            value={value}
            onChange={(e) => onChange(e.target.value)}
            className="select-quiet mt-3.5 w-full"
            aria-label={label}
          >
            <option value="">— nothing chosen —</option>
            {options.map((o) => (
              <option key={o.key} value={o.key}>
                {o.name} · {o.model_name}
              </option>
            ))}
          </select>
          {chosen && (
            <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
              <Chip variant="light">{providerLabel(chosen.provider)}</Chip>
              <span className="font-mono text-[10.5px] text-ink-500">{chosen.model_name}</span>
              {!chosen.has_key && (
                <Badge
                  tone="warn"
                  title="No API key is held for this registration, so calls to it will fail."
                >
                  no key
                </Badge>
              )}
            </div>
          )}
        </>
      )}
      {warn && value && <p className="mt-2 text-[10.5px] leading-relaxed text-ink-400">{warn}</p>}
    </div>
  )
}

/* ----------------------------------------------------------------- slot -- */

/** One task slot, and — the point of the row — where it actually resolves. */
function SlotRow({ slot }: { slot: any }) {
  const from = slot.resolves_from as 'lake' | 'product' | 'org' | 'fallback'
  const tone =
    from === 'lake' || from === 'product' ? 'ok' : from === 'org' ? 'muted' : 'warn'
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg bg-paper-50 px-3 py-2">
      <span className="font-mono text-[11.5px] font-medium text-ink-800">{slot.key}</span>
      {!slot.bindable && (
        <Chip
          variant="hollow"
          icon={<Gavel size={9} />}
          title="Whoever can request a promotion must not choose the model that grades it. The judge is bound by an administrator for the whole organisation."
        >
          judge — not choosable here
        </Chip>
      )}
      <span className="ml-auto flex items-center gap-2">
        <span className="font-mono text-[11px] text-ink-600">
          {slot.bound?.model?.model_name ?? slot.org_default ?? '—'}
        </span>
        <Badge
          tone={tone as any}
          title={
            from === 'fallback'
              ? `Nothing is bound. This step degrades to: ${slot.degrades_to ?? 'a deterministic path'}`
              : from === 'org'
                ? 'Resolving from the organisation-wide slot mapping in the Catalogue.'
                : `Resolving from this ${from}'s own choice.`
          }
        >
          {from}
        </Badge>
      </span>
    </div>
  )
}
