import { useState } from 'react'
import { useNavigate, useOutletContext } from 'react-router-dom'
import { Settings, Sliders, Trash2, Users } from 'lucide-react'
import { Chip, Section } from '../../components/ui'
import { DeleteLakeDialog } from '../../components/DeleteLakeDialog'
import { StewardshipEditor } from '../../components/TrustPanel'
import { api } from '../../lib/api'

/** The lake's owners, its sensitivity defaults and its retrieval configuration. */
export function TabSettings() {
  const { lakeId, overview } = useOutletContext<any>()
  const lake = overview?.lake ?? {}
  const navigate = useNavigate()
  const [confirming, setConfirming] = useState(false)

  return (
    <div className="space-y-5">
      {confirming && (
        <DeleteLakeDialog
          lakeId={lakeId}
          lakeName={lake.name}
          onClose={() => setConfirming(false)}
          onDone={(message, res) => {
            setConfirming(false)
            if (res.lake_deleted) navigate('/lakes', { state: { toast: message } })
          }}
        />
      )}
      <Section title="Lake" icon={<Settings size={15} />}>
        <dl className="grid gap-x-8 gap-y-3 sm:grid-cols-2">
          <Field label="Name" value={lake.name} />
          <Field label="Key" value={lake.key} mono />
          <Field label="Status" value={lake.status} />
          <Field label="Identifier" value={lake.id} mono />
        </dl>
        <p className="mt-4 text-[12px] leading-relaxed text-ink-500">
          Visible to the Creators and Reviewers bound to it. Widening it is an approved act.
          </p>
      </Section>

      <Section
        title="Retrieval configuration"
        icon={<Sliders size={15} />}
      >
        <div className="flex flex-wrap gap-2">
          <Chip variant="brand" title="The ruled default. No external call in the hot path at all.">
            seeder · lexical
          </Chip>
          <Chip title="The retrieval cap. Not a graph limit — impacted_by is deliberately unbounded.">
            max depth · 3
          </Chip>
          <Chip>token budget · 24,000</Chip>
          <Chip title="3–6, not 15–20. Returns diminish fast and irrelevant examples actively mislead.">
            exemplars · 4
          </Chip>
          <Chip title="warn past stale_after — except confidential and pii concepts, which refuse by default.">
            staleness · warn
          </Chip>
        </div>
        <p className="mt-3 text-[12px] leading-relaxed text-ink-500">Version-pinned and promotable. Read once per serving index, never hot-reloaded.</p>
      </Section>

      <Section
        title="Ownership and stewardship"
        icon={<Users size={15} />}
        sub="Who answers for this lake's shared meaning. Every change of hands lands in the ledger."
      >
        <StewardshipEditor
          productId={lakeId}
          ownerUserId={lake.owner_user_id ?? null}
          stewardUserId={lake.steward_user_id ?? null}
          onSaved={() => {}}
          saveVia={(body) => api.updateLake(lakeId, body)}
        />
      </Section>

      {/* Last, and visually separate. A destructive action beside a routine one
          gets clicked by muscle memory. */}
      <Section title="Delete this lake" icon={<Trash2 size={15} />} tone="danger">
        <p className="text-[12.5px] leading-relaxed text-ink-600">
          Deletes the lake with every product in it: each version stops serving and every grant and share is
          revoked. Its concepts, history and ledger entries are kept; connections stay with the workspace.
        </p>
        <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">
          A product in Prod needs the lake's name typed; an owner's deletion then waits for a workspace admin.
        </p>
        <button
          className="btn btn-light mt-3 hover:!border-danger hover:!text-danger"
          onClick={() => setConfirming(true)}
        >
          <Trash2 size={14} /> Delete lake
        </button>
      </Section>
    </div>
  )
}

function Field({ label, value, mono }: { label: string; value?: string; mono?: boolean }) {
  return (
    <div>
      <dt className="text-[10.5px] font-semibold uppercase tracking-[0.1em] text-ink-400">{label}</dt>
      <dd className={`mt-0.5 text-[13px] text-ink-800 ${mono ? 'font-mono text-[11.5px]' : ''}`}>
        {value ?? '—'}
      </dd>
    </div>
  )
}
