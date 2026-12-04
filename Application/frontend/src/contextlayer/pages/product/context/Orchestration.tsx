import { useEffect, useMemo, useRef, useState } from 'react'
import { AGENTS } from './kinds'
import { ASSETS } from '../../../../design/assets'

/**
 * The orchestration, drawn as it happens.
 *
 * A master orchestrator in the middle, nine readers around it, and a line to
 * each one that lights while that reader is working. It is a picture of a real
 * `langgraph` fan-out: one dispatch, nine concurrent readers, a join, then the
 * synthesis pass that binds what the lexical matcher could not.
 *
 * **Every light here is driven by a real event.** The states come from the run's
 * own narration, polled from the server, not from a timer that plays a plausible
 * animation while a request blocks. That distinction is the whole reason this is
 * worth drawing: an agent shown as "working" that is not is a screen that lies
 * about what the product did, and the person watching has no way to tell.
 *
 * It is also why the canvas survives a tab switch. The narration is durable, so
 * coming back replays the run rather than showing a blank panel while work
 * continues invisibly.
 */

type AgentState = 'idle' | 'working' | 'done' | 'failed'

export type OrchestrationView = {
  phase: string
  agents: Record<string, { state: AgentState; found: number; batch?: number; of?: number }>
  lines: string[]
  documents: string[]
  totals: { artifacts: number; bound: number; unbound: number; linked: number }
}

/** The narration, folded into what the canvas needs. One pass, no guessing. */
export function readNarration(events: any[]): OrchestrationView {
  const agents: OrchestrationView['agents'] = {}
  const lines: string[] = []
  const documents: string[] = []
  const totals = { artifacts: 0, bound: 0, unbound: 0, linked: 0 }
  let phase = 'idle'

  for (const e of events ?? []) {
    const p = String(e.phase ?? '')
    phase = p
    switch (p) {
      case 'started':
        lines.push(`Run started over ${(e.documents ?? []).length} document(s).`)
        break
      case 'document':
        documents.push(e.document)
        lines.push(
          e.failed
            ? `${e.document} — ${e.failed}`
            : `Read ${e.document} — ${e.passages} passage(s).`,
        )
        break
      case 'read':
        lines.push(`${e.passages} passage(s) across ${e.documents} document(s), ready.`)
        break
      case 'agents':
        for (const k of e.running ?? []) agents[k] = { state: 'working', found: 0 }
        lines.push(`Dispatching ${(e.running ?? []).length} readers, concurrently.`)
        break
      case 'agent_start':
        agents[e.agent] = { state: 'working', found: 0, batch: 0, of: e.batches }
        break
      case 'agent_progress':
        agents[e.agent] = {
          state: 'working', found: e.found ?? 0, batch: e.batch, of: e.of,
        }
        break
      case 'agent_done':
        agents[e.agent] = {
          state: e.degraded ? 'failed' : 'done', found: e.found ?? 0,
        }
        lines.push(
          e.degraded
            ? `${e.label}: ${e.degraded}`
            : `${e.label} found ${e.found}${e.found ? ` — ${(e.titles ?? []).slice(0, 2).join('; ')}` : ''}.`,
        )
        break
      case 'collected':
        totals.artifacts = e.artifacts ?? 0
        lines.push(`${e.artifacts} finding(s) collected.`)
        break
      case 'bound':
        // ENFORCEABLE, in artifacts; UNMATCHED, in mentions — and both said so.
        // This line used to read `Bound 1/127 to the model; 126 left over`,
        // where `1` meant "artifacts with no unresolved mention at all" over a
        // run that produced 114 usable ones. The next two lines then counted
        // mentions, so `126 left over` was followed by `168 unmatched`.
        totals.bound = e.enforceable ?? e.fully_bound ?? 0
        totals.unbound = e.unmatched ?? 0
        lines.push(
          `Bound ${e.enforceable ?? e.fully_bound}/${e.artifacts} artifact(s) to the model` +
          `; ${e.unmatched ?? 0} mention(s) still unmatched.`,
        )
        break
      case 'synthesis_start':
        lines.push(`Synthesis agent reading ${e.mentions} unmatched mention(s).`)
        break
      case 'synthesis_done':
        totals.linked = e.applied ?? 0
        // "binding(s)", not "more": one mention can resolve to several concepts
        // — `payslips` is a table, a column and an entity — so this number
        // exceeds the mentions read, and `229 more` after `168 unmatched` read
        // as an error.
        lines.push(`Synthesis added ${e.applied} binding(s).`)
        break
      case 'bound_after_synthesis':
        totals.bound = e.enforceable ?? totals.bound
        totals.unbound = e.unmatched ?? totals.unbound
        lines.push(
          `${e.enforceable}/${e.artifacts} artifact(s) can now match at runtime` +
          `; ${e.unmatched} mention(s) name nothing this product models.`,
        )
        break
      case 'synthesis':
        if (e.note) lines.push(`Synthesis: ${e.note}.`)
        break
      case 'superseded':
        lines.push(`${e.count} earlier artifact(s) closed by these.`)
        break
      case 'complete':
        lines.push(`Proposed ${e.proposed}; ${e.unbound} unbound; ${e.superseded} superseded.`)
        break
      case 'sync_start':
        lines.push(`Sync: ${e.artifacts} approved artifact(s) to write.`)
        break
      case 'sync_drafting':
        lines.push(`Drafting ${e.artifacts} concept file(s).`)
        break
      case 'sync_artifact':
        lines.push(`${e.title} → ${e.path}`)
        break
      case 'sync_done':
        lines.push(`Wrote ${e.concepts} concept(s) and ${e.edges} edge(s).`)
        break
      case 'recompiling':
        lines.push('Recompiling the bundle so the Atlas shows them.')
        break
      case 'sync_complete':
        lines.push('Sync complete.')
        break
      case 'failed':
        lines.push(`Failed: ${e.why}`)
        break
      default:
        break
    }
  }
  return { phase, agents, lines, documents, totals }
}

