import { useState } from 'react'
import { ArrowRight, Check, GitCommitVertical, Loader2, ShieldCheck, Snowflake } from 'lucide-react'
import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, ErrorNote, Gate, Section, cx, stageLabel } from '../../components/ui'

/**
 * Dev → UAT → Prod.
 *
 * The stored stage is `test`; UAT is what it is called everywhere a person
 * reads it. Releasing a product means cutting its first UAT version — Dev is
 * the working state, not a release, and Prod is promoted from Operations.
 *
 * The screen makes two things visible that are easy to state and easy to lose:
 *
 * **Dev is not a version.** It renders as a state on the product, above the
 * version list, labelled as the Lake itself. Showing it as an empty version row
 * would teach exactly the wrong model.
 *
 * **Maker ≠ checker is shown, not just enforced.** When you froze the
 * candidate, the promote control is replaced by a sentence explaining that a
 * second person must look — *static text, never a disabled button*. A disabled
 * button with no explanation reads as a broken product; a sentence teaches the
 * rule. The server refuses regardless, because the UI only reflects.
 */
/**
 * Refusals this screen can state in one line, keyed by the server's code.
 *
 * Only refusals the person can clear themselves belong here: the short form
 * drops the remediation, so anything whose answer is "ask somebody" or "raise
 * it" must keep the full note.
 */
const SHORT_MESSAGE: Record<string, string> = {
  'release.dev_pack_absent': 'Compile issue — press Recompile above, then publish.',
}

