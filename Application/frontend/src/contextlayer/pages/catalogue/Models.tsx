import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  Check,
  Cpu,
  KeyRound,
  Loader2,
  Pencil,
  Plug,
  Plus,
  Trash2,
  X,
  Zap,
} from 'lucide-react'
import { BrandMark } from '../../components/BrandMark'
import { api, useApi, type HelixError } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, PageHeader, Section, cx } from '../../components/ui'
import { ModelTable } from '../../../shared/catalogue/ModelTable'
import type { CatalogueAdapter } from '../../../shared/catalogue/types'
import { useCapability, useGuard } from '../../lib/capabilities'

/**
 * The Model Catalogue.
 *
 * **Registering a model is a vendor and data-exposure decision**, not a config
 * edit: it says our context may be sent to this provider, under this key, for
 * these jobs. That is why it sits in the Catalogue beside data sources, and why
 * the key goes to the same vault a database password does — written once, never
 * displayed, no reveal endpoint.
 *
 * **Models are REGISTERED here and chosen elsewhere.** A model is picked once
 * per lake or product, at Compose, and every model-assisted step for that
 * product then resolves it: generation, the semantic build, the playground,
 * retrieval, indexing. There is no second place to bind one.
 *
 * A per-slot binding control used to live on this page and has been removed.
 * Two screens that both decide which model answers is one screen too many, and
 * the one nobody opens is always the one that is wrong -- this deployment had
 * every slot pointing at a model in a different organisation while the lake
 * had chosen its own.
 */
/**
 * How this product reaches the shared registry.
 *
 * Helix calls helix-core on its own base URL with its own auth; Agent Fabric
 * calls agentcore. Since the registries were unified they read the same table --
 * through different services, which is exactly why the data layer is injected
 * rather than shared.
 *
 * `environments` and `visibility` are declared FALSE, not left to default. Helix
 * has no UAT/PROD model and no visibility scopes yet, and a table that renders
 * those columns empty reports missing DATA when the truth is a missing FEATURE.
 */
const helixAdapter: CatalogueAdapter = {
  product: 'helix',
  list: async () => ((await api.catalogueModels()) as any).models ?? [],
  remove: async (id: string) => {
    await api.deleteModel(id)
  },
  test: async (id: string) => {
    const r: any = await api.testModel(id)
    return { ok: !!r.ok, detail: r.detail ?? (r.ok ? 'ready' : 'no detail returned') }
  },
  can: {
    create: true,
    remove: true,
    test: true,
    // ALL FOUR ARE HELIX'S NOW. They were declared unsupported while Helix had
    // no environment or tenancy model; gate 5 gave it both, and they are
    // columns on the one shared row rather than anything copied — a model
    // scoped to a workspace here IS the department-scoped model in Agent
    // Fabric. Rendering them makes the two catalogues say the same thing.
    environments: true,
    visibility: true,
    rateLimits: true,
  },
}


