/**
 * The value-flow diagram — the platform's version of the "Industries/Sectors
 * 2023 → Domains 2035" Sankey on pwc.com's *Value in motion* page.
 *
 * NOW LIVE, LIKE THE REFERENCE. The original cut was a static picture; the
 * reference is a small machine: a highlight walks the domains on its own,
 * ribbons light up as it moves, inactive labels recede, the value figures
 * follow the selection, and a floating pill invites a click. This version
 * carries all of that:
 *
 *   · the active plane auto-advances every 3s — until the reader interacts,
 *     which pauses the walk for 9s so the machine never fights the human
 *   · ribbons into the active plane turn mark-orange and PULSE gently
 *     (`.vf-live` in design/pwc.css); the rest sit quiet in grey
 *   · the right side is solid orange BLOCKS with the label inside and an
 *     arrow that nudges on the active one — the reference's exact grammar
 *   · source labels darken to black only while they feed the active plane
 *   · the big orange figure is the active plane's name, with its feed count
 *
 * `prefers-reduced-motion` stops the auto-walk and the pulses; the diagram is
 * then a static picture again, which is exactly what that setting asks for.
 *
 * Still static DATA — no fetch. The weights are architecture, not metrics.
 * One file, two consumers (both public Landing copies).
 */
import { useEffect, useRef, useState } from 'react'

type Flow = { s: number; p: number; w: number }

const SOURCES = [
  'Databases',
  'Warehouses',
  'Lakehouses',
  'Documents',
  'SharePoint & drives',
  'ERP & CRM',
  'SaaS APIs',
  'Email & chat',
  'Filestores',
  'BI & reports',
]

const PLANES = ['Context', 'Retrieval', 'Agents', 'Approvals', 'Observability', 'Consumption']

/** Inactive block fills, strongest first.
 *
 *  NEUTRAL, not a salmon ramp. This was six steps of orange fading to near
 *  white, and it failed twice over. The pale end (#FBD5B8, #FDE5D4) is the
 *  washed mid-tone this page has none of anywhere else; and colouring the
 *  INACTIVE blocks with the brand hue left the ACTIVE one — which overrides to
 *  full-strength orange — competing against five weaker versions of itself
 *  rather than standing out from a quiet field.
 *
 *  Grey inactive, orange active. The ramp still encodes volume order, so the
 *  column reads the same; it just stops spending the brand colour on the
 *  things it is trying to de-emphasise. */
const RAMP = ['#D5D8DD', '#DCDFE3', '#E3E5E9', '#E9EBEE', '#EFF0F3', '#F4F5F7']

const FLOWS: Flow[] = [
  { s: 0, p: 0, w: 2 }, { s: 0, p: 1, w: 1 },
  { s: 1, p: 0, w: 2 }, { s: 1, p: 4, w: 1 },
  { s: 2, p: 0, w: 1 }, { s: 2, p: 1, w: 1 },
  { s: 3, p: 1, w: 2 }, { s: 3, p: 0, w: 1 },
  { s: 4, p: 1, w: 1 }, { s: 4, p: 2, w: 1 },
  { s: 5, p: 2, w: 2 }, { s: 5, p: 3, w: 1 },
  { s: 6, p: 2, w: 1 }, { s: 6, p: 5, w: 1 },
  { s: 7, p: 2, w: 1 }, { s: 7, p: 3, w: 1 },
  { s: 8, p: 1, w: 1 }, { s: 8, p: 4, w: 1 },
  { s: 9, p: 5, w: 1 }, { s: 9, p: 4, w: 1 },
]

/** Which sources feed each plane — drives label dimming and the feed count. */
const FEEDS = PLANES.map((_, p) => new Set(FLOWS.filter((f) => f.p === p).map((f) => f.s)))

// ---------------------------------------------------------------- geometry --
const W = 1180
const H = 600
const PAD = 10
const BAR_W = 9
const LEFT_X = 328
const RIGHT_X = 884
const BLOCK_W = W - RIGHT_X
const GAP_L = 14
const GAP_R = 10

