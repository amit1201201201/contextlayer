import { cx, GRADIENT, TONE } from './ui'

/**
 * Attribution — who did this, and on whose authority.
 *
 * The product's accountability claim rests entirely on this component, so it
 * has exactly one rule and it is absolute: **an agent-executed change is never
 * attributed to the agent alone, and never to the person alone.** It reads
 * `Maya Sharma (via Autopilot)` or it is wrong.
 *
 * The two failure modes it exists to make impossible:
 *
 * · *"Autopilot did it."* — nobody is accountable, and the audit trail names a
 *   piece of software as the responsible party. Handed an agent with no
 *   principal, this component says so, loudly, rather than quietly printing the
 *   agent's name and letting the gap pass for an answer.
 * · *"Maya did it."* — technically the authorising binding, but it hides that
 *   the edit was machine-generated, which is the one fact a reviewer most needs
 *   before they decide how hard to look at it.
 *
 * The agent's name is a prop. Nothing here knows what any deployment calls its
 * agents.
 */

export interface Actor {
  /** `user` is a person; `service` a registered service account; `system` the platform itself. */
  kind?: 'user' | 'service' | 'system'
  name?: string | null
  /** The stable identifier, rendered in the tooltip so two Mayas stay distinct. */
  id?: string | null
  /** The binding that authorised the action, e.g. `workspace_admin @ acme.ifs`. */
  binding?: string | null
  href?: string
}

const UNATTRIBUTED = 'Unattributed principal'

/**
 * The plain-text form, for table cells, CSV exports and `title` attributes.
 * Same rule, same output.
 */
export function formatAttribution(actor?: Actor | null, agent?: Actor | null): string {
  const who = actor?.name?.trim()
  const bot = agent?.name?.trim()
  if (bot) return `${who || UNATTRIBUTED} (via ${bot})`
  return who || UNATTRIBUTED
}

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]?.toUpperCase() ?? '')
    .join('')
}

function Avatar({ name, agent, size }: { name: string; agent: boolean; size: number }) {
  return (
    <span className="relative inline-flex shrink-0" style={{ width: size, height: size }}>
      <span
        className="flex items-center justify-center rounded-md font-bold text-white"
        style={{
          width: size,
          height: size,
          fontSize: Math.round(size * 0.42),
          background: name === UNATTRIBUTED ? TONE.muted : GRADIENT.brandSheen,
        }}
        aria-hidden="true"
      >
        {name === UNATTRIBUTED ? '?' : initials(name)}
      </span>
      {agent && (
        // The machine mark. Small, always present, never the whole story.
        <span
          className="absolute -bottom-[3px] -right-[3px] flex items-center justify-center rounded-[4px] border-2 border-white"
          style={{ width: size * 0.52, height: size * 0.52, background: TONE.info }}
          aria-hidden="true"
        >
          <svg viewBox="0 0 12 12" fill="none" style={{ width: size * 0.3, height: size * 0.3 }}>
            <rect x="2.2" y="3.6" width="7.6" height="6" rx="1.6" stroke="#fff" strokeWidth="1.5" />
            <path d="M6 1.4v2.2" stroke="#fff" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        </span>
      )}
    </span>
  )
}

export function Attribution({
  actor,
  agent,
  at,
  size = 'md',
  avatar = false,
  className,
}: {
  /** The principal. A change with no principal is a defect, and reads as one. */
  actor?: Actor | null
  /** The agent that executed it, when one did. */
  agent?: Actor | null
  /** Rendered after the name, as a quiet timestamp. */
  at?: string
  size?: 'sm' | 'md'
  avatar?: boolean
  className?: string
}) {
  const who = actor?.name?.trim() || ''
  const bot = agent?.name?.trim() || ''
  const orphaned = Boolean(bot) && !who
  const display = who || UNATTRIBUTED
  const text = size === 'sm' ? 'text-[11.5px]' : 'text-[12.5px]'

  const tooltip = [
    actor?.id ? `principal ${actor.id}` : null,
    actor?.binding ? `binding ${actor.binding}` : null,
    agent?.id ? `agent ${agent.id}` : null,
    orphaned ? 'This change records no principal. The ledger entry is incomplete.' : null,
  ]
    .filter(Boolean)
    .join(' · ')

  const nameNode = actor?.href && who ? (
    <a href={actor.href} className="font-semibold text-ink-800 hover:text-brand-600 hover:underline">
      {display}
    </a>
  ) : (
    <span
      className={cx(
        'font-semibold',
        actor?.kind === 'service' && 'font-mono text-[11.5px]',
        orphaned ? 'text-danger' : who ? 'text-ink-800' : 'text-ink-400',
      )}
    >
      {display}
    </span>
  )

  return (
    <span
      className={cx('inline-flex min-w-0 items-center gap-2', text, className)}
      title={tooltip || undefined}
    >
      {avatar && <Avatar name={display} agent={Boolean(bot)} size={size === 'sm' ? 20 : 26} />}
      <span className="min-w-0 truncate">
        {nameNode}
        {bot && (
          <span className="ml-1 text-ink-500">
            (via <span className="font-medium text-ink-600">{bot}</span>)
          </span>
        )}
        {actor?.kind === 'service' && !bot && <span className="ml-1 text-ink-400">· service account</span>}
        {at && <span className="ml-1.5 font-mono text-[11px] text-ink-400">{at}</span>}
      </span>
    </span>
  )
}
