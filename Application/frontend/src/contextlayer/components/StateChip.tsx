import { cx, INK, TONE, type Tone } from './ui'

/**
 * StateChip — the ONE state vocabulary.
 *
 * The rule this component exists to hold is that *the same idea never gets
 * four different treatments*. A version is `warm` in the portfolio grid, in
 * the release drawer and in the ledger, and it is the same teal dot with the
 * same word in all three. The moment a screen invents "live" or "active" for
 * the same condition, a reader has to learn two vocabularies for one fact.
 *
 * Lifecycle, in the order a thing moves through it:
 *
 * · **building** — being assembled; nothing downstream should depend on it yet
 * · **warm**     — cut, current, and the thing consumers are served
 * · **cold**     — superseded but retained, still resolvable for audit
 * · **sunset**   — dated for withdrawal; the date is part of the chip
 * · **quarantined** — struck through in red; withdrawn from service
 * · **not bound**   — hollow; *nothing is here*, which is not the same as zero
 *
 * And the four check outcomes, where the distinction that matters most is the
 * last one: **blocked** is a check that ran and refused. **ERRORED** is a check
 * that could not run at all. Rendering them alike would let an outage read as
 * a policy decision, which is the single most expensive confusion available on
 * a readiness board — so blocked is red and stated, and errored is charcoal and
 * shouted.
 */

export type LifecycleState = 'building' | 'warm' | 'cold' | 'sunset' | 'quarantined' | 'not-bound'
export type CheckState = 'pass' | 'advisory' | 'blocked' | 'errored'
export type HelixState = LifecycleState | CheckState

export const STATE_LABEL: Record<HelixState, string> = {
  building: 'building',
  warm: 'warm',
  cold: 'cold',
  sunset: 'sunset',
  quarantined: 'quarantined',
  'not-bound': 'not bound',
  pass: 'pass',
  advisory: 'advisory',
  blocked: 'blocked',
  errored: 'ERRORED',
}

interface Spec {
  tone: Tone | 'ink'
  /** Hollow chips have no fill because there is nothing behind them. */
  hollow?: boolean
  struck?: boolean
  /** Solid ink fill — reserved for ERRORED, so it can never read as a policy. */
  solid?: boolean
  glyph: GlyphKind
}

type GlyphKind = 'ring-part' | 'dot' | 'ring' | 'horizon' | 'ban' | 'dash-ring' | 'check' | 'bang' | 'slash' | 'bolt'

const SPEC: Record<HelixState, Spec> = {
  building: { tone: 'brand', glyph: 'ring-part' },
  warm: { tone: 'ok', glyph: 'dot' },
  cold: { tone: 'info', glyph: 'ring' },
  sunset: { tone: 'warn', glyph: 'horizon' },
  quarantined: { tone: 'danger', struck: true, glyph: 'ban' },
  'not-bound': { tone: 'muted', hollow: true, glyph: 'dash-ring' },
  pass: { tone: 'ok', glyph: 'check' },
  advisory: { tone: 'warn', glyph: 'bang' },
  blocked: { tone: 'danger', glyph: 'slash' },
  errored: { tone: 'ink', solid: true, glyph: 'bolt' },
}

const ALIASES: Record<string, HelixState> = {
  not_bound: 'not-bound',
  notbound: 'not-bound',
  unbound: 'not-bound',
  none: 'not-bound',
  building: 'building',
  draft: 'building',
  live: 'warm',
  current: 'warm',
  active: 'warm',
  superseded: 'cold',
  retired: 'cold',
  sunsetting: 'sunset',
  quarantine: 'quarantined',
  ok: 'pass',
  passed: 'pass',
  warn: 'advisory',
  warning: 'advisory',
  advisory: 'advisory',
  fail: 'blocked',
  failed: 'blocked',
  denied: 'blocked',
  error: 'errored',
  errored: 'errored',
}

/**
 * Maps the spellings a server may plausibly send onto the one vocabulary.
 * Anything unrecognised comes back `undefined` rather than being guessed at —
 * a state we cannot name is not a state we should render a colour for.
 */
export function normalizeState(raw: string | null | undefined): HelixState | undefined {
  if (!raw) return undefined
  const key = String(raw).trim().toLowerCase()
  const dashed = key.replace(/[\s_]+/g, '-')
  if (Object.prototype.hasOwnProperty.call(STATE_LABEL, dashed)) return dashed as HelixState
  const under = key.replace(/[\s-]+/g, '_')
  return ALIASES[under] ?? ALIASES[under.replace(/_/g, '')]
}