export function Models() {
  const { data: cat } = useApi<any>(() => api.catalogueProviders(), [])
  const { data, error, loading, reload } = useApi<any>(() => api.catalogueModels(), [])
  const [adding, setAdding] = useState(false)
  //: The row being edited, or null. Holds the row itself rather than an id so
  //: the form prefills without a second fetch.
  const [editing, setEditing] = useState<any | null>(null)
  const modelGuard = useGuard('catalogue', 'model.manage')
  // GATE 5 (maker-checker §6.5). `role.grant` is the admin tier's own
  // capability: holders register directly; everyone else who may manage
  // models — a Creator — REQUESTS, and an admin decides it from My Work.
  const isModelAdmin = useCapability('role.grant').allowed
  const [busy, setBusy] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<any>(null)
  const [deleteError, setDeleteError] = useState<HelixError | null>(null)
  const [testResult, setTestResult] = useState<Record<string, any>>({})

  const models: any[] = data?.models ?? []

  async function test(id: string) {
    setBusy(id)
    try {
      const r: any = await api.testModel(id)
      setTestResult((prev) => ({ ...prev, [id]: r }))
      reload()
    } finally {
      setBusy(null)
    }
  }

  /**
   * Delete, with the binding guard surfaced rather than swallowed.
   *
   * The server refuses a model that a task slot points at, and names the slots.
   * Showing that refusal verbatim is the whole value of it — a generic
   * "could not delete" would leave somebody hunting for which slot, on a
   * different screen.
   */
  async function remove(id: string) {
    setBusy(id)
    setDeleteError(null)
    try {
      await api.deleteModel(id)
      setConfirming(null)
      reload()
    } catch (e) {
      setDeleteError(e as HelixError)
    } finally {
      setBusy(null)
    }
  }

  const confirmDialog = confirming && (
    <div className="fixed inset-0 z-50 grid place-items-center p-4">
      <div
        className="absolute inset-0 bg-ink-900/25 backdrop-blur-[2px]"
        onClick={() => {
          setConfirming(null)
          setDeleteError(null)
        }}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Delete model registration"
        className="relative w-full max-w-[460px] overflow-hidden rounded-2xl border border-ink-900/10 bg-paper shadow-overlay"
      >
        <div className="px-5 py-4">
          <h3 className="heading-intro">
            Delete {confirming.name}?
          </h3>
          <p className="mt-2 text-[12.5px] leading-relaxed text-ink-600">
            The registration and its stored key are removed. The ledger keeps the record.
          </p>
          <div className="mt-3 rounded-lg border border-ink-900/[0.08] bg-paper-50 px-3 py-2 text-[11.5px] text-ink-600">
            <div className="font-mono">{confirming.model_name}</div>
            <div className="text-ink-400">{confirming.provider}</div>
          </div>
          {deleteError && (
            <div className="mt-3">
              <ErrorNote error={deleteError} />
            </div>
          )}
        </div>
        <div className="flex items-center justify-end gap-2 border-t border-ink-900/[0.07] bg-paper-50 px-5 py-3">
          <button
            className="btn btn-light"
            onClick={() => {
              setConfirming(null)
              setDeleteError(null)
            }}
          >
            Cancel
          </button>
          <button
            className="btn btn-brand"
            disabled={busy === confirming.id}
            onClick={() => remove(confirming.id)}
          >
            {busy === confirming.id ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <Trash2 size={14} />
            )}
            Delete
          </button>
        </div>
      </div>
    </div>
  )

  return (
    <div className="space-y-5 animate-fade-up">
      {confirmDialog}
      {/* No header action by product decision — the one entry point is the
          button beside the table (and the empty state's), so the page never
          shows two ways to start the same act. */}
      <PageHeader
        eyebrow="Catalogue"
        title="Models"
        sub="Manage the models approved for Context Helix."
      />

      {adding && (
        <ModelForm
          mode={isModelAdmin ? 'register' : 'request'}
          providers={cat?.providers ?? []}
          onDone={() => {
            setAdding(false)
            reload()
          }}
          onCancel={() => setAdding(false)}
        />
      )}

      {/* EDIT IS THE SAME FORM. A second component collecting the same
          fourteen fields is a second place for them to drift; `initial`
          prefills it and the mode picks which call `submit` makes. */}
      {editing && (
        <ModelForm
          mode="edit"
          initial={editing}
          providers={cat?.providers ?? []}
          onDone={() => {
            setEditing(null)
            reload()
          }}
          onCancel={() => setEditing(null)}
        />
      )}

      <Section
        title="Registered models"
        icon={<Cpu size={15} />}
        sub="The API key is never returned by any endpoint — only whether one is present."
        bodyClass="p-0"
      >
        {loading && <Loading rows={3} />}
        {error && (
          <div className="p-5">
            <ErrorNote error={error} />
          </div>
        )}

        {data && models.length === 0 && (
          <Empty
            icon={<Cpu size={19} />}
            title="No model registered."
            action={
              adding ? undefined : (
                <button className="btn btn-brand" onClick={() => setAdding(true)}>
                  <Plus size={14} /> {isModelAdmin ? 'Register a model' : 'Request a model'}
                </button>
              )
            }
          />
        )}

        {models.length > 0 && (
          <div className="p-5">
            {/* AGENT FABRIC'S TABLE, RENDERED HERE.
              * One design across both sub-products, from `src/shared/catalogue`.
              * It is primitive-free — plain elements and Tailwind — because
              * Agent Fabric builds on shadcn under `@/components/ui` and this
              * product has its own set, and neither resolves in the other. A
              * shared component that reached for either would be shared in name
              * only.
              *
              * The adapter carries what differs: this product's API client, and
              * which columns it can honestly fill. Environment, Visibility and
              * the rate limits were Agent-Fabric-only while Helix had no
              * environment or tenancy model; gate 5 gave it both, so Helix now
              * declares all four and the two catalogues say the same thing
              * about the same row. Actions is still earned — a Creator has no
              * actions, and its column is dropped rather than left blank. */}
            <ModelTable
              /* Delete is the admin tier's act — a Creator requests models
                 in and cannot take them away. */
              adapter={{ ...helixAdapter, can: { ...helixAdapter.can, remove: isModelAdmin } }}
              models={models.map((m: any) => ({
                id: m.id,
                name: m.name,
                provider: m.provider,
                model_name: m.model_name,
                base_url: m.base_url,
                model_type: m.model_type,
                status: m.status,
                has_key: m.has_key,
                products: m.products,
                // The four columns Agent Fabric has always shown, now that the
                // list endpoint returns them.
                environments: m.environments,
                visibility_scope: m.visibility_scope,
                rate_limit_rpm: m.rate_limit_rpm,
                rate_limit_tpm: m.rate_limit_tpm,
                last_test_ok: m.last_test_ok,
                last_test_detail: m.last_test_detail,
                last_tested_at: m.last_tested_at,
                // Mapped explicitly, like every other field here. The table
                // renders a dash for an absent value, so omitting this would
                // have produced an empty Created column that looked like
                // missing DATA rather than a field nobody passed through.
                created_at: m.created_at,
              }))}
              loading={loading}
              onChanged={reload}
              /* THE ORIGINAL ROW, not the mapped one. The table is given the
                 columns it renders; the form needs the ones it does not —
                 visibility, environments, rate limits, default params — so
                 look the row back up rather than widening `CatalogueModel`
                 with fields no table cell shows.

                 Undefined for a Creator, and `RowMenu` renders nothing when
                 it has neither action. The server refuses the PATCH too. */
              onEdit={
                isModelAdmin
                  ? (m) => setEditing(models.find((x: any) => x.id === m.id) ?? m)
                  : undefined
              }
              actionSlot={
                <button
                  className="btn btn-brand h-10"
                  onClick={() => setAdding((v) => !v)}
                  disabled={modelGuard.denied}
                  title={modelGuard.reason ?? undefined}
                >
                  {adding ? <X size={14} /> : <Plus size={14} />}{' '}
                  {adding ? 'Cancel' : isModelAdmin ? 'Register a model' : 'Request a model'}
                </button>
              }
            />
          </div>
        )}
      </Section>
    </div>
  )
}

