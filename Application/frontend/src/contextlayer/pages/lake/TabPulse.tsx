import { useOutletContext } from 'react-router-dom'
import { Activity, Cable, PauseCircle, RadioTower } from 'lucide-react'
import { Badge, Chip, Empty, NotBuilt, Section } from '../../components/ui'
import { PulseDerivation } from './PulseDerivation'
import { ChangeEventStream } from './ChangeEventStream'

/**
 * Context Pulse — what keeps the lake true as its sources move.
 *
 * The whole design reduces to one sentence, and it is the sentence the screen
 * is built around:
 *
 * > **Data flows; meaning waits for a human.**
 *
 * A salary row changes at 09:14 and by 09:16 the watermarks and freshness badge
 * are current — nobody was asked anything, because nothing *meant* anything
 * new. At 11:02 IT adds a column and that opens a review task, because a new
 * column is new meaning and applying it unreviewed is how a lake silently
 * starts answering differently.
 */
const TIERS = [
  { tier: 'T1', name: 'Log-based CDC', detail: 'Near-zero source impact, seconds', built: false },
  { tier: 'T2', name: 'Trigger-based', detail: 'Write overhead, needs DDL rights', built: true },
  { tier: 'T3', name: 'Webhooks', detail: 'Source pushes, seconds', built: false },
  { tier: 'T4', name: 'Incremental polling', detail: 'High-watermark, minutes to hours', built: true },
  { tier: 'T5', name: 'Snapshot diff', detail: 'Works on sources with NO change signal at all', built: true },
  { tier: 'T6', name: 'Document events', detail: 'Storage notifications or folder watch', built: true },
]

export function TabPulse() {
  const { overview, lakeId, productId } = useOutletContext<any>()
  const connections: any[] = overview?.connections ?? []

  return (
    <div className="space-y-5">
      {/* The working surface first. The tier reference below is documentation,
          and documentation above a live control is documentation nobody reads
          and a control nobody finds. */}
      <PulseDerivation lakeId={lakeId} productId={productId} />

      {/* The pipeline working, not an argument that it works — see the
          component doc comment. Placed right under the control surface
          since it is what proves the control surface did anything. */}
      <ChangeEventStream lakeId={lakeId} productId={productId} />

      <div className="rounded-xl border border-ink-900/[0.07] bg-paper px-5 py-4">
        <div className="flex items-center gap-2">
          <RadioTower size={16} className="text-brand-500" />
          <span className="font-serif text-[17px] text-ink-900">Data flows; meaning waits for a human.</span>
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-3">
          <Lane
            n="1"
            title="Live data never versions"
            body="Fetched fresh at answer time, never persisted. It is not in the graph at all."
          />
          <Lane
            n="2"
            title="Derived metadata applies automatically"
            body="Freshness, counts and health flow straight through. Nobody is asked."
            tone="ok"
          />
          <Lane
            n="3"
            title="Meaning changes are held"
            body="Anything that would change a definition becomes a review item. Nothing that changes meaning auto-applies."
            tone="warn"
          />
        </div>
      </div>

      <Section
        title="Freshness"
        icon={<Activity size={15} />}
        bodyClass="p-0"
      >
        {connections.length === 0 ? (
          <Empty icon={<Cable size={19} />} title="No sources bound to this lake." />
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th>Source</th>
                <th>Declared tier</th>
                <th>Achieved p95</th>
                <th>Deletions</th>
                <th>Objects</th>
              </tr>
            </thead>
            <tbody>
              {connections.map((c) => (
                <tr key={c.id}>
                  <td className="font-medium text-ink-900">{c.name}</td>
                  <td><Chip>{c.capture_tier ?? 'T5'}</Chip></td>
                  <td className="text-[12px] text-ink-400">
                    not yet measured
                    <span className="ml-1.5 text-[10.5px]" title="Measured from observed vs captured timestamps over a 7-day window. No events have been captured yet, so nothing is claimed.">
                      — no events yet
                    </span>
                  </td>
                  <td>
                    {c.capabilities?.deletes_detectable ? (
                      <Badge tone="ok">detectable</Badge>
                    ) : (
                      <Badge tone="warn" title="A watermark poll cannot see deletions. Without T5 snapshot diff the lake drifts upward forever and nobody notices until a count is challenged.">
                        not detectable
                      </Badge>
                    )}
                  </td>
                  <td className="font-mono text-[12px] text-ink-600">{c.objects}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      <div className="grid gap-5 lg:grid-cols-2">
        <Section title="Capture tiers" icon={<RadioTower size={15} />} sub="A ladder, not a mechanism. Every connection sits visibly on the highest rung its source and its owner allow.">
          <ul className="space-y-2">
            {TIERS.map((t) => (
              <li key={t.tier} className="flex items-start gap-3">
                <span className={`chip ${t.built ? 'chip-brand' : 'chip-dark'} shrink-0`}>{t.tier}</span>
                <div className="min-w-0">
                  <div className="text-[12.5px] font-medium text-ink-800">
                    {t.name}
                    {!t.built && <span className="ml-2 text-[10px] text-ink-300">interface registered · not implemented</span>}
                  </div>
                  <div className="text-[11px] leading-snug text-ink-400">{t.detail}</div>
                </div>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="Meaning-change review" icon={<PauseCircle size={15} />} sub="Where data flows automatically but meaning waits for a human.">
          <Empty
            title="Nothing held for review."
          />
        </Section>
      </div>
    </div>
  )
}

function Lane({ n, title, body, tone }: { n: string; title: string; body: string; tone?: 'ok' | 'warn' }) {
  return (
    <div
      className={`rounded-xl border p-3.5 ${
        tone === 'ok' ? 'border-ok/25 bg-ok/[0.05]' : tone === 'warn' ? 'border-warn/25 bg-warn/[0.05]' : 'border-ink-900/[0.07] bg-paper-50'
      }`}
    >
      <div className="flex items-center gap-2">
        <span className="font-display text-[13px] font-bold text-ink-400">{n}</span>
        <span className="text-[12.5px] font-semibold text-ink-900">{title}</span>
      </div>
      <p className="mt-1 text-[11px] leading-relaxed text-ink-500">{body}</p>
    </div>
  )
}