export function ReleaseTrack({ productId }: { productId: string }) {
  //: Separate from `reason`: promoting and submitting are different acts with
  //: different audiences, and sharing one box makes the second inherit the
  //: first's words.
  const [submitReason, setSubmitReason] = useState('')
  const { data, error, loading, reload } = useApi<any>(() => api.versionsFor(productId), [productId])
  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState<HelixError | null>(null)
  const [reason, setReason] = useState('')

  const versions: any[] = data?.versions ?? []
  const candidate = versions.find((v) => v.stage === 'uat' && !v.approved_at)

  //: WHAT IS STILL IN FLIGHT, not what has already shipped.
  //:
  //: This listed every version the product ever had, and once a product had
  //: shipped twice the panel was mostly a changelog: `v2 prod serving`, `v1
  //: prod`, neither with an action anybody takes here. Operations already
  //: lists released versions per stage, per row, with the controls that act on
  //: them — so this was a second, worse copy of that screen underneath the one
  //: control this screen actually owns.
  //:
  //: A promoted version is done. Everything before that is not: a `test`
  //: candidate still needs submitting, and a `uat` one is waiting on somebody.
  //: Those rows carry the only controls for those states and stay.
  const track = versions.filter((v) => !v.promoted_at)

  //: WHERE IT STANDS TODAY — one line, not the changelog.
  //:
  //: Hiding every promoted version was right about the changelog and wrong
  //: about this: a product whose versions have ALL shipped showed a Release
  //: tab with nothing but "Dev" and a Publish button, so the screen that owns
  //: releasing said the product had never been released. Both of `product
  //: demo`'s versions are in Prod and the tab was empty.
  //:
  //: The SERVING one, falling back to the newest promoted — a version that was
  //: promoted and then superseded is still the last thing that happened to
  //: this product, and "nothing" is a worse answer than "v1, superseded".
  //: Sorted by the number rather than the string: `v10` sorts below `v9`
  //: lexically, so the tenth release would file itself in the middle.
  const released = versions
    .filter((v) => v.promoted_at)
    .sort((a, b) => Number(String(b.version ?? 'v0').slice(1))
                  - Number(String(a.version ?? 'v0').slice(1)))
  const latest = released.find((v) => v.serving) ?? released[0]

  async function act(kind: string, fn: () => Promise<any>) {
    setBusy(kind)
    setActionError(null)
    try {
      await fn()
      setReason('')
      reload()
    } catch (e) {
      setActionError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }


  return (
    <Section
      title="Release track"
      icon={<GitCommitVertical size={15} />}
    >
      {loading && <div className="skeleton h-20 w-full" />}
      {error && <ErrorNote error={error} />}
      {actionError && (
        <div className="mb-4">
          {/* SHORT, WHEN THE PERSON CAN FIX IT THEMSELVES.
              `release.dev_pack_absent` rendered as a six-line amber panel —
              code, reason chip, two sentences of message, remediation and a
              correlation id — directly above the Recompile button that
              resolves it. All of that is right for a refusal somebody has to
              escalate and wrong for one they clear with a click.

              MAPPED HERE, NOT RENAMED ON THE SERVER. The typed error is an API
              contract with its own callers; what changes is how this screen
              says it. Anything not in the map keeps the full note, because an
              unfamiliar refusal is exactly the one worth reading in full. */}
          <ErrorNote
            error={actionError}
            compact={actionError.code in SHORT_MESSAGE}
            message={SHORT_MESSAGE[actionError.code]}
          />
        </div>
      )}

      {data && (
        <div className="space-y-4">
          {/* Dev — a state, not a row. */}
          <div className="rounded-xl border border-ink-900/[0.08] bg-paper-50 p-4">
            {/* NO DEV IDENTITY ROW. The bar directly above this panel already
                says "Dev" and carries the same digest, so the label, the chip
                and the hash were the third and fourth tellings of one fact.
                What is left in this box is the only thing here that DOES
                something: cutting a candidate. */}
            {!candidate && (
              <div className="mt-3 space-y-2">
                <input
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Why are you cutting a candidate? Recorded on the ledger."
                  className="field-input w-full text-[12.5px]"
                />
                {/* ONE BUTTON, ONE ACT. Freezing and submitting were two
                    controls and the first was labelled for the second — you
                    pressed "Release to UAT", got a candidate, and then had to
                    find a submit button you thought you were past.
                    They are one act now, and the SERVER decides what it means
                    per role: whoever holds the approval capability lands the
                    candidate at UAT directly; a Creator's goes to the
                    workspace's admin queue. The screen does not branch on
                    role, so it cannot disagree with the guard. */}
                <button
                  className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                  disabled={reason.trim().length < 8 || busy === 'publish'}
                  onClick={() =>
                    act('publish', async () => {
                      const cut: any = await api.freezeCandidate(productId, { reason })
                      // The freeze succeeded; a failure here leaves a real
                      // candidate behind, which the candidate row below then
                      // offers to submit on its own. Nothing is stranded.
                      return api.submitVersionForUat(cut.id, { reason })
                    })
                  }
                >
                  {busy === 'publish' ? (
                    <Loader2 size={13} className="animate-spin" />
                  ) : (
                    <Snowflake size={13} />
                  )}
                  Publish to UAT
                </button>
              </div>
            )}
          </div>

          {track.map((v) => {
            const pending = Boolean(v.pending_approval)
            const unapproved = v.stage === 'uat' && !v.approved_at
            //: WHAT THIS VERSION IS WAITING FOR, in the words of the person
            //: reading it. One line replaces three explanatory blocks: the
            //: state and the control beside it say between them what the prose
            //: was spelling out.
            const state = pending
              ? 'waiting on approval'
              : unapproved
                ? 'frozen — not submitted'
                //: NAMES THE SCREEN THAT OWNS THE NEXT STEP. "ready for Prod"
                //: read as an invitation on a row that has no button, which is
                //: the shape of a control somebody reports as broken.
                : 'approved — promote it from Operations'
            return (
              <div
                key={v.id}
                className={cx(
                  'flex flex-wrap items-center gap-2 rounded-xl border px-4 py-3',
                  unapproved
                    ? 'border-warn/30 bg-warn/[0.05]'
                    : 'border-ok/25 bg-ok/[0.04]',
                )}
              >
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{ background: unapproved ? '#B26A00' : '#1F3A5F' }}
                />
                <span className="font-display text-[14px] font-bold text-ink-900">
                  {v.version}
                </span>
                <Badge tone={v.stage === 'prod' ? 'info' : 'warn'}>
                  {stageLabel(v.stage)}
                </Badge>
                {unapproved && <Badge tone="warn">candidate</Badge>}
                <span className="text-[11.5px] text-ink-500">{state}</span>

                {/* THE ONE CONTROL THIS VERSION HAS, on the right. A version in
                    flight has exactly one next move, and which one depends only
                    on whether it has been approved. */}
                {unapproved && !pending && (
                  <div className="ml-auto flex items-center gap-2">
                    <input
                      value={submitReason}
                      onChange={(e) => setSubmitReason(e.target.value)}
                      placeholder="Why is this fit for UAT?"
                      className="field-input w-56 text-[12px]"
                    />
                    <Gate action="release.request">
                      <button
                        className="btn btn-brand !px-3 !py-1.5 !text-[12px]"
                        disabled={submitReason.trim().length < 8 || busy === 'submit'}
                        onClick={() =>
                          act('submit', () =>
                            api.submitVersionForUat(v.id, { reason: submitReason }),
                          )
                        }
                      >
                        {busy === 'submit' ? (
                          <Loader2 size={13} className="animate-spin" />
                        ) : (
                          <ShieldCheck size={13} />
                        )}
                        Submit for approval
                      </button>
                    </Gate>
                  </div>
                )}

              </div>
            )
          })}

          {/* WHERE THE REST WENT. A promoted version is done, and Operations
              lists every released version per stage with the controls that act
              on them. This line answers "where does this product stand"
              without being a second copy of that screen. */}
          {latest && (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-brand-200 bg-brand-50/60 px-4 py-3">
              {/* PWC ORANGE, not the deep blue. `#1F3A5F` was carried over
                  from the stage dots in the version list, where it separated
                  Prod from UAT's amber. There is one line here and nothing to
                  separate it from, so the colour was doing no work and was the
                  one non-brand accent on the screen. */}
              <span className="h-2.5 w-2.5 rounded-full bg-brand-500" />
              <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-brand-700">
                Last published
              </span>
              <span className="font-display text-[14px] font-bold text-ink-900">
                {latest.version}
              </span>
              {/* NO `serving` BADGE. `latest` already resolves to the serving
                  version where there is one, so the badge restated what the
                  label says — and its absence on a superseded version read as
                  a fault rather than as a fact. "Last published" is true of
                  both, which is why it replaced them. */}
              <Badge tone="brand">{stageLabel(latest.stage)}</Badge>
              <span className="ml-auto font-mono text-[10.5px] text-ink-400">
                {String(latest.promoted_at ?? '').slice(0, 10)}
              </span>
            </div>
          )}
        </div>
      )}
    </Section>
  )
}