function Glyph({ kind, size = 9 }: { kind: GlyphKind; size?: number }) {
  const s = { width: size, height: size }
  const common = { viewBox: '0 0 12 12', fill: 'none', 'aria-hidden': true as const, style: s }
  switch (kind) {
    case 'dot':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="4" fill="currentColor" />
        </svg>
      )
    case 'ring':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="3.6" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      )
    case 'dash-ring':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="3.6" stroke="currentColor" strokeWidth="1.6" strokeDasharray="2.2 2" />
        </svg>
      )
    case 'ring-part':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="3.6" stroke="currentColor" strokeOpacity="0.3" strokeWidth="1.8" />
          <path d="M6 2.4A3.6 3.6 0 0 1 9.6 6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
      )
    case 'horizon':
      return (
        <svg {...common}>
          <path d="M2.2 8.6h7.6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <path d="M3.6 8.6a2.4 2.4 0 0 1 4.8 0" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      )
    case 'ban':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="4" stroke="currentColor" strokeWidth="1.6" />
          <path d="M3.2 8.8 8.8 3.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      )
    case 'check':
      return (
        <svg {...common}>
          <path d="M2.6 6.4 4.9 8.7 9.4 3.6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      )
    case 'bang':
      return (
        <svg {...common}>
          <path d="M6 2.2 10.6 9.8H1.4z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
          <path d="M6 5.2v1.9" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
          <circle cx="6" cy="8.5" r="0.65" fill="currentColor" />
        </svg>
      )
    case 'slash':
      return (
        <svg {...common}>
          <circle cx="6" cy="6" r="4.1" fill="currentColor" fillOpacity="0.18" />
          <circle cx="6" cy="6" r="4.1" stroke="currentColor" strokeWidth="1.5" />
          <path d="M3.6 6h4.8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      )
    case 'bolt':
      return (
        <svg {...common}>
          <path d="M6.9 1.4 2.9 6.9h2.5l-.6 3.7 4.2-5.6H6.4z" fill="currentColor" />
        </svg>
      )
  }
}

export function StateChip({
  state,
  date,
  label,
  size = 'md',
  live,
  title,
  className,
}: {
  /**
   * The vocabulary, or a raw server string. The wider type is deliberate: the
   * narrow one only ever produced `as never` at the call sites handing over a
   * value from the wire, which defeated the check and crashed at runtime
   * instead. Recognised spellings are normalised; anything else renders as a
   * neutral chip carrying the word verbatim.
   */
  state: HelixState | (string & {})
  /** Required by `sunset` — a withdrawal with no date is not a plan. */
  date?: string
  /** Overrides the word. The colour and glyph stay put. */
  label?: string
  size?: 'sm' | 'md'
  /** Opt-in pulse. Off by default: governance surfaces do not animate. */
  live?: boolean
  title?: string
  className?: string
}) {
  /**
   * A state this component cannot name must not take the page down with it.
   *
   * `SPEC[state]` was indexed directly, so any caller handing over a string
   * outside the vocabulary — and one did, casting a certification level through
   * `as never` — dereferenced `undefined.tone` and threw inside render. React
   * unmounts the whole tree on a render throw, so a single unrecognised word in
   * one table cell blanked the entire Product Metrics screen.
   *
   * The spelling is normalised first (the server's `steward_verified` is the
   * same state as `steward-verified`), and anything still unrecognised renders
   * as a quiet neutral chip carrying the raw word. Showing what the server said,
   * uncoloured, is honest; guessing a colour for an unknown governance state
   * would not be.
   */
  const known: HelixState | undefined = Object.prototype.hasOwnProperty.call(SPEC, state)
    ? (state as HelixState)
    : normalizeState(state)
  const spec: Spec = (known && SPEC[known]) || { tone: 'muted', hollow: true, glyph: 'dash-ring' }
  const hex = spec.tone === 'ink' ? INK[900] : TONE[spec.tone]
  const word = label ?? (known ? STATE_LABEL[known] : String(state).replace(/[_-]+/g, ' '))
  const px = size === 'sm' ? 'px-1.5 py-[3px] text-[10px]' : 'px-2 py-1 text-[11px]'

  const style = spec.solid
    ? { background: hex, color: '#ffffff', border: `1px solid ${hex}` }
    : spec.hollow
      ? { background: 'transparent', color: hex, border: `1px dashed ${hex}59` }
      : { background: `${hex}14`, color: hex, border: `1px solid ${hex}33` }

  return (
    <span
      className={cx(
        'inline-flex items-center gap-1.5 whitespace-nowrap rounded-md font-mono font-medium leading-none',
        px,
        known === 'errored' && 'uppercase tracking-[0.08em]',
        className,
      )}
      style={style}
      title={title ?? (known === 'sunset' && date ? `Withdrawal scheduled for ${date}` : undefined)}
      data-state={known ?? String(state)}
    >
      <span className={cx('relative inline-flex shrink-0', live && 'motion-safe:animate-pulse')}>
        <Glyph kind={spec.glyph} size={size === 'sm' ? 8 : 9} />
      </span>
      <span className={cx(spec.struck && 'line-through decoration-[1.5px]')}>{word}</span>
      {known === 'sunset' && date && (
        <span className="font-normal opacity-70">{date}</span>
      )}
    </span>
  )
}

/**
 * The same chip, narrowed to the four check outcomes. Exists so a readiness
 * board reads `<CheckChip state="errored"/>` and cannot accidentally be handed
 * a lifecycle state that would make no sense in that column.
 */
export function CheckChip(props: Omit<Parameters<typeof StateChip>[0], 'state' | 'date'> & { state: CheckState }) {
  return <StateChip {...props} />
}
