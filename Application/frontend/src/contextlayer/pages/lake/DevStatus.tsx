import { useEffect, useState } from 'react'
import { Check, Package, RefreshCw } from 'lucide-react'
import { api, type HelixError } from '../../lib/api'
import { Chip, ErrorNote, cx } from '../../components/ui'

/**
 * Dev, reported — not gated.
 *
 * **Why this replaced a gate.** Approving the Atlas already compiles the Dev
 * pack and publishes it: `approve_atlas` is documented as "Settle → apply →
 * compile → publish, as one act with one reason" and sets `dev_published_at`
 * itself. The Release screen then offered a second, standalone "publish to Dev"
 * gate over the same body of work — the fourth consecutive approval asked of
 * the same person in the same sitting, which the backend's own design note
 * argues nobody reads: *"they click it to reach the thing they were actually
 * trying to do, which is test the product."*
 *
 * **And it was lying while it did so.** The old panel held its pack in
 * `useState(null)` and never fetched on mount, so a product that had already
 * compiled AND published rendered "Nothing compiled yet." The endpoint that
 * answers the question existed and had no callers.
 *
 * So Dev is a STATE here, shown, with the compile still reachable. Releasing is
 * what the rest of this screen is for, and a release means UAT.
 */
export function DevStatus({
  productId,
  method,
  onChanged,
}: {
  productId: string
  /** The product's compilation method. Decides what the Dev gate IS — see the
   *  note above about why OKF needs no publish button and a graph product does. */
  method?: string
  onChanged?: () => void
}) {
  const [state, setState] = useState<any>(null)
  const [error, setError] = useState<HelixError | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<string | null>(null)

  // IT CLEARS ITSELF. A confirmation that stays on screen stops being one --
  // by the third recompile nobody can tell whether it refers to this run or
  // the last. Cleared here rather than by a timer inside `recompile`, so the
  // countdown restarts whenever a newer success replaces it.
  useEffect(() => {
    if (!done) return
    const t = setTimeout(() => setDone(null), 4000)
    return () => clearTimeout(t)
  }, [done])
  const [publishing, setPublishing] = useState(false)

  // A GRAPH PRODUCT HAS NO ATLAS TO APPROVE.
  //
  // The note above explains why the standalone publish gate was removed: for
  // OKF, `approve_atlas` compiles AND publishes, so a second button was the
  // fourth approval asked of the same person in one sitting. None of that is
  // true here. Nothing in the Neo4j pipeline sets `dev_published_at`, so a
  // fully built, releasable graph sat at Draft for ever while the banner told
  // its owner to approve something their method does not have.
  //
  // The gate that is redundant for OKF is the only one this method has.
  const isGraph = method === 'neo4j_graphrag'

  async function load() {
    try {
      setState(await api.readinessFor(productId))
      setError(null)
    } catch (e) {
      setError(e as HelixError)
    }
  }

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [productId])

  async function publishToDev() {
    setPublishing(true)
    setError(null)
    try {
      // Advisories are acknowledged by publishing: the checks are on screen
      // above this button, and a second dialog listing them again is the
      // ceremony the OKF note argues nobody reads. Blocking failures are NOT
      // acknowledgeable and the server refuses them regardless.
      await api.devPublishProduct(productId, {
        reason: 'Graph built from the frozen ontology and published to Dev.',
        acknowledged: state?.readiness?.advisories ?? [],
      })
      await load()
      onChanged?.()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setPublishing(false)
    }
  }

  async function recompile() {
    setBusy(true)
    setError(null)
    try {
      await api.compileDevPackFor(productId)
      await load()
      onChanged?.()
      // SAY IT HAPPENED. A recompile that succeeds changes a digest most
      // people are not looking at, so the button went from "Recompiling…"
      // back to "Recompile" and nothing else moved -- indistinguishable from
      // a click that missed. Success only: a FAILURE still lands in the
      // `ErrorNote` below, where its cause and remedy can be read at leisure
      // rather than fading out after four seconds.
      setDone('Recompiled successfully.')
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const digest: string | undefined = state?.manifest_digest
  const published: string | undefined = state?.published_at
  const at = published ? new Date(published).toLocaleString() : null

  return (
    <div className="rounded-xl border border-ink-900/[0.08] bg-white px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Package size={15} className="shrink-0 text-ink-400" />
        <span className="font-display text-[13.5px] font-bold text-ink-900">Dev</span>

        {published ? (
          <>
            <Chip title="Published by the Atlas approval, which compiles and publishes as one act.">
              at Dev
            </Chip>
            <span className="text-[12px] text-ink-500">
              {state.concept_count} concepts · {state.token_estimate} tokens
            </span>
            {digest && (
              <span className="font-mono text-[11.5px] text-ink-400">{digest.slice(0, 10)}</span>
            )}
            {at && <span className="text-[11.5px] text-ink-400">{at}</span>}
          </>
        ) : (
          // NOTHING FOR AN UNPUBLISHED OKF PRODUCT. It read "Not published yet
          // — approve the Atlas to compile and publish", which is the state the
          // whole row already shows (no chip, no digest, no date) followed by
          // an instruction pointing at a different tab. The Recompile button is
          // to its right and the Release track is directly below; a sentence
          // between them saying to go somewhere else is a detour, not a status.
          //
          // The GRAPH variants stay: those name a step that is genuinely not
          // visible from here — the ontology has to be frozen and the graph
          // built before there is anything to pack.
          (!state || isGraph) && (
            <span className="text-[12px] text-ink-500">
              {!state
                ? 'Reading…'
                : state.manifest_digest
                  ? 'Built and packed — publish it to Dev to make it available.'
                  : 'Not packed yet — freeze the ontology and build the graph first.'}
            </span>
          )
        )}

        {/* Offered to a graph product only. For OKF the Atlas approval already
            published, and the note at the top of this file is about why a
            second button there is noise rather than a control. */}
        {isGraph && !published && state?.manifest_digest && (
          <button
            onClick={publishToDev}
            disabled={publishing || state?.readiness?.can_publish === false}
            title={
              state?.readiness?.can_publish === false
                ? `Blocked: ${(state?.readiness?.blocking_failures ?? []).join(', ')}`
                : 'Compile is done — make this pack available at Dev.'
            }
            className={cx(
              'btn btn-brand !px-2.5 !py-1 !text-[11.5px]',
              (publishing || state?.readiness?.can_publish === false) && 'opacity-50',
            )}
          >
            <Package size={12} className="mr-1" />
            {publishing ? 'Publishing…' : 'Publish to Dev'}
          </button>
        )}

        {/* BESIDE THE BUTTON THAT EARNED IT. A confirmation in a corner of the
            screen makes the reader look away from the thing they just pressed
            to find out whether it worked. `ml-auto` moves here so the pair
            travels to the right edge together. */}
        {done && (
          <span
            className="ml-auto flex items-center gap-1 text-[11.5px] font-medium text-ok"
            role="status"
          >
            <Check size={12} />
            {done}
          </span>
        )}

        <button
          onClick={recompile}
          disabled={busy}
          className={cx('btn btn-light !px-2.5 !py-1 !text-[11.5px]', !done && 'ml-auto',
                        busy && 'opacity-50')}
        >
          <RefreshCw size={12} className={cx('mr-1', busy && 'animate-spin')} />
          {busy ? 'Recompiling…' : 'Recompile'}
        </button>
      </div>

      {/* NO SENTENCE HERE, AND NONE BELOW EITHER NOW.
          "Dev is this product's current draft…" was printed twice on one
          screen — this banner and the Release track's own Dev row — so it was
          dropped here and kept there. The Dev row has since gone too, which
          leaves this bar as the only place the stage is named: the word
          beside the icon, and the digest next to it. That is the whole fact,
          said once. */}

      {error && <ErrorNote error={error} />}
    </div>
  )
}