function layout() {
  const total = FLOWS.reduce((a, f) => a + f.w, 0)
  const outSum = SOURCES.map((_, i) => FLOWS.filter((f) => f.s === i).reduce((a, f) => a + f.w, 0))
  const inSum = PLANES.map((_, i) => FLOWS.filter((f) => f.p === i).reduce((a, f) => a + f.w, 0))

  const unit = Math.min(
    (H - 2 * PAD - (SOURCES.length - 1) * GAP_L) / total,
    (H - 2 * PAD - (PLANES.length - 1) * GAP_R) / total,
  )

  const lh = total * unit + (SOURCES.length - 1) * GAP_L
  const rh = total * unit + (PLANES.length - 1) * GAP_R
  let ly = PAD + (H - 2 * PAD - lh) / 2
  let ry = PAD + (H - 2 * PAD - rh) / 2

  const left = SOURCES.map((name, i) => {
    const node = { name, y: ly, h: outSum[i] * unit, used: 0 }
    ly += node.h + GAP_L
    return node
  })
  const right = PLANES.map((name, i) => {
    const node = { name, y: ry, h: inSum[i] * unit, used: 0 }
    ry += node.h + GAP_R
    return node
  })

  const ribbons = [...FLOWS]
    .sort((a, b) => a.p - b.p || a.s - b.s)
    .map((f) => {
      const t = f.w * unit
      const l = left[f.s]
      const r = right[f.p]
      const y1 = l.y + l.used
      const y2 = r.y + r.used
      l.used += t
      r.used += t
      const x1 = LEFT_X + BAR_W
      const x2 = RIGHT_X
      const mx = (x1 + x2) / 2
      return {
        s: f.s,
        p: f.p,
        d:
          `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2} ` +
          `L ${x2} ${y2 + t} C ${mx} ${y2 + t}, ${mx} ${y1 + t}, ${x1} ${y1 + t} Z`,
      }
    })

  return { left, right, ribbons }
}

const { left, right, ribbons } = layout()

