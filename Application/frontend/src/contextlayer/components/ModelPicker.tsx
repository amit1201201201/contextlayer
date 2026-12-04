import { useMemo, useState } from 'react'
import { Cpu } from 'lucide-react'

import { api, useApi } from '../lib/api'
import { getPreferredModel, setPreferredModel } from '../lib/http'

/**
 * Choose your model — at the point of use, not in the Catalogue.
 *
 * The dropdown groups every registration you can reach (yours, the workspace
 * admin's, the super admin's — the catalogue is org-scoped and RLS already
 * decides reach) by provider. Picking one sends `X-Helix-Model` on every
 * request, so each model-assisted step — Autopilot plan and chat, concept
 * induction, description drafting — resolves YOUR choice.
 *
 * **Embedding models are deliberately not listed.** This control expresses one
 * preference — what to *reason* with — and that says nothing about which
 * vector space the index should be written into. Offering `text-embedding-3-
 * small` here invited a choice that silently broke every chat step, and
 * choosing a chat model used to break embedding the other way (the provider
 * answered a raw 403). Embedding is infrastructure: it resolves from its own
 * slot, and the server ignores this header for it regardless.
 *
 * "Platform default" falls back to whatever the admin bound (or the
 * deterministic no-model behaviour each step declares). `eval.judge` ignores
 * this choice server-side, always: the person shipping a change must not
 * pick the model that grades it.
 */

/** The same name test the server uses to tell the kinds apart. */
const EMBEDDING_HINTS = ['embed', 'embedding', 'e5-', 'bge-', 'gte-']
const isEmbedding = (m: { model_name?: string; capabilities?: any }) =>
  Boolean(m.capabilities?.embedding) ||
  EMBEDDING_HINTS.some((h) => (m.model_name ?? '').toLowerCase().includes(h))

const PROVIDER_LABEL: Record<string, string> = {
  openai: 'OpenAI',
  azure_openai: 'Azure OpenAI',
  anthropic: 'Anthropic',
  // Matches the label the register form shows (served by `PROVIDERS` in
  // `model_routes.py`). They were 'Google' here and 'Google Gemini' there, so a
  // model registered under one name appeared in the list under another.
  google: 'Google (AI Studio)',
  vertex: 'Google (Vertex AI)',
  groq: 'Groq',
  openrouter: 'OpenRouter',
  grok: 'Grok (xAI)',
  custom: 'Custom Model',
  openai_compatible: 'OpenAI-compatible',
}

interface Registration {
  key: string
  name: string
  provider: string
  model_name: string
  status: string
  capabilities?: Record<string, unknown> | null
}

export function ModelPicker({ compact = false }: { compact?: boolean }) {
  const { data, loading } = useApi<any>(() => api.catalogueModels(), [])
  const [value, setValue] = useState<string>(getPreferredModel() ?? '')

  const groups = useMemo(() => {
    const rows: Registration[] = (data?.models ?? data ?? []).filter(
      (m: Registration) =>
        (m.status === 'active' || m.status === 'registered') && !isEmbedding(m),
    )
    const byProvider = new Map<string, Registration[]>()
    for (const m of rows) {
      const arr = byProvider.get(m.provider) ?? []
      arr.push(m)
      byProvider.set(m.provider, arr)
    }
    return [...byProvider.entries()].sort((a, b) => a[0].localeCompare(b[0]))
  }, [data])

  // "No models registered yet" is a CLAIM about the organisation, and it was
  // being made before the catalogue had answered — so a workspace with two
  // registered models showed the empty state for as long as the round trip
  // took, directly above a panel listing them.
  const none = !loading && groups.length === 0

  return (
    <label
      className="inline-flex items-center gap-1.5"
      title={
        none
          ? 'No models in the catalogue yet — a workspace admin registers them under Catalogue → Models.'
          : 'What to reason with: Autopilot, induction, drafting. Embedding resolves from its own slot and ignores this. The evaluation judge ignores it, always.'
      }
    >
      {!compact && <Cpu size={12} className="shrink-0 text-ink-400" />}
      <select
        value={value}
        onChange={(e) => {
          setValue(e.target.value)
          setPreferredModel(e.target.value || null)
        }}
        disabled={none || loading}
        className="max-w-[210px] rounded-lg border border-ink-900/[0.12] bg-paper px-2 py-1 text-[11.5px] text-ink-700 outline-none focus:border-brand-500 disabled:opacity-60"
      >
        <option value="">
          {loading
            ? 'Reading the catalogue…'
            : none
              ? 'No models registered yet'
              : 'Choose your model — platform default'}
        </option>
        {groups.map(([provider, models]) => (
          <optgroup key={provider} label={PROVIDER_LABEL[provider] ?? provider}>
            {models.map((m) => (
              <option key={m.key} value={m.key}>
                {m.name} · {m.model_name}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  )
}
