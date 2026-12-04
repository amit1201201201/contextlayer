/**
 * The capability icon set — PwC editorial line art.
 *
 * Drawn here rather than pulled from an icon library because PwC's published
 * illustration style is specific and no general-purpose set matches it: a
 * single weight of open stroke, square-cut ends, geometry built from circles
 * and right angles, and small solid accents used sparingly to give the drawing
 * a focal point. A lucide glyph beside one of these reads as a different
 * product's icon dropped into the page.
 *
 * **Two stroke weights and nothing else.** 1.6 for structure, 1.2 for detail.
 * Line art drifts into decoration the moment a third weight appears, and the
 * PwC drawings hold to this discipline exactly.
 *
 * **`#FF5100` is correct here.** These are pure geometry carrying no text, and
 * they are drawn at 44px — the one place the bright mark orange is unambiguously
 * right, where it would fail contrast behind a sentence.
 */

const S = {
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.6,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
}
const T = { ...S, strokeWidth: 1.2 }

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <svg
      viewBox="0 0 48 48"
      width="44"
      height="44"
      aria-hidden
      focusable="false"
      className="text-pwc-logo-bright"
    >
      {children}
    </svg>
  )
}

/** Concepts joined by typed relationships — the graph, drawn as a graph. */
export function IconOntology() {
  return (
    <Frame>
      <circle cx="24" cy="9" r="4" {...S} />
      <circle cx="9" cy="33" r="4" {...S} />
      <circle cx="39" cy="33" r="4" {...S} />
      <circle cx="24" cy="27" r="3" fill="currentColor" stroke="none" />
      <path d="M24 13v11M21.6 28.6 11.5 31.8M26.4 28.6l10.1 3.2" {...S} />
      <path d="M13 33h22" {...T} strokeDasharray="2 3" />
    </Frame>
  )
}

/** Blocks assembled into an agent — composition, not a robot face. */
export function IconAgentBuilder() {
  return (
    <Frame>
      <rect x="6" y="7" width="14" height="12" rx="2" {...S} />
      <rect x="28" y="7" width="14" height="12" rx="2" {...S} />
      <rect x="17" y="29" width="14" height="12" rx="2" {...S} />
      <path d="M13 19v5h22v-5M24 24v5" {...S} />
      <path d="M21 35h6" {...T} />
      <circle cx="35" cy="13" r="2" fill="currentColor" stroke="none" />
    </Frame>
  )
}

/** A socket and a plug meeting — a protocol, not a cloud. */
export function IconMcp() {
  return (
    <Frame>
      <path d="M6 24h9M33 24h9" {...S} />
      <rect x="15" y="15" width="8" height="18" rx="2.5" {...S} />
      <path d="M25 19h6a5 5 0 0 1 0 10h-6" {...S} />
      <path d="M19 20v8" {...T} />
      <circle cx="31" cy="24" r="2" fill="currentColor" stroke="none" />
    </Frame>
  )
}

/** A person's decision over a machine's proposal. */
export function IconHumanGoverned() {
  return (
    <Frame>
      <circle cx="18" cy="14" r="5" {...S} />
      <path d="M8 38c0-5.5 4.5-10 10-10s10 4.5 10 10" {...S} />
      <path d="M31 12h11v11l-5.5 5.5L31 23z" {...S} />
      <path d="m33.5 17.5 2.5 2.5 4-4.5" {...S} />
    </Frame>
  )
}

/** What actually happened, measured over time. */
export function IconObservability() {
  return (
    <Frame>
      <path d="M6 40V10M6 40h36" {...S} />
      <path d="M12 32l7-8 6 5 8-12 7 6" {...S} />
      <circle cx="19" cy="24" r="2" fill="currentColor" stroke="none" />
      <path d="M12 40v-4M22 40v-4M32 40v-4M42 40v-4" {...T} />
    </Frame>
  )
}

/** A candidate held against a bar before it ships. */
export function IconEvals() {
  return (
    <Frame>
      <rect x="8" y="7" width="26" height="34" rx="3" {...S} />
      <path d="M14 16h9M14 23h14M14 30h11" {...T} />
      <circle cx="36" cy="32" r="8" {...S} />
      <path d="m32.5 32 2.5 2.5 5-5.5" {...S} />
    </Frame>
  )
}

/** Separate rooms, one building — isolation as structure. */
export function IconTenancy() {
  return (
    <Frame>
      <rect x="7" y="10" width="15" height="28" rx="2" {...S} />
      <rect x="26" y="10" width="15" height="28" rx="2" {...S} />
      <path d="M24 6v36" {...T} strokeDasharray="3 3" />
      <path d="M12 18h5M12 25h5M31 18h5M31 25h5" {...T} />
      <circle cx="14.5" cy="32" r="2" fill="currentColor" stroke="none" />
    </Frame>
  )
}

/** Where a fact came from, traced back through what produced it. */
export function IconLineage() {
  return (
    <Frame>
      <rect x="5" y="9" width="12" height="9" rx="2" {...S} />
      <rect x="5" y="30" width="12" height="9" rx="2" {...S} />
      <rect x="31" y="19.5" width="12" height="9" rx="2" {...S} />
      <path d="M17 13.5h7v10.5h7M17 34.5h7V24" {...S} />
      <circle cx="24" cy="24" r="2" fill="currentColor" stroke="none" />
    </Frame>
  )
}
