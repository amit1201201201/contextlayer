import { useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowRight,
  ArrowUp,
  Share2,
  RadioTower,
  Rocket,
  RotateCcw,
  Users,
} from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import { api, useApi } from '../../lib/api'
import { ShareDialog } from '../../components/ShareDialog'
import { useCapability, useCapabilityMap } from '../../lib/capabilities'
import {
  Badge,
  Chip,
  Empty,
  ErrorNote,
  Gate,
  Loading,
  PageHeader,
  Section,
  Segmented,
  cx,
} from '../../components/ui'
import {
  BrandBand,
  FilterBar,
  SelectFilter,
  InsightNote,
  MiniTable,
  type MiniColumn,
} from '../../components/patterns'
import {
  CREATED_WINDOWS, createdDate, withinCreated, type CreatedWindow,
} from '../../../shared/created'

/**
 * Operations — where releases are made and live products are run.
 *
 * The distinction this area exists to keep sharp: **publish is not share.**
 * Publishing changes *content state* — this version is fit to serve. Sharing
 * changes *audience* — this named consumer may read it. Two approvals on two
 * risk axes, and a consumer added months later can never ride the original
 * publish approval.
 *
 * ── The two panels of prose that used to close this page ──────────────────
 * Rollback carried two paragraphs and nothing else — no figure, no control, no
 * object. It was a policy note filed under a screen about running software,
 * which is where policy notes go to be scrolled past. The policy is unchanged
 * and lives here:
 *
 * · Rolling back re-points the product's current Prod version to a previous
 *   signed tag — a single-column update, no recompile, and the previous version
 *   never stopped serving.
 * · It runs on the **expedited lane**: a Workspace Admin alone, loudly
 *   ledgered, with a mandatory post-hoc review inside 48 hours. Emergencies get
 *   a path, not an exemption.
 * · A grant confers READ authority only. It never implies authority to write,
 *   send, trigger or transact — the response envelope says so on every answer,
 *   and an acting system cites the answer's ledger id as its own provenance.
 */
//: Draft -> Dev -> UAT -> Prod. Defined once: the column sorts by it, the
//: filter enumerates it, and a second copy is how the two come to disagree
//: about what order the stages go in.
//:
//: `uat` is the label for the stored stage `test`. Adding a real domain value
//: would reach the stage CHECK, the grant-stage regex, the PEP's stage
//: matching, the promotion guard and `_next_version` -- to say a different
//: word on one screen.
const STAGE_ORDER = ['draft', 'dev', 'uat', 'prod'] as const

//: THE RELEASE CONSOLE SHOWS TWO STAGES, matching the Agent Control Panel.
//:
//: `STAGE_ORDER` above still holds all four — the Stage column sorts by it and
//: a product genuinely occupies Draft or Dev — but this screen is about what is
//: SERVING or about to. Chosen deliberately, with the consequence understood:
//: a product at Draft or Dev appears under neither tab and is reached from
//: Lakes instead. The counters say how many are out of view rather than
//: leaving the reader to infer it from a total that does not add up.
const CONSOLE_STAGES = ['uat', 'prod'] as const
const STAGE_LABEL: Record<string, string> = {
  draft: 'Draft',
  dev: 'Dev',
  uat: 'UAT',
  prod: 'Prod',
}


/**
 * Product Pulse, across every lake.
 *
 * A product's own Pulse tab answers "is THIS product fresh". An operator's
 * question is "which of my thirty need me", and answering that by opening
 * thirty tabs is how the one waiting for approval waits a week.
 *
 * Sorted by who is waiting on a person, not by name: `awaiting_approval` first,
 * then `failed`, then by when each is next due. A list ordered alphabetically
 * puts the one decision somebody has to make wherever the alphabet happens to
 * leave it.
 */