// -------------------------------------------------------------- component --
export function ValueFlow() {
  const [active, setActive] = useState(0)
  // A timestamp, not a boolean: "paused" must expire on its own, and clearing
  // a boolean from inside the interval is how pause bugs are usually born.
  const pausedUntil = useRef(0)

  useEffect(() => {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return
    const id = window.setInterval(() => {
      if (Date.now() < pausedUntil.current) return
      setActive((a) => (a + 1) % PLANES.length)
    }, 3000)
    return () => window.clearInterval(id)
  }, [])

  function select(p: number) {
    setActive(p)
    pausedUntil.current = Date.now() + 9000
  }

  return (
    <div className="value-flow reveal">
      {/* ---- The figures. The right one FOLLOWS the walk, like the
              reference's domain value does. ------------------------------- */}
      <div className="flex flex-wrap items-end justify-between gap-8">
        <div>
          <div className="text-[13px] font-semibold uppercase tracking-[0.14em] text-ink-500">
            Enterprise knowledge
          </div>
          <div className="mt-2 font-serif text-[44px] leading-none text-pwc-ink sm:text-[56px]">
            Connected
          </div>
          <div className="mt-1.5 text-[13px] text-ink-500">through governed source connectors</div>
        </div>
        <div className="text-right">
          <div className="text-[13px] font-semibold uppercase tracking-[0.14em] text-ink-500">
            AgentHelix capabilities
          </div>
          <div
            key={PLANES[active]}
            className="mt-2 font-serif text-[40px] leading-none text-pwc-logo-bright duration-500 animate-in fade-in slide-in-from-bottom-1 sm:text-[50px]"
          >
            {PLANES[active]}
          </div>
          <div className="mt-1.5 text-[13px] text-ink-500">
            connected through one platform
          </div>
        </div>
      </div>

      <div className="relative mt-8">
        {/* THE INVITATION PILL IS GONE. It floated a white card mid-diagram —
            covering whichever ribbons happened to be under it — for the sole
            purpose of telling the reader the diagram is clickable. The plane
            blocks on the right already carry `cursor-pointer` and a hover
            state; a page that needs a label reading "this is clickable"
            sitting on top of the thing that's clickable has a discoverability
            problem the label doesn't fix, it just adds a second element to
            explain. */}
        <div className="overflow-x-auto">
          <svg
            viewBox={`0 0 ${W} ${H}`}
            className="vf-sweep min-w-[860px]"
            role="img"
            aria-label="Enterprise systems of record flowing into six governed platform planes; the highlighted plane cycles automatically"
          >
            {/* ribbons under everything */}
            {ribbons.map((r, i) => {
              const on = r.p === active
              return (
                <path
                  key={i}
                  d={r.d}
                  className={`vf-ribbon ${on ? 'vf-live' : ''}`}
                  fill={on ? 'var(--bu-orange)' : 'var(--bu-grey200)'}
                  opacity={on ? 0.36 : 0.45}
                />
              )
            })}

            {/* source bars + labels — feeding sources wake up, the rest recede */}
            {left.map((n, i) => {
              const feeds = FEEDS[active].has(i)
              return (
                <g key={n.name}>
                  <rect
                    x={LEFT_X}
                    y={n.y}
                    width={BAR_W}
                    height={n.h}
                    fill={feeds ? 'var(--bu-grey800)' : 'var(--bu-grey300)'}
                  />
                  <text
                    x={LEFT_X - 14}
                    y={n.y + n.h / 2 + 4}
                    textAnchor="end"
                    fontSize="13.5"
                    fontWeight={feeds ? 600 : 400}
                    fill={feeds ? '#000000' : '#969CA5'}
                  >
                    {n.name}
                  </text>
                </g>
              )
            })}

            {/* plane blocks — the reference's solid orange rectangles with the
                label inside and an arrow on the live one */}
            {right.map((n, p) => {
              const on = p === active
              return (
                <g
                  key={n.name}
                  onClick={() => select(p)}
                  className="cursor-pointer"
                  role="button"
                  aria-label={`Highlight ${n.name}`}
                >
                  {/* The one radius the diagram takes. These are surfaces —
                      solid, labelled, clickable — and they now match the cards
                      and buttons around them; a page of 8px curves with six
                      hard-cornered blocks in the middle of it reads as two
                      designs. The source ticks on the left keep their square
                      ends: they are 6px wide, and a radius on those closes
                      them into lozenges. */}
                  <rect
                    x={RIGHT_X}
                    y={n.y}
                    width={BLOCK_W}
                    height={n.h}
                    rx={Math.min(8, n.h / 2)}
                    fill={on ? 'var(--bu-orange)' : RAMP[p]}
                  />
                  <text
                    x={RIGHT_X + 16}
                    y={n.y + n.h / 2 + 5}
                    fontSize="14"
                    fontWeight={on ? 700 : 500}
                    fill={on ? '#FFFFFF' : '#000000'}
                  >
                    {n.name}
                  </text>
                  {on && (
                    /* Outer g positions (attribute transform); inner g nudges
                       (CSS animation). One group cannot do both — the CSS
                       transform would replace the attribute one. */
                    <g transform={`translate(${W - 44}, ${n.y + n.h / 2})`}>
                      <g className="vf-arrow">
                        <path
                          d="M 0 0 H 16 M 10 -6 L 17 0 L 10 6"
                          stroke="#FFFFFF"
                          strokeWidth="2"
                          fill="none"
                          strokeLinecap="round"
                          strokeLinejoin="round"
                        />
                      </g>
                    </g>
                  )}
                </g>
              )
            })}
          </svg>
        </div>
      </div>
    </div>
  )
}
