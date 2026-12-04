import { useEffect, useState } from 'react'
import { ASSETS } from '../../../design/assets'
import { cx } from '../../components/ui'

/**
 * The hero stage — **the platform's shape, drawn.**
 *
 * The previous version showed a worked HR example: a graph of `workday`,
 * `attrition` and `leave policy`, with a governed answer card floating over it.
 * Two things were wrong with that. It put one domain's vocabulary on the front
 * door of a general platform, which invites a reader to conclude the product is
 * an HR tool. And the card overhung the section boundary badly enough to sit on
 * the band below it.
 *
 * So the graph now draws the **architecture** rather than an example of it:
 * sources on the left, the governed context graph at the centre, agents and MCP
 * on the right. That is AgentHelix's actual claim — meaning compiled once,
 * consumed by anything — and it holds for any industry, which is the point.
 *
 * Two planes, and no more: the photograph pushed back, the graph in front.
 * An earlier version added a solid parallelogram and a strapline across the
 * bottom — both competed with the diagram they were meant to support, which is
 * the usual fate of an accent added to a composition that was already working.
 *
 * Motion runs once and settles; only the centre node keeps a slow pulse,
 * because it is the thing everything else connects through.
 */

/** The platform's own shape. Sources → governed graph → consumers. */
const NODES = [
  { id: 'db', x: 13, y: 24, r: 5, label: 'Databases', kind: 'source' },
  { id: 'wh', x: 11, y: 50, r: 5, label: 'Warehouses', kind: 'source' },
  { id: 'doc', x: 15, y: 76, r: 5, label: 'Documents', kind: 'source' },
  { id: 'core', x: 47, y: 50, r: 12, label: 'Context Graph', kind: 'core' },
  { id: 'agents', x: 80, y: 24, r: 7, label: 'Agents', kind: 'consumer' },
  { id: 'mcp', x: 84, y: 52, r: 6, label: 'MCP', kind: 'consumer' },
  { id: 'apps', x: 79, y: 78, r: 6, label: 'Applications', kind: 'consumer' },
] as const

const EDGES = [
  ['db', 'core'],
  ['wh', 'core'],
  ['doc', 'core'],
  ['core', 'agents'],
  ['core', 'mcp'],
  ['core', 'apps'],
] as const

const KIND_FILL: Record<string, string> = {
  source: 'rgba(255,255,255,0.85)',
  core: '#FF5100',
  consumer: '#FFB600',
}

export function HeroStage() {
  // A state flag set on mount lets the SVG switch from "undrawn" to "drawn"
  // exactly once. A ref would not re-render.
  const [drawn, setDrawn] = useState(false)
  useEffect(() => {
    const t = setTimeout(() => setDrawn(true), 140)
    return () => clearTimeout(t)
  }, [])

  const byId = Object.fromEntries(NODES.map((n) => [n.id, n]))

  return (
    <div className="relative h-full w-full overflow-hidden">
      {/* ---- Plane 1 · the photograph, pushed back ------------------------ */}
      <div className="absolute inset-0">
        <img
          src={ASSETS.banner3.src}
          alt=""
          aria-hidden
          className="h-full w-full scale-105 object-cover object-[58%_center]"
        />
        {/* Warmed and sunk, so the graph over it stays first. */}
        <div className="absolute inset-0 bg-gradient-to-br from-[#1F1F1F]/72 via-[#1F1F1F]/48 to-[#7A2E00]/48" />
        <div className="absolute inset-y-0 left-0 w-20 bg-gradient-to-r from-white via-white/55 to-transparent lg:w-28" />
      </div>

      {/* ---- Plane 2 · the architecture, drawing itself ------------------- */}
      <svg
        viewBox="0 0 100 100"
        preserveAspectRatio="none"
        aria-hidden
        className="absolute inset-0 h-full w-full"
      >
        <defs>
          <linearGradient id="edge-in" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.25" />
            <stop offset="100%" stopColor="#FF5100" stopOpacity="0.85" />
          </linearGradient>
          <linearGradient id="edge-out" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stopColor="#FF5100" stopOpacity="0.85" />
            <stop offset="100%" stopColor="#FFB600" stopOpacity="0.6" />
          </linearGradient>
        </defs>

        {EDGES.map(([a, b], i) => {
          const from = byId[a]
          const to = byId[b]
          const inbound = b === 'core'
          return (
            <line
              key={`${a}-${b}`}
              x1={from.x}
              y1={from.y}
              x2={to.x}
              y2={to.y}
              stroke={inbound ? 'url(#edge-in)' : 'url(#edge-out)'}
              strokeWidth={0.45}
              vectorEffect="non-scaling-stroke"
              pathLength={1}
              style={{
                strokeDasharray: 1,
                strokeDashoffset: drawn ? 0 : 1,
                // Inbound edges draw first, then outbound — so the eye reads
                // the direction of the platform: data in, meaning out.
                transition: `stroke-dashoffset 820ms cubic-bezier(0.16,1,0.3,1) ${
                  260 + (inbound ? i : i + 1) * 150
                }ms`,
              }}
            />
          )
        })}
      </svg>

      {/* Nodes are HTML, not SVG: `preserveAspectRatio="none"` distorts the
          viewBox to fill the stage, which would squash circles into ellipses
          and stretch every label. Percentage positioning keeps them round and
          keeps type at real sizes. */}
      <div aria-hidden className="pointer-events-none absolute inset-0">
        {NODES.map((n, i) => (
          <div
            key={n.id}
            className="absolute"
            style={{
              left: `${n.x}%`,
              top: `${n.y}%`,
              opacity: drawn ? 1 : 0,
              transform: `translate(-50%,-50%) scale(${drawn ? 1 : 0.45})`,
              transition: `all 640ms cubic-bezier(0.16,1,0.3,1) ${200 + i * 105}ms`,
            }}
          >
            <span
              className={cx(
                'flex items-center gap-2.5',
                // Consumers label to the right of the dot; sources to the left,
                // so nothing runs off either edge of the stage.
                n.kind === 'source' ? 'flex-row-reverse' : 'flex-row',
              )}
            >
              <span
                className={cx('block shrink-0 rounded-full', n.kind === 'core' && 'animate-pulse-node')}
                style={{
                  width: n.r * 2,
                  height: n.r * 2,
                  background: KIND_FILL[n.kind],
                  boxShadow:
                    n.kind === 'core'
                      ? '0 0 0 6px rgba(255,81,0,0.20), 0 8px 24px rgba(0,0,0,0.38)'
                      : '0 2px 10px rgba(0,0,0,0.34)',
                }}
              />
              <span
                className={cx(
                  'whitespace-nowrap tracking-tight',
                  n.kind === 'core'
                    ? 'text-[13px] font-semibold text-white'
                    : 'text-[11px] font-medium text-white/80',
                )}
              >
                {n.label}
              </span>
            </span>
          </div>
        ))}
      </div>

    </div>
  )
}