const RADIUS = 148
const CENTRE = 190

export function Orchestration({
  view, running, empty,
}: {
  view: OrchestrationView
  running: boolean
  empty?: string
}) {
  const positions = useMemo(
    () =>
      AGENTS.map((a, i) => {
        const angle = (i / AGENTS.length) * Math.PI * 2 - Math.PI / 2
        return {
          ...a,
          x: CENTRE + Math.cos(angle) * RADIUS,
          y: CENTRE + Math.sin(angle) * RADIUS,
        }
      }),
    [],
  )

  const anyWorking = Object.values(view.agents).some((a) => a.state === 'working')

  return (
    <div
      className="relative overflow-hidden rounded-xl border border-ink-900/10"
      style={{
        // WHITE, WITH A GLOW — not a peach wash. The orange ground tinted the
        // marks sitting on it and left the panel looking like a coloured block
        // beside three white ones. The light now comes from BEHIND the hub: a
        // soft bloom at the centre falling to plain paper at the edges, so the
        // diagram reads as lit rather than as printed on orange.
        background:
          'radial-gradient(65% 55% at 50% 46%, #FFFFFF 0%, #FFFDFB 55%, #FDFCFB 100%)',
      }}
    >
      <Starfield />
      <div className="relative flex flex-col items-center px-3 pt-3">
        <svg
          viewBox={`0 0 ${CENTRE * 2} ${CENTRE * 2}`}
          className="w-full max-w-[380px]"
          role="img"
          aria-label="Context agents orchestration"
        >
          <defs>
            {/* A HINT OF WARMTH, NOT AN ORANGE DISC. At 0.18 this bloom was
                the orange circle behind the hub and it tinted everything on it.
                Dropped to a level that still separates the centre from the
                edges — so the panel reads as lit — while the ground stays
                white and the only real orange on the panel is the marks. */}
            <radialGradient id="ctx-core" cx="50%" cy="50%">
              <stop offset="0%" stopColor="#FD5108" stopOpacity="0.07" />
              <stop offset="70%" stopColor="#FD5108" stopOpacity="0.02" />
              <stop offset="100%" stopColor="#FD5108" stopOpacity="0" />
            </radialGradient>
          </defs>

          <circle cx={CENTRE} cy={CENTRE} r={RADIUS} fill="none"
            stroke="rgba(253,81,8,0.22)" strokeDasharray="3 6" />
          <circle cx={CENTRE} cy={CENTRE} r={96} fill="url(#ctx-core)" />

          {positions.map((p) => {
            const st = view.agents[p.key]?.state ?? 'idle'
            const live = st === 'working'
            return (
              <g key={p.key}>
                <line
                  x1={CENTRE} y1={CENTRE} x2={p.x} y2={p.y}
                  stroke={
                    st === 'done' ? 'rgba(5,150,105,0.55)'
                      : st === 'failed' ? 'rgba(225,29,72,0.55)'
                        : live ? 'rgba(253,81,8,0.9)' : 'rgba(15,23,42,0.13)'
                  }
                  strokeWidth={live ? 1.6 : 1}
                />
                {/* A packet travelling out to a reader that is actually reading. */}
                {live && (
                  <circle r="3" fill="#FD5108">
                    <animateMotion
                      dur="1.15s" repeatCount="indefinite"
                      path={`M${CENTRE},${CENTRE} L${p.x},${p.y}`}
                    />
                  </circle>
                )}
              </g>
            )
          })}
        </svg>

        {/* MARKS, NOT MASCOTS. These were two cartoon robots with faces — the
            wrong register on a screen that decides who may see a salary. They
            are now the supplied line marks: a lattice at the hub, a reader at
            each spoke.
            A NOTE FOR WHOEVER EDITS THIS NEXT: an intermediate version drew
            these as CSS discs and they rendered as squares. `helix.css` carries
            a global `border-radius: 0 !important` with an explicit allowlist of
            classes, and an inline `borderRadius` loses to it. Round anything
            here with `.rounded-full`, which is on that list — not with a style
            attribute.
            State stays where it was: saturation and a coloured shadow, which is
            what a flat line mark can carry without a second glyph. */}
        <div className="pointer-events-none absolute inset-0">
          <div
            className="absolute"
            style={{
              left: '50%', top: `${(CENTRE / (CENTRE * 2)) * 100}%`,
              transform: 'translate(-50%,-50%)',
              width: 'min(21%, 84px)',
            }}
          >
            <img
              src={ASSETS.orchestrator.src}
              alt=""
              aria-label="Orchestrator"
              className={anyWorking ? 'w-full animate-[ctxfloat_3.2s_ease-in-out_infinite]' : 'w-full'}
              style={{ filter: 'drop-shadow(0 3px 12px rgba(253,81,8,0.30))' }}
            />
          </div>

          {positions.map((p) => {
            const st = view.agents[p.key]?.state ?? 'idle'
            const found = view.agents[p.key]?.found ?? 0
            return (
              <div
                key={p.key}
                className="absolute"
                style={{
                  left: `${(p.x / (CENTRE * 2)) * 100}%`,
                  top: `${(p.y / (CENTRE * 2)) * 100}%`,
                  transform: 'translate(-50%,-50%)',
                  width: 'min(11%, 44px)',
                }}
              >
                <img
                  src={ASSETS.readerAgent.src}
                  alt=""
                  aria-label={`${p.label}: ${st}`}
                  className="w-full transition-all duration-500"
                  style={{
                    // Idle is dimmed and drained of colour; the rest are full
                    // strength with a shadow in their own colour. Green and red
                    // are carried by the shadow rather than by recolouring the
                    // mark, so the icon stays the icon in every state.
                    // ORANGE IN EVERY STATE. Idle used to be `grayscale(0.95)`,
                    // which turned nine of the nine marks grey before a run and
                    // made the panel look switched off. The mark keeps its
                    // colour throughout; what changes is its WEIGHT — an idle
                    // reader is faint, a working one is full strength with a
                    // shadow. Done and failed are still told apart by the
                    // shadow's colour rather than by recolouring the icon.
                    opacity: st === 'idle' ? 0.55 : 1,
                    filter:
                      st === 'working'
                        ? 'drop-shadow(0 2px 8px rgba(253,81,8,0.55))'
                        : st === 'done'
                          ? 'drop-shadow(0 2px 7px rgba(5,150,105,0.55))'
                          : st === 'failed'
                            ? 'drop-shadow(0 2px 7px rgba(225,29,72,0.55))'
                            : 'none',
                  }}
                />
                <div
                  className="mt-0.5 text-center text-[8.5px] font-medium leading-tight"
                  style={{
                    color:
                      st === 'done' ? '#047857'
                        : st === 'working' ? '#B03E02'
                          : st === 'failed' ? '#be123c' : 'rgba(15,23,42,0.42)',
                  }}
                >
                  {p.label}
                  {st === 'done' && found > 0 ? ` · ${found}` : ''}
                </div>
              </div>
            )
          })}
        </div>
      </div>

      <Stream lines={view.lines} running={running} empty={empty} />

      <style>{`
        @keyframes ctxfloat {
          0%,100% { transform: translateY(0) }
          50%     { transform: translateY(-5px) }
        }
        @keyframes ctxdrift {
          from { transform: translateY(0) }
          to   { transform: translateY(-120px) }
        }
      `}</style>
    </div>
  )
}