function PulseFleet() {
  const { data, error, reload } = useApi<any>(() => api.pulseFleet(), [])
  const products: any[] = data?.products ?? []
  const counts = data?.counts ?? {}

  if (error) return <ErrorNote error={error} />

  return (
    <Section
      title="Context Pulse"
      icon={<RadioTower size={15} />}
      sub="Products that refresh themselves as their sources move. A refresh is the same version with newer content — no version is cut."
      bodyClass={products.length ? 'p-0' : undefined}
      right={
        <div className="flex items-center gap-1.5">
          {counts.awaiting_approval > 0 && (
            <Chip title="Waiting on a person before the refreshed bundle can serve.">
              {counts.awaiting_approval} awaiting approval
            </Chip>
          )}
          {counts.blocked > 0 && (
            <Chip title="Waiting on identity questions before the rebuild can finish.">
              {counts.blocked} need answers
            </Chip>
          )}
          {counts.failed > 0 && (
            <Chip title="The last refresh did not finish; its changes are still pending.">
              {counts.failed} failed
            </Chip>
          )}
          <Chip>{counts.enabled ?? 0} of {counts.configured ?? 0} on</Chip>
        </div>
      }
    >
      {products.length === 0 ? (
        <Empty
          title="No product has a Pulse policy yet."
          detail="Open a product's Pulse tab to set how often it should refresh itself."
        />
      ) : (
        <div className="overflow-x-auto" data-testid="pulse-fleet">
          <table className="w-full text-[12px]">
            <thead>
              <tr className="border-b border-ink-900/10 bg-ink-50/60 text-left text-[10.5px] uppercase tracking-wide text-ink-500">
                <th className="px-3 py-2">Product</th>
                <th className="px-3 py-2">Lake</th>
                <th className="px-3 py-2">Schedule</th>
                <th className="px-3 py-2">Last run</th>
                <th className="px-3 py-2">Next</th>
                <th className="px-3 py-2" />
              </tr>
            </thead>
            <tbody>
              {products.map((p) => {
                const run = p.run ?? {}
                const waiting = run.state === 'awaiting_approval'
                  || run.state === 'blocked'
                return (
                  <tr
                    key={p.product_id}
                    className={cx(
                      'border-b border-ink-900/[0.06]',
                      waiting && 'bg-amber-50/50',
                    )}
                  >
                    <td className="px-3 py-2 font-semibold text-ink-900">
                      {p.product_name}
                    </td>
                    <td className="px-3 py-2 text-ink-600">{p.lake_name ?? '—'}</td>
                    <td className="px-3 py-2 text-ink-700">
                      {!p.enabled ? (
                        <span className="text-ink-400">off</span>
                      ) : p.trigger_mode === 'interval' ? (
                        `every ${p.interval_days} day(s)`
                      ) : p.trigger_mode === 'cron' ? (
                        <span className="font-mono text-[10.5px]">{p.cron}</span>
                      ) : (
                        p.trigger_mode
                      )}
                    </td>
                    <td className="px-3 py-2">
                      {run.state ? (
                        <Badge
                          tone={
                            run.state === 'awaiting_approval'
                            || run.state === 'blocked' ? 'warn'
                              : run.state === 'failed' ? 'danger'
                              : run.state === 'complete' ? 'ok'
                              : 'info'
                          }
                        >
                          {String(run.state).replace(/_/g, ' ')}
                        </Badge>
                      ) : (
                        <span className="text-ink-400">never</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-ink-600">
                      {p.next_run_at
                        ? new Date(p.next_run_at).toLocaleString()
                        : <span className="text-ink-400">—</span>}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Link
                        to={`/products/${p.product_id}/pulse`}
                        className={cx(
                          'inline-flex items-center gap-1 text-[11.5px] font-semibold',
                          waiting ? 'text-brand-700' : 'text-ink-600 hover:text-ink-900',
                        )}
                      >
                        {waiting ? 'Review' : 'Open'} <ArrowRight size={11} />
                      </Link>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  )
}


//: WHICH VERSION THIS TAB IS ABOUT.
//:
//: A product has ONE `stage` — `_stage` resolves it with Prod winning — and
//: filtering the tabs on that was wrong the moment a product had two versions
//: at once. Cut 0.2.0 to UAT while 0.1.0 serves Prod and the product resolves
//: to "prod", so it vanished from the UAT tab entirely: the candidate awaiting
//: promotion was invisible on the screen whose job is to promote it.
//:
//: A product therefore appears under EVERY tab it genuinely occupies. Both, in
//: that example — Prod is still serving 0.1.0 and hiding it there would be the
//: same lie pointed the other way — and each row shows the version that tab is
//: about, not the product's whole history.
function versionsAt(p: any, stage: 'uat' | 'prod'): any[] {
  const versions: any[] = p.versions ?? []
  const at =
    stage === 'prod'
      ? versions.filter((v) => v.stage === 'prod')
      // APPROVED ONLY. A decision was taken, or the version does not belong on
      // a console whose job is to run and serve.
      //
      // THE TEST IS `approved_at`, NOT THE STAGE. This read `stage === 'uat'`,
      // which expressed the rule correctly only while a frozen candidate sat
      // at `test`. Once both states became `uat` — one environment, two
      // states — the same expression started admitting candidates, and the
      // rule below reverted itself without a line changing.
      //
      // It also mislabelled the request: the Move column reads Pending from
      // ANY open request on the version, so a candidate awaiting the UAT gate
      // rendered "Pending" under "Move UAT to Prod" — a Prod promotion nobody
      // had asked for.
      //
      // An admin publishing their own work is unaffected: they hold the
      // approval capability, so `submit_for_uat` lands the version approved
      // and it appears here immediately. Only work that genuinely awaits
      // somebody else is hidden, which is the point — and the banner above
      // still counts it, so nobody thinks their publish vanished.
      : versions.filter((v) => v.stage === 'uat' && v.approved_at && !v.promoted_at)
  // Newest first, by the number rather than the string: `v10` sorts below `v9`
  // lexically, so the tenth release would file itself in the middle.
  return [...at].sort(
    (a, b) => Number(String(b.version ?? 'v0').slice(1)) -
              Number(String(a.version ?? 'v0').slice(1)),
  )
}

//: THE ONE THAT IS SERVING. Every prod version is at `prod`; exactly one is
//: pointed at by `current_prod_version_id`, and that is the difference between
//: "was in production" and "is".
const isServing = (p: any, v: any) => v.id === p.current_prod_version_id

function versionAt(p: any, stage: 'uat' | 'prod') {
  // Prefer the serving one when asking for a single representative — used by
  // the off-console count and by the promote control.
  const at = versionsAt(p, stage)
  return at.find((v) => isServing(p, v)) ?? at[0]
}

/** How many products this console shows at each stage, for the dashboard.
 *
 *  Exported so the tile and the tab count by ONE rule. `stage_of` on
 *  `dashboard/estate` gives a product a single stage; this console gives it
 *  every stage it genuinely occupies, so a product serving Prod with a new UAT
 *  candidate is in both — and the two would otherwise disagree. */
export function releaseStageCounts(products: any[]) {
  let uat = 0
  let prod = 0
  let offConsole = 0
  for (const p of products) {
    const inUat = Boolean(versionAt(p, 'uat'))
    const inProd = Boolean(versionAt(p, 'prod'))
    if (inUat) uat += 1
    if (inProd) prod += 1
    if (!inUat && !inProd) offConsole += 1
  }
  return { uat, prod, offConsole }
}

export function Operations() {
  const { data, error, loading, reload } = useApi<any>(() => api.products(), [])
  const navigate = useNavigate()
  const [q, setQ] = useState('')
  //: UAT first, as the Agent Control Panel opens. "What is waiting to go live"
  //: is the question somebody opens this screen holding. `?stage=` overrides it
  //: so the dashboard can link at the tab whose number it just showed.
  const [params, setParams] = useSearchParams()
  const [stage, setStageState] = useState<'uat' | 'prod'>(
    params.get('stage') === 'prod' ? 'prod' : 'uat',
  )
  const setStage = (next: 'uat' | 'prod') => {
    setStageState(next)
    setParams((prev) => {
      const p = new URLSearchParams(prev)
      p.set('stage', next)
      return p
    }, { replace: true })
  }
  const [sharing, setSharing] = useState<any | null>(null)
  // THE MENU IS POSITIONED IN VIEWPORT COORDINATES, not relative to its cell.
  // The card that holds this table is `overflow-hidden`, so an absolutely
  // positioned dropdown is clipped at the table's edge — the last row's menu
  // lost its own description. Anchoring to the button's rect and rendering
  // `fixed` escapes every ancestor's overflow.
  const [shareMenu, setShareMenu] = useState<
    { id: string; top: number; right: number } | null
  >(null)
  const [created, setCreated] = useState<CreatedWindow>('any')
  const [promoting, setPromoting] = useState<string | null>(null)
  const [promoteError, setPromoteError] = useState<any>(null)

  /**
   * UAT -> Prod, from the console that runs releases.
   *
   * Four eyes is still the default: the server compares the freezer against
   * the promoter. When they are the same person it no longer refuses -- it
   * records `self_approved` on the version -- so a single operator can ship
   * and the row still says how it was approved.
   */
  //: Stopping and starting are the same act in two directions, so one handler.
  //: A stop states WHY — the person who finds a product stopped is never the
  //: person who stopped it, and the table's CHECK refuses the row without one.
  const [switching, setSwitching] = useState<string | null>(null)
  async function toggleServing(p: any) {
    setSwitching(p.id)
    setPromoteError(null)
    try {
      if (p._v.serving_suspended) {
        await api.startVersion(p._v.id)
      } else {
        await api.stopVersion(p._v.id, {
          reason: `Stopped ${p._v.version} from the Operations release console.`,
        })
      }
      reload()
    } catch (e) {
      setPromoteError(e)
    } finally {
      setSwitching(null)
    }
  }

  //: A CREATOR ASKS; AN APPROVER MOVES. Same button, two acts, because from
  //: the Creator's side it is the same intention — "this should go live" — and
  //: making them find a differently-named control to express it is how the
  //: request path goes unused.
  // THE SERVER'S QUESTION, NOT A DIFFERENT ONE.
  //
  // This asked for `product.promote.prod`, the raw catalogue capability. The
  // endpoint is guarded by `release.prod`, which ALSO accepts
  // `promotion.approve` — so a Workspace Admin, who holds the second and not
  // the first, was refused by the screen and allowed by the API. The toggle
  // rendered "CAPABILITY_NOT_HELD" for somebody the server would have let
  // through.
  //
  // These two names ARE `MANAGEMENT_CAPABILITIES["release.prod"]`, and
  // `test_the_prod_gate_matches_the_console` fails if they drift apart.
  const prodCaps = useCapabilityMap(['product.promote.prod', 'promotion.approve'])
  const canPromote =
    prodCaps['product.promote.prod']?.allowed || prodCaps['promotion.approve']?.allowed
  // WHO MAY SHARE. Not the Creator: sharing hands an outside agent a credential
  // against governed meaning, which is a different act from building the
  // meaning or asking for it to be released. Agent Builder draws the same line
  // — a developer cannot share an agent.
  //
  // The column is hidden rather than disabled. A control that is visible and
  // refuses is an invitation to ask why, every time; one that is absent says
  // "not your job" without a conversation.
  const canShare = useCapability('grant.manage').allowed
  async function requestProd(p: any) {
    setPromoting(p.id)
    setPromoteError(null)
    try {
      await api.requestProd(p._v.id, {
        reason: `Requested promotion of ${p._v.version} to Prod from Operations.`,
      })
      reload()
    } catch (e) {
      setPromoteError(e)
    } finally {
      setPromoting(null)
    }
  }

  async function promote(p: any) {
    setPromoting(p.id)
    setPromoteError(null)
    try {
      // THE ROW'S VERSION, like `requestProd` beside it. This promoted the
      // product's `candidate_version_id`, which with two versions in the UAT
      // column could be the OTHER one — an admin pressing Move on the v1 row
      // would have sent v2 to Prod and been told it worked.
      await api.promoteVersion(p._v.id, {
        reason: `Promoted ${p._v.version} to Prod from Operations.`,
      })
      reload()
    } catch (e) {
      setPromoteError(e)
    } finally {
      setPromoting(null)
    }
  }
  const [sort, setSort] = useState<{ key: string; dir: 'asc' | 'desc' }>({ key: '', dir: 'desc' })

  // The endpoint returns a bare array; older shapes wrapped it.
  const products: any[] = Array.isArray(data) ? data : (data?.products ?? [])


  //: FROZEN BUT NOT YET DECIDED. Hidden from the UAT tab on purpose, and the
  //: empty state has to say so — a Creator who has just published would
  //: otherwise see nothing and conclude the publish failed.
  const awaitingApproval = products.reduce(
    (n: number, p: any) =>
      n + (p.versions ?? []).filter(
        (v: any) => v.stage === 'uat' && !v.approved_at,
      ).length,
    0,
  )

  //: How many products the console is NOT showing. Derived, never stored.
  const offConsole = products.filter(
    (p: any) => !versionAt(p, 'uat') && !versionAt(p, 'prod'),
  ).length

  // A ROW IS A VERSION, not a product.
  //
  // It was one row per product showing the serving version, so a product that
  // had shipped twice rendered v2 and v1 was nowhere — promoting looked like it
  // had OVERWRITTEN the previous release. Nothing was overwritten: both rows
  // are in the database at `stage = 'prod'`, and only `current_prod_version_id`
  // moved. The console was hiding history it already had.
  //
  // So each version at the tab's stage gets its own line, newest first, and the
  // one Prod actually serves is marked. `rowKey` carries both ids because a
  // product now appears more than once and its id alone no longer identifies a
  // row.
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return products
      .filter((p) => {
        if (!withinCreated(p.created_at, created)) return false
        if (!needle) return true
        return (
          p.name?.toLowerCase().includes(needle) ||
          p.key?.toLowerCase().includes(needle) ||
          p.lake?.toLowerCase().includes(needle)
        )
      })
      .flatMap((p) =>
        versionsAt(p, stage).map((v) => ({ ...p, _v: v, _rowId: `${p.id}:${v.id}` })),
      )
  }, [products, q, stage, created])

  const columns: MiniColumn<any>[] = [
    {
      key: 'name',
      header: 'Product',
      // THE WIDEST VALUE ON THE ROW, and the one people scan by. Under
      // `equalColumns` it got the same share as Created, so every product
      // name truncated to "first_product_d…" while a date sat in the same
      // width with room to spare.
      width: '18%',
      sortValue: (p) => p.name ?? '',
      // THE NAME ONLY. The key was printed beneath it, and for every product
      // in this deployment it is the name again with the spaces swapped for
      // underscores — "product demo" over "product_demo". It earns its place
      // when the two genuinely differ, and does not when it reads as the row
      // saying the same thing twice. `title` keeps it reachable for the case
      // where somebody needs the exact key for an API call.
      cell: (p) => (
        <div className="min-w-0 truncate font-semibold text-ink-900" title={p.key}>
          {p.name}
        </div>
      ),
    },
    {
      key: 'lake',
      header: 'Lake',
      width: '12%',
      sortValue: (p) => p.lake ?? '',
      cell: (p) => <span className="text-ink-600">{p.lake}</span>,
    },
    {
      // WHO OWNS IT. The console lists other people's products, and "who do I
      // talk to about this" is the question that follows every row. Resolved
      // server-side from `platform_principals` — the logging-in identity —
      // because `owner_user_id` is a principal id and joining
      // `platform_persons` returns NULL for everybody.
      //
      // A product created before ownership was recorded carries NULL and
      // renders as a dash, not an empty cell that reads as a failed lookup.
      key: 'owner',
      header: 'Owner',
      sortValue: (p) => p.owner ?? '',
      cell: (p) =>
        p.owner_name || p.owner_email ? (
          <div className="min-w-0">
            <div className="truncate text-ink-700">{p.owner_name ?? p.owner_email}</div>
            {/* The email only when there is also a name to distinguish it from
                — printing the address twice is noise, not detail. */}
            {p.owner_name && p.owner_email && (
              <div className="truncate text-[10.5px] text-ink-400">({p.owner_email})</div>
            )}
          </div>
        ) : (
          <span className="text-[11.5px] text-ink-300">—</span>
        ),
    },
    {
      // WHOSE WORKSPACE. This console spans every lake an operator can see,
      // and a lake name alone does not say which part of the firm owns it.
      // NULL is a real state — a product placed before workspaces were
      // required — so it renders as a dash rather than an empty cell that
      // reads as a failed lookup.
      key: 'workspace',
      header: 'Workspace',
      width: '10%',
      sortValue: (p) => p.workspace ?? '',
      cell: (p) =>
        p.workspace ? (
          <span className="text-ink-600">{p.workspace}</span>
        ) : (
          <span className="text-[11.5px] text-ink-300">—</span>
        ),
    },
    {
      key: 'created',
      header: 'Created',
      // A date and a time. It cannot use more and should not hold it.
      width: '10%',
      sortValue: (p) => p._v?.frozen_at ?? p.created_at ?? '',
      cell: (p) =>
        // THE VERSION'S OWN MOMENT. This read the PRODUCT's `created_at`, so
        // two rows of the same product printed the same timestamp twice and the
        // column said nothing about the releases it sat beside.
        (p._v?.frozen_at ?? p.created_at) ? (
          <div className="min-w-0">
            <div className="text-ink-600">
              {new Date(p._v?.frozen_at ?? p.created_at).toLocaleDateString(undefined, {
                day: 'numeric', month: 'short', year: 'numeric',
              })}
            </div>
            {/* WITH THE TIME. Two releases on the same day are exactly when
                somebody reads this column, and a date alone cannot separate
                them. */}
            <div className="text-[10.5px] text-ink-400">
              {new Date(p._v?.frozen_at ?? p.created_at).toLocaleTimeString(undefined, {
                hour: '2-digit', minute: '2-digit',
              })}
            </div>
          </div>
        ) : (
          <span className="text-[11.5px] text-ink-300">—</span>
        ),
    },
    {
      // THE VERSION FOR THIS TAB, and only its number.
      //
      // This listed every version a product had ever cut, each stamped with its
      // stage — so a Prod row read `0.2.0 · UAT  0.1.0 · Prod` and the reader
      // had to work out which of the two the row was actually about. The tab
      // already says the stage; repeating it on the chip is the redundancy that
      // made the column hard to read.
      key: 'versions',
      header: 'Version',
      width: '8%',
      sortValue: (p) => Number(String(p._v?.version ?? 'v0').slice(1)),
      // EVERY VERSION READS THE SAME. Each is independently servable and
      // independently stoppable now, so branding one and greying the rest
      // implied a hierarchy the switches no longer have.
      //
      // The `current` marker is gone at the owner's request. What it said —
      // which version a consumer with NO version pin resolves to — is not
      // shown anywhere else here, so that fact now has to be read from the
      // product's own Release tab.
      cell: (p) => <Chip variant="brand">{p._v?.version}</Chip>,
    },
    ...(canShare ? [{
      // SHARING IS AN OPERATION, so it lives on the row that runs the product.
      // It used to be four steps on the Consumers page: register a robot, wait
      // for an admin, add a grant, wait again — none of it reachable from the
      // product, and all of it behind `grant.manage`, which a Creator does not
      // hold. The button is the same writes in one round trip, raiseable by
      // whoever owns the thing being shared.
      key: 'share',
      header: 'Sharing options',
      // NO `sortValue`. It read `p._shares`, which this payload does not carry —
      // so the header offered a sort that reordered nothing, and clicking it
      // looked like the button failing to open.
      // A MENU, NOT A BUTTON THAT DOES ONE THING. MCP is how a product is
      // shared TODAY, and it will not be the only way — naming the transport
      // on the item rather than on the button means adding the next one is a
      // second row here, not a redesign of this column.
      cell: (p) => {
        // Narrowed once, here. `shareMenu?.id === p.id` does not narrow the
        // object for TypeScript inside the JSX below.
        const menu = shareMenu?.id === p.id ? shareMenu : null
        return (
        <div className="inline-block">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              e.preventDefault()
              if (shareMenu?.id === p.id) {
                setShareMenu(null)
                return
              }
              const r = e.currentTarget.getBoundingClientRect()
              // FLIPS UP NEAR THE BOTTOM. The menu is ~92px tall; opening
              // downward on the last row put it under the fold.
              const below = window.innerHeight - r.bottom > 120
              setShareMenu({
                id: p.id,
                top: below ? r.bottom + 4 : r.top - 96,
                right: window.innerWidth - r.right,
              })
            }}
            title={`Sharing options for "${p.name}"`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-ink-900/[0.12] px-2 py-1 text-[11.5px] text-ink-700 hover:bg-ink-900/[0.04]"
          >
            <Share2 size={12} /> Share
          </button>
          {menu && (
            createPortal(
              <>
              {/* CLICK-AWAY. Without it the menu stays open behind whatever the
                  reader looks at next, and the row underneath is a link. */}
              <button
                type="button"
                aria-label="Close sharing options"
                onClick={(e) => {
                  e.stopPropagation()
                  e.preventDefault()
                  setShareMenu(null)
                }}
                className="fixed inset-0 z-30 cursor-default"
              />
              {/* NO HEADING INSIDE THE MENU. The column above it already says
                  "Sharing options"; repeating it in the popup spends a row
                  saying what the reader just clicked. Plain rows, the shape
                  Agent Builder uses for the same control. */}
              <div
                style={{ top: menu.top, right: menu.right }}
                className="fixed z-40 overflow-hidden rounded-lg border border-ink-900/[0.12] bg-paper py-1 text-left shadow-lg">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    e.preventDefault()
                    setShareMenu(null)
                    setSharing(p)
                  }}
                  className="block w-full whitespace-nowrap px-3.5 py-1.5 text-left text-[12.5px] text-ink-800 hover:bg-ink-900/[0.04]"
                >
                  Share as MCP
                </button>
              </div>
              </>,
              document.body,
            )
          )}
        </div>
        )
      },
    }] : []),
    // MOVE UAT TO PROD lives only on the tab where the move happens. It
    // rendered a dash down the whole Prod column, which is a column whose every
    // cell says "not applicable" — the tab already said that.
    ...(stage === 'uat'
      ? [{
      // MOVE UAT TO PROD — one column, one act, named after what it does.
      //
      // This was "Live", and it carried three unrelated things: a `serving`
      // badge, a "not released" note for Dev products, and the promote button.
      // The badge is redundant now that the tabs segregate the stages — every
      // row under Prod is the serving version, which is what `versionAt`
      // returns — and Dev products no longer reach this console at all, so the
      // note was rendering for nobody.
      key: 'move',
      header: 'Move UAT to Prod',
      align: 'right',
      // `approved_at` SPELLED OUT, not inherited from the row filter. It is
      // true that `versionsAt` already excludes candidates from this tab, so
      // this would be correct without it — and depending on that is precisely
      // how the same mistake shipped three times. A condition that means
      // "approved" should say so where it is read.
      sortValue: (p) =>
        p._v?.stage === 'uat' && p._v?.approved_at && !p._v?.promoted_at ? 1 : 0,
      cell: (p) =>
        // ONLY THE UAT TAB. The button acts on the candidate, so on a Prod row
        // about 0.1.0 it read "Promote 0.2.0" — a control for a version the row
        // is not about. The candidate has its own row one tab across, and that
        // is where the decision is taken.
        //
        // NO "Promote to UAT" here either. Cutting the first UAT version is the
        // act of RELEASING a product and belongs to its own Release screen,
        // where the reason, the readiness checks and what the freeze pins are
        // all in front of the person doing it. Operations owns exactly one
        // promotion — UAT to Prod — which is the decision a second person
        // should be making.
        // THE ROW'S OWN VERSION, not the product's one "candidate".
        //
        // `candidate_version_id` is a single value picked by `_stage` as the
        // first version at `test` OR `uat`, written when a product could only
        // have one of those at a time. It can now have both — v1 approved into
        // UAT and awaiting Prod, v2 frozen and awaiting the UAT gate — and the
        // `test` one won the race, so the v1 row compared unequal to it and
        // rendered "—". The control vanished from the only row entitled to it,
        // and the Pending state with it.
        //
        // Every fact this column needs is on the row already. Asking the
        // product a question the row can answer is what let the two disagree.
        stage === 'uat' && p._v?.stage === 'uat' && p._v?.approved_at
        && !p._v?.promoted_at ? (
          p._v?.pending_request_id ? (
            /* ALREADY ASKED. The same control would raise a second request
               against a version that allows only one, and the refusal would
               read as the button being broken.

               THIS COVERS BOTH GATES. An unapproved candidate is pending its
               UAT decision; an approved one is pending its Prod decision. The
               title says which, because "Pending" alone left a maker unsure
               what they were waiting for. */
            <span
              className="btn btn-light !px-3 !py-1 !text-[11.5px] cursor-not-allowed opacity-60"
              title={
                p._v?.approved_at
                  ? 'Waiting on a Department Admin or Super Admin to approve the move to Prod.'
                  : 'Waiting on a Department Admin or Super Admin to approve it into UAT.'
              }
            >
              <ArrowUp size={12} className="mr-1" /> Pending
            </span>
          ) : (
            <button
              className="btn btn-light !px-3 !py-1 !text-[11.5px]"
              disabled={promoting === p.id}
              onClick={(e) => {
                e.stopPropagation()
                void (canPromote ? promote(p) : requestProd(p))
              }}
              title={
                canPromote
                  ? `Promote ${p._v.version} to Prod`
                  : `Request promotion of ${p._v.version} to Prod — a Department Admin or Super Admin decides it`
              }
            >
              <ArrowUp size={12} className="mr-1" />
              {promoting === p.id
                ? (canPromote ? 'Moving…' : 'Requesting…')
                : 'Move'}
            </button>
          )
        ) : (
          <span className="text-[11.5px] text-ink-300">—</span>
        ),
      } as MiniColumn<any>]
      : []),
    {
      // START / STOP. A product is not a process, so this is not a lifecycle:
      // it is a switch the PEP door reads on every consumer read. Stopping
      // revokes nothing and moves no version — grants stay valid and starting
      // again is one row, which is what makes it usable in an incident.
      //
      // The toggle draws the STATE, not the action: green means serving, and
      // pressing it stops. A button labelled with what it would do is the one
      // people press by accident under pressure.
      key: 'serving',
      header: 'Start / Stop',
      align: 'right',
      sortValue: (p) => (p._v?.serving_suspended ? 0 : 1),
      cell: (p) =>
        // Same gate as the endpoint, resolved above — a `<Gate>` here would ask
        // the narrower question again and hide the switch from the Workspace
        // Admin the server accepts.
        !canPromote ? (
          <span className="text-[11.5px] text-ink-300">—</span>
        ) : (
          <button
            role="switch"
            aria-checked={!p._v?.serving_suspended}
            aria-label={
              p._v?.serving_suspended
                ? `Start ${p._v?.version}`
                : `Stop ${p._v?.version}`
            }
            disabled={switching === p.id}
            onClick={(e) => {
              e.stopPropagation()
              void toggleServing(p)
            }}
            title={
              p._v?.serving_suspended
                ? `${p._v.version} is stopped — ${p._v.suspended_reason ?? 'no reason recorded'} Press to start it again.`
                : `${p._v?.version} is serving. Press to stop it — reads that resolve to this version are refused until it is started again. Nothing is revoked.`
            }
            className={cx(
              'inline-flex h-5 w-9 items-center rounded-full p-0.5 transition-colors',
              switching === p.id && 'opacity-50',
              p._v?.serving_suspended ? 'bg-ink-900/[0.18]' : 'bg-emerald-600',
            )}
          >
            <span
              className={cx(
                'h-4 w-4 rounded-full bg-white shadow transition-transform',
                p._v?.serving_suspended ? 'translate-x-0' : 'translate-x-4',
              )}
            />
          </button>
        ),
    },
  ]

  return (
    <div className="space-y-4 animate-fade-up">
      {sharing && (
        <ShareDialog
          productId={sharing.id}
          productName={sharing.name}
          // THE VERSION THE ROW IS SHOWING, which is the one the credential
          // will be pinned to. Naming it beats the word "locked": it is the
          // thing an operator can check against the row they just clicked.
          version={sharing._v?.version ?? null}
          // THE TAB DECIDES THE STAGE. Asking again inside the dialog invites
          // the one mistake that matters here: a Prod credential raised from
          // the UAT tab, or the reverse.
          stage={stage}
          onClose={() => setSharing(null)}
        />
      )}
      <PageHeader
        title="Operations"
        sub="Manage product releases, access grants, and running jobs."
      />

      {loading && <Loading rows={4} />}
      {error && <ErrorNote error={error} />}

      {/* FULL WIDTH. The console shared a 3-column grid with a donut of
          "products by lake", so eight columns of table were squeezed into two
          thirds and every header wrapped onto three lines. The donut answered a
          question nobody opens this screen to ask — the Lake column already
          says which lake, on every row — and it cost the table the room it
          needed to be readable. */}
      <div>
        <Section
          title="Release console"
          icon={<Rocket size={15} />}
          sub="One promotion in flight per product."
          bodyClass="p-0"
        >
          {/* THE TABLE ALWAYS RENDERS, even with nothing in it.
              A separate empty state replaced the whole console, so a workspace
              with no products saw a sentence where a table belonged and could
              not tell what the columns would be — and the layout jumped the
              moment the first product appeared. The message lives in the
              table's own body now, which is how the Agent Control Panel reads
              with no deployed agents. */}
          {/* STAGE, ON THE LEFT, UNDER THE TITLE.
              It sat in the header's right slot, pushed hard against the far
              edge of a console more than a thousand pixels wide — the primary
              axis of the screen, as far as it could get from the thing it
              names. Reading it meant crossing the whole panel and coming back.

              Below the title and left-aligned is where the Agent Control Panel
              puts the same control, and where the eye already is when it
              arrives at the table beneath. `lg` because it IS the axis: at
              `sm` it read as an afterthought beside eight columns. */}
          <div className="flex items-center border-b border-ink-900/[0.06] px-3 py-1.5">
            <Segmented
              value={stage}
              onChange={setStage}
              size="lg"
              ariaLabel="Stage"
              // The name alone. A count on a tab answers a question nobody
              // asked here — the table below is the answer — and "UAT 0" reads
              // as a status rather than a place to go.
              options={CONSOLE_STAGES.map((k) => ({ value: k, label: STAGE_LABEL[k] }))}
            />
          </div>

          {data && (
            <>
              {promoteError && (
                <div className="border-b border-ink-900/[0.06] px-3 py-2">
                  <ErrorNote error={promoteError} />
                </div>
              )}
              <div className="border-b border-ink-900/[0.06] px-3 py-2">
                <FilterBar
                  search={q}
                  onSearch={setQ}
                  placeholder="Search products or lakes…"
                >
                  <SelectFilter
                    label="Created"
                    value={created}
                    onChange={(v: string) => setCreated(v as CreatedWindow)}
                    options={CREATED_WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
                  />
                </FilterBar>
              </div>
              <MiniTable
                // Wide enough that eight columns of headers sit on one line.
                // Narrower than this the container scrolls, which is the honest
                // outcome — squeezing them was what wrapped "Move UAT to Prod"
                // onto three lines.
                minWidth={1180}
                // Equal shares. Auto layout gave Product the room and left a
                // gap before Lake, and it re-sized the whole table when the tab
                // changed the rows — the same columns appearing to jump.
                equalColumns
                rows={filtered}
                columns={columns}
                // A product can appear on several rows now, so its id alone
                // no longer identifies one.
                rowKey={(p) => p._rowId ?? p.id}
                sort={sort}
                onSortChange={setSort}
                onRowClick={(p) => navigate(`/products/${p.id}`)}
                empty={
                  // WHERE THE OTHERS WENT. This console shows UAT and Prod
                  // only, so a workspace whose products are all still at Draft
                  // or Dev renders an empty table under both tabs — which
                  // reads as a broken page rather than an accurate one. Saying
                  // the count is not a third tab; it is the difference between
                  // "nothing here" and "nothing here YET".
                  <Empty
                    title={
                      products.length === 0
                        ? 'No products yet.'
                        : `Nothing at ${STAGE_LABEL[stage]}.`
                    }
                    detail={
                      products.length === 0
                        ? 'A product is built inside a lake: it selects the concepts it exposes and binds the sources it compiles.'
                        : stage === 'uat' && awaitingApproval > 0
                        ? `${awaitingApproval} candidate${awaitingApproval === 1 ? '' : 's'} ` +
                          `${awaitingApproval === 1 ? 'is' : 'are'} frozen and waiting on a decision. ` +
                          `They appear here once approved — the request is in My Work under Release approvals.`
                        : offConsole > 0
                        ? `${offConsole} product${offConsole === 1 ? '' : 's'} ` +
                          `${offConsole === 1 ? 'is' : 'are'} still at Draft or Dev. ` +
                          `They appear here once a candidate reaches UAT — open them from Lakes.`
                        : undefined
                    }
                  />
                }
              />
            </>
          )}
        </Section>

      </div>

      {/* GRANTS AND CONSUMERS, ROLLBACK and the JOB CONSOLE were here.
          Grants render their own screen at Catalogue → Consumers and this one
          showed an empty state most of the time; Rollback was three static
          figures and a paragraph, no control; the job console was a
          `NotBuilt` placeholder. Three panels of explanation under the one
          table somebody opens this page to read. */}
    </div>
  )
}

/** One measured fact about the rollback path, in place of a paragraph. */
function RollbackFact({
  label,
  value,
  detail,
}: {
  label: string
  value: string
  detail: string
}) {
  return (
    <div className="rounded-xl border border-ink-900/[0.07] bg-paper-50 px-3.5 py-3">
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
        {label}
      </div>
      <div className="figure mt-1 text-[19px] font-semibold leading-none text-ink-900">{value}</div>
      <div className="mt-1.5 text-[11px] leading-snug text-ink-500">{detail}</div>
    </div>
  )
}