function ModelForm({
  providers,
  onDone,
  onCancel,
  mode,
  initial,
}: {
  providers: any[]
  onDone: () => void
  onCancel: () => void
  /** `register` lands the model live; `request` sends it for approval; `edit`
   *  changes one that already exists. The fields are identical in all three —
   *  the tier and the verb are what differ, not the description. */
  mode: 'register' | 'request' | 'edit'
  /** The row being edited. Required for `edit`, ignored otherwise. */
  initial?: any
}) {
  const registering = mode === 'register'
  const editing = mode === 'edit'
  /* GATE 5, the maker's half — AgentCore's Request Model form in Helix
   * vocabulary, minus Orchestrator Chat / Agent Canvas (Agent Fabric
   * surfaces). Products default to BOTH: one approval, one shared registry
   * row, both pickers. Tenancy applies to both products for the same reason —
   * it is a column on the one row. */
  // PREFILLED FROM THE ROW WHEN EDITING. `useState(x)` reads its argument once,
  // on mount — which is exactly right here, because the dialog is mounted fresh
  // per row (`editing &&` in the parent) and unmounted on close. A row whose
  // stored value is null falls back to the same default a new model gets.
  const init = initial ?? {}
  const envsOf = (v: any): 'uat' | 'prod' | 'both' => {
    const list = Array.isArray(v) ? v.map(String) : []
    if (list.includes('uat') && list.includes('prod')) return 'both'
    return list.includes('prod') ? 'prod' : 'uat'
  }
  const [provider, setProvider] = useState(init.provider ?? 'openai')
  const [name, setName] = useState(init.name ?? '')
  const [modelName, setModelName] = useState(init.model_name ?? '')
  const [baseUrl, setBaseUrl] = useState(init.base_url ?? '')
  // Never prefilled: the key is not returned by any endpoint. Blank means
  // "unchanged" on edit, which is what the placeholder says.
  const [apiKey, setApiKey] = useState('')
  const [products, setProducts] = useState<('helix' | 'agentfabric')[]>(
    Array.isArray(init.products) && init.products.length
      ? (init.products as ('helix' | 'agentfabric')[])
      : ['helix', 'agentfabric'],
  )
  const [envChoice, setEnvChoice] = useState<'uat' | 'prod' | 'both'>(
    initial ? envsOf(init.environments) : 'uat',
  )
  // 'workspace' is Helix's word for what Agent Fabric calls a department —
  // one org unit, two product vocabularies. The server normalises. It stores
  // `department`, so map it back for the control that offers `workspace`.
  const [visibility, setVisibility] = useState<'private' | 'workspace' | 'organization'>(
    init.visibility_scope === 'department'
      ? 'workspace'
      : (init.visibility_scope as any) ?? 'private',
  )
  const [temperature, setTemperature] = useState(
    init.temperature == null ? '' : String(init.temperature),
  )
  const [maxTokens, setMaxTokens] = useState(
    init.max_output_tokens == null ? '' : String(init.max_output_tokens),
  )
  const [rpm, setRpm] = useState(init.rate_limit_rpm == null ? '' : String(init.rate_limit_rpm))
  const [tpm, setTpm] = useState(init.rate_limit_tpm == null ? '' : String(init.rate_limit_tpm))
  const [active, setActive] = useState<boolean>(init.is_active ?? true)
  const [project, setProject] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const [error, setError] = useState<HelixError | null>(null)
  // The sanity check. Submit stays disabled until THIS configuration tested
  // OK — and any edit to a connection field voids the pass, because the test
  // certified the exact provider/model/URL/key it was run against.
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<{ ok: boolean; detail?: string; remediation?: string } | null>(null)

  const p = providers.find((x) => x.id === provider)

  // THE PROVIDER'S OWN CATALOGUE, fetched when the provider changes.
  //
  // Free models only. A provider like OpenRouter serves 388 ids, and a list
  // that long is not a suggestion -- it is a scroll. The free ones are what
  // somebody is looking for when they are trying a provider out, and they are
  // the ones this box can usefully shortlist.
  //
  // Merged with the static `suggested` rather than replacing it, because the
  // two answer different questions: `suggested` is what we recommend (and can
  // include an embedding model, which no provider's `/models` returns), while
  // this is what the provider says it is serving right now.
  const [liveModels, setLiveModels] = useState<string[]>([])
  useEffect(() => {
    let cancelled = false
    setLiveModels([])
    if (!provider) return
    api.catalogueProviderModels(provider, true)
      .then((r) => { if (!cancelled) setLiveModels(r?.models ?? []) })
      // Best effort. This fills a convenience; a provider that will not answer
      // must not stop somebody registering a model they already know.
      .catch(() => { if (!cancelled) setLiveModels([]) })
    return () => { cancelled = true }
  }, [provider])

  const modelOptions = Array.from(
    new Set([...(p?.suggested ?? []), ...liveModels]),
  )

  function voidTest() {
    setTestResult(null)
  }

  async function testConnection() {
    setTesting(true)
    setError(null)
    try {
      const r = await api.testModelConnection({
        provider,
        model_name: modelName,
        base_url: baseUrl || undefined,
        api_key: apiKey || undefined,
      })
      setTestResult(r)
    } catch (e) {
      setTestResult({ ok: false, detail: (e as HelixError)?.message ?? 'the test could not run' })
    } finally {
      setTesting(false)
    }
  }

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      const shared = {
        name,
        provider,
        model_name: modelName,
        base_url: baseUrl || undefined,
        api_key: apiKey || undefined,
        products,
        environments: (envChoice === 'both' ? ['uat', 'prod'] : [envChoice]) as ('uat' | 'prod')[],
        visibility_scope: visibility,
        temperature: temperature ? Number(temperature) : undefined,
        max_output_tokens: maxTokens ? Number(maxTokens) : undefined,
        rate_limit_rpm: rpm ? Number(rpm) : undefined,
        rate_limit_tpm: tpm ? Number(tpm) : undefined,
      }
      if (editing) {
        // NULL, NOT UNDEFINED, for the four optional numbers. The server
        // writes only the fields the request carries, so `undefined` (which
        // JSON drops) would mean "leave it alone" and an emptied box would
        // silently keep its old value. `null` is the caller saying "clear it".
        await api.updateModel(initial.id, {
          ...shared,
          api_key: apiKey || undefined, // blank = unchanged; never clears
          temperature: temperature ? Number(temperature) : null,
          max_output_tokens: maxTokens ? Number(maxTokens) : null,
          rate_limit_rpm: rpm ? Number(rpm) : null,
          rate_limit_tpm: tpm ? Number(tpm) : null,
          is_active: active,
        })
      } else if (registering) await api.registerModel(shared)
      else await api.requestModel({ ...shared, project, reason })
      setDone(true)
      onDone()
    } catch (e) {
      setError(e as HelixError)
    } finally {
      setBusy(false)
    }
  }

  const labelCls = 'text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500'

  return (
    <Section
      title={editing ? 'Edit model' : registering ? 'Register a model' : 'Request a model'}
      icon={editing ? <Pencil size={15} /> : <Plus size={15} />}
      sub={
        editing
          ? 'Update this registration. The key box is blank because a stored key is never returned — leave it blank to keep the current one.'
          : registering
          ? 'Configure the model and register it. It is live on save, in every product and at the tenancy you name here — one registry, both products.'
          : 'Configure the model and submit. A Department Admin or Super Admin decides it from My Work; it appears in no picker until they do.'
      }
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="block">
          <span className={cx('flex items-center gap-2', labelCls)}>
            Provider
            <BrandMark kind={provider} size={18} label="" />
          </span>
          <select
            value={provider}
            onChange={(e) => {
              setProvider(e.target.value)
              setBaseUrl('')
              setModelName('')
              voidTest()
            }}
            className="field-input mt-1.5 w-full text-[13px]"
          >
            {providers.map((x) => (
              <option key={x.id} value={x.id}>
                {x.label}
              </option>
            ))}
          </select>
          {p?.note && (
            <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">{p.note}</span>
          )}
        </label>

        <div className="block">
          <span className={labelCls}>Available in these products</span>
          <div className="mt-1.5 flex gap-2">
            {([
              ['helix', 'Context Helix'],
              ['agentfabric', 'Agent Fabric'],
            ] as const).map(([id, label]) => {
              const on = products.includes(id)
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() =>
                    setProducts((prev) => {
                      const next = on ? prev.filter((x) => x !== id) : [...prev, id]
                      return next.length ? next : prev
                    })
                  }
                  className={cx(
                    'rounded-md border px-3 py-1.5 text-[12px] font-medium transition',
                    on
                      ? 'border-brand-500 bg-brand-500/10 text-brand-700'
                      : 'border-ink-900/[0.12] text-ink-500 hover:bg-ink-900/[0.03]',
                  )}
                >
                  {label}
                </button>
              )
            })}
          </div>
          <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
            One approval covers both. Both products read one registry.
          </span>
        </div>

        <label className="block">
          <span className={labelCls}>Display name</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. GPT-4.1 for Analytics"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>

        <label className="block">
          <span className={labelCls}>Model</span>
          <input
            value={modelName}
            onChange={(e) => { setModelName(e.target.value); voidTest() }}
            placeholder={p?.suggested?.[0] ?? 'the provider’s model identifier'}
            className="field-input mt-1.5 w-full font-mono text-[12.5px]"
            list="suggested-models-request"
          />
          <datalist id="suggested-models-request">
            {modelOptions.map((sm: string) => (
              <option key={sm} value={sm} />
            ))}
          </datalist>
          {liveModels.length > 0 && (
            <span className="mt-1 block text-[11px] text-ink-400">
              {liveModels.length} free model{liveModels.length === 1 ? '' : 's'} available
              — or type any model id.
            </span>
          )}
        </label>

        <label className="block">
          <span className={labelCls}>Base URL {p?.base_url ? '(optional)' : '(required)'}</span>
          <input
            value={baseUrl}
            onChange={(e) => { setBaseUrl(e.target.value); voidTest() }}
            placeholder={p?.base_url ?? 'https://your-endpoint/v1'}
            className="field-input mt-1.5 w-full font-mono text-[12.5px]"
          />
        </label>

        <div className="block">
          <span className={labelCls}>Environment</span>
          <div className="mt-1.5 flex gap-2">
            {([
              ['uat', 'UAT'],
              ['prod', 'PROD'],
              ['both', 'UAT + PROD'],
            ] as const).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => setEnvChoice(id)}
                className={cx(
                  'rounded-md border px-3 py-1.5 text-[12px] font-medium transition',
                  envChoice === id
                    ? 'border-brand-500 bg-brand-500/10 text-brand-700'
                    : 'border-ink-900/[0.12] text-ink-500 hover:bg-ink-900/[0.03]',
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
            UAT + PROD submits a single approval for both environments.
          </span>
        </div>

      </div>

      <label className="mt-4 block">
        <span className={labelCls}>API key</span>
        <input
          type="password"
          value={apiKey}
          onChange={(e) => { setApiKey(e.target.value); voidTest() }}
          placeholder={p?.key_hint ?? 'provider key'}
          className="field-input mt-1.5 w-full font-mono text-[12.5px]"
        />
        <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
          Written straight to the vault. Never stored on the model row and never
          returned by any endpoint.
        </span>
      </label>

      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <label className="block">
          <span className={labelCls}>Visibility scope</span>
          <select
            value={visibility}
            onChange={(e) => setVisibility(e.target.value as any)}
            className="field-input mt-1.5 w-full text-[13px]"
          >
            <option value="private">private</option>
            <option value="workspace">workspace</option>
            <option value="organization">organization</option>
          </select>
          <span className="mt-1 block text-[10.5px] leading-snug text-ink-400">
            Applies to both products — a workspace here is a department in
            Agent Fabric. Organization routes to a Super Admin; workspace to
            your Department Admin.
          </span>
        </label>
      </div>

      <div className="mt-4 grid gap-4 sm:grid-cols-4">
        <label className="block">
          <span className={labelCls}>Temperature (0–2)</span>
          <input
            value={temperature}
            onChange={(e) => setTemperature(e.target.value)}
            placeholder="Optional"
            inputMode="decimal"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Max output tokens</span>
          <input
            value={maxTokens}
            onChange={(e) => setMaxTokens(e.target.value)}
            placeholder="e.g. 4096"
            inputMode="numeric"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Requests / minute</span>
          <input
            value={rpm}
            onChange={(e) => setRpm(e.target.value)}
            placeholder="Unlimited"
            inputMode="numeric"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
        <label className="block">
          <span className={labelCls}>Tokens / minute</span>
          <input
            value={tpm}
            onChange={(e) => setTpm(e.target.value)}
            placeholder="Unlimited"
            inputMode="numeric"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
      </div>

      {/* THE ACTIVE SWITCH, on the edit dialog only. Registration decides this
        * from its own probe and a request has nothing to activate yet, so on
        * those two doors a checkbox would be a control that contradicts the
        * screen beside it. Unchecking here writes BOTH `is_active` and
        * `status`, because Agent Fabric's pickers read one and Helix's read
        * the other. */}
      {editing && (
        <label className="mt-4 flex items-start gap-2.5">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={active}
            onChange={(e) => setActive(e.target.checked)}
          />
          <span>
            <span className="block text-[13px] font-medium text-ink-900">Active</span>
            <span className="block text-[11.5px] text-ink-400">
              An inactive model stays registered and is offered in no picker, in
              either product.
            </span>
          </span>
        </label>
      )}

      {/* A REQUEST needs a justification; a registration is the decision
        * itself, so an admin is not asked to argue with themselves. An EDIT is
        * an admin act too, so it is not asked either. */}
      {!registering && !editing && (
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <label className="block">
          <span className={labelCls}>Project <span className="normal-case text-danger">*</span></span>
          <input
            value={project}
            onChange={(e) => setProject(e.target.value)}
            placeholder="e.g. Customer Support Revamp"
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
        <label className="block sm:col-span-2">
          <span className={labelCls}>Reason <span className="normal-case text-danger">*</span></span>
          <textarea
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Tell admins why this model is needed and the expected use-case."
            rows={3}
            className="field-input mt-1.5 w-full text-[13px]"
          />
        </label>
        </div>
      )}

      {error && (
        <div className="mt-3">
          <ErrorNote error={error} />
        </div>
      )}

      {testResult && (
        <div
          className={cx(
            'mt-3 rounded-lg border px-3 py-2 text-[12px]',
            testResult.ok
              ? 'border-ok/25 bg-ok/[0.06] text-ink-700'
              : 'border-danger/25 bg-danger/[0.06] text-ink-700',
          )}
        >
          <span className="font-semibold">
            {testResult.ok ? 'Connection OK' : 'Connection failed'}
          </span>
          {testResult.detail ? ' — ' + testResult.detail : ''}
          {!testResult.ok && testResult.remediation && (
            <span className="block text-ink-500">{testResult.remediation}</span>
          )}
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button className="btn btn-light" onClick={onCancel} disabled={busy}>
          <X size={14} /> Cancel
        </button>
        <button
          className="btn btn-light"
          onClick={testConnection}
          disabled={testing || !modelName.trim() || !apiKey.trim()}
        >
          {testing ? <Loader2 size={14} className="animate-spin" /> : <Zap size={14} />}
          Test Connection
        </button>
        <button
          className="btn btn-brand"
          onClick={submit}
          disabled={
            busy || done ||
            // A PASSING TEST IS NOT REQUIRED TO EDIT, and requiring it would
            // make the dialog unusable: the stored key is never returned, so
            // `testConnection` has nothing to authenticate with unless the
            // person retypes a key they may not have. Registration is
            // different — it carries the key it is about to store, so the
            // check is free there and stays mandatory.
            (!editing && !testResult?.ok) ||
            // ...but a test that was RUN and FAILED still blocks, in every
            // mode. Saving over a configuration you just watched fail is
            // never the intent.
            testResult?.ok === false ||
            name.trim().length < 2 || !modelName.trim() ||
            (!registering && !editing && (!project.trim() || !reason.trim()))
          }
          title={
            editing || testResult?.ok
              ? undefined
              : 'A successful connection test is required before submitting.'
          }
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
          {editing ? 'Save changes' : registering ? 'Register' : 'Submit model request'}
        </button>
        <span className="text-[11.5px] text-ink-400">
          {editing
            ? 'Testing is optional here and needs a key typed in — a stored one cannot be read back.'
            : 'A successful connection test is mandatory — the server enforces the same check.'}
        </span>
      </div>
    </Section>
  )
}