/** Slow background motion. Purely decorative, and cheap: no per-frame work. */
function Starfield() {
  const dots = useMemo(
    () =>
      Array.from({ length: 26 }, (_, i) => ({
        left: `${(i * 37) % 100}%`,
        top: `${(i * 61) % 100}%`,
        size: 1 + (i % 3) * 0.6,
        delay: `${(i % 9) * 1.4}s`,
      })),
    [],
  )
  return (
    <div className="pointer-events-none absolute inset-0 overflow-hidden opacity-70">
      {dots.map((d, i) => (
        <span
          key={i}
          className="absolute rounded-full bg-[#FD5108]/10"
          style={{
            left: d.left, top: d.top, width: d.size, height: d.size,
            animation: `ctxdrift 22s linear ${d.delay} infinite`,
          }}
        />
      ))}
    </div>
  )
}

/**
 * The narration, typed out.
 *
 * Only the NEWEST line types; the ones above it are already settled. Typing the
 * whole history on every render would restart the animation each time an event
 * lands and read as a screen that cannot make up its mind.
 */
function Stream({ lines, running, empty }: {
  lines: string[]; running: boolean; empty?: string
}) {
  const [typed, setTyped] = useState('')
  const box = useRef<HTMLDivElement>(null)
  const last = lines[lines.length - 1] ?? ''

  useEffect(() => {
    if (!last) { setTyped(''); return }
    let i = 0
    setTyped('')
    const id = window.setInterval(() => {
      i += 2
      setTyped(last.slice(0, i))
      if (i >= last.length) window.clearInterval(id)
    }, 12)
    return () => window.clearInterval(id)
  }, [last])

  useEffect(() => {
    box.current?.scrollTo({ top: box.current.scrollHeight, behavior: 'smooth' })
  }, [lines.length, typed])

  return (
    <div
      ref={box}
      className="relative max-h-[176px] min-h-[92px] overflow-y-auto border-t border-ink-900/10 bg-white/55 px-3.5 py-2.5 font-mono text-[11px] leading-relaxed"
    >
      {lines.length === 0 && (
        <p className="text-ink-400">{empty ?? 'Idle — upload documents to begin.'}</p>
      )}
      {lines.slice(0, -1).map((l, i) => (
        <p key={i} className="text-ink-500">
          <span className="text-brand-500/60">›</span> {l}
        </p>
      ))}
      {last && (
        <p className="text-ink-800">
          <span className="text-brand-500">›</span> {typed}
          {running && <span className="ml-0.5 animate-pulse text-brand-500">▋</span>}
        </p>
      )}
    </div>
  )
}
