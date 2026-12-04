import {
  AlertTriangle, ArrowRight, Check, Gavel, ShieldAlert, ShieldCheck, Sparkles,
} from 'lucide-react'

/**
 * The nine kinds, and how each one reads on screen.
 *
 * Colour carries weight here rather than decoration: a guardrail and an
 * anti-pattern are both "negative" and only one of them refuses anybody, so
 * they must not look alike in a list somebody is approving from.
 */
export const KIND_TONE: Record<
  string,
  { label: string; tone: string; ring: string; Icon: typeof Gavel }
> = {
  guardrail: {
    label: 'Guardrail',
    tone: 'text-rose-700 bg-rose-50 border-rose-200',
    ring: '#e11d48',
    Icon: ShieldAlert,
  },
  policy: {
    label: 'Policy',
    tone: 'text-amber-800 bg-amber-50 border-amber-200',
    ring: '#d97706',
    Icon: Gavel,
  },
  authority: {
    label: 'Authority',
    tone: 'text-indigo-700 bg-indigo-50 border-indigo-200',
    ring: '#4f46e5',
    Icon: ShieldCheck,
  },
  exception: {
    label: 'Exception',
    tone: 'text-violet-700 bg-violet-50 border-violet-200',
    ring: '#7c3aed',
    Icon: Sparkles,
  },
  approval: {
    label: 'Approval',
    tone: 'text-sky-700 bg-sky-50 border-sky-200',
    ring: '#0284c7',
    Icon: Check,
  },
  procedure: {
    label: 'Procedure',
    tone: 'text-teal-700 bg-teal-50 border-teal-200',
    ring: '#0d9488',
    Icon: ArrowRight,
  },
  terminology: {
    label: 'Terminology',
    tone: 'text-cyan-700 bg-cyan-50 border-cyan-200',
    ring: '#0891b2',
    Icon: ArrowRight,
  },
  temporal: {
    label: 'Temporal',
    tone: 'text-emerald-700 bg-emerald-50 border-emerald-200',
    ring: '#059669',
    Icon: ArrowRight,
  },
  anti_pattern: {
    label: 'Anti-pattern',
    tone: 'text-ink-600 bg-ink-50 border-ink-200',
    ring: '#64748b',
    Icon: AlertTriangle,
  },
}

/** The readers, in the order the orchestration ring draws them. */
export const AGENTS: Array<{ key: string; label: string; looks: string }> = [
  { key: 'guardrail', label: 'Guardrail', looks: 'What must never happen, whoever asks' },
  { key: 'policy', label: 'Policy', looks: 'Who may do what, under which conditions' },
  { key: 'authority', label: 'Role & Authority', looks: 'What a role is entitled to' },
  { key: 'exception', label: 'Exception', looks: 'Carve-outs from a rule that would refuse' },
  { key: 'approval', label: 'Approval', looks: 'Who else must agree before it completes' },
  { key: 'terminology', label: 'Terminology', looks: 'Aliases, acronyms and house language' },
  { key: 'temporal', label: 'Temporal', looks: 'Effective dates, expiry and deadlines' },
  { key: 'procedure', label: 'Procedure', looks: 'Steps, and who performs them' },
  { key: 'anti_pattern', label: 'Anti-pattern', looks: 'What has gone wrong before' },
]
