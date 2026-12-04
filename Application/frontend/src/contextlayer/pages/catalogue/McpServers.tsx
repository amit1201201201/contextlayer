import { useMemo, useRef, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  Check,
  Copy,
  KeyRound,
  Plug,
  Plus,
  Radio,
  ShieldCheck,
  Terminal,
  Wrench,
} from 'lucide-react'

import { api, useApi } from '../../lib/api'
import { Badge, Chip, Empty, ErrorNote, Loading, Segmented, Select, cx } from '../../components/ui'
import { FooterBanner, MetricStrip, PageHero, Panel, StatTile, Stepper } from '../../components/patterns'

/**
 * MCP — the door an outside agent knocks on, rebuilt as a workflow.
 *
 * The load-bearing claim is that **MCP is not a second security model**. It is
 * the same policy door as the Copilot and the SDK, wearing a protocol: the same
 * grant, the same masking, the same ledger entry. Whether an answer left through
 * MCP or through the shell is a transport detail, and treating it as a
 * governance question is how organisations end up with a "quick agent
 * integration" that bypasses everything. That paragraph used to sit on the
 * screen; it lives here now, because nobody arrives on this page to read it —
 * they arrive holding a client they are trying to wire up.
 *
 * So the centrepiece is the *consumption* workflow, in the order a developer
 * actually performs it: choose the product, copy the block, paste it into a
 * named file on disk, then check what the agent will be able to call. The
 * endpoint inventory below it is reference material, not the task.
 *
 * Two facts stay on every endpoint row that a plain URL list would omit: the
 * **grant count**, because a server with none serves nobody and that otherwise
 * surfaces as a silent 403 in somebody else's agent logs; and the **serving
 * version**, because an agent pointed at a product with nothing promoted is
 * pointed at an endpoint that cannot answer.
 */

/* ----------------------------------------------------------------- clients -- */

/**
 * Where each client keeps its MCP registry.
 *
 * These paths are properties of the *client*, not of this deployment, so they
 * are not fetched — there is no endpoint that could know them, and inventing a
 * backend field for a constant that changes when Cursor ships a release would
 * put the wrong system in charge of the answer. The step that consumes this is
 * the one people got wrong most often: they copied a correct config into a file
 * their client never reads, then reported the server as broken.
 */
const CLIENTS = [
  {
    id: 'cursor',
    label: 'Cursor',
    path: '~/.cursor/mcp.json',
    note: 'Per-project instead: .cursor/mcp.json at the repository root.',
  },
  {
    id: 'claude',
    label: 'Claude Desktop',
    path: '~/Library/Application Support/Claude/claude_desktop_config.json',
    note: 'On Windows: %APPDATA%\\Claude\\claude_desktop_config.json',
  },
  {
    id: 'generic',
    label: 'Generic MCP',
    path: './.mcp.json',
    note: 'Any client speaking MCP over streamable HTTP reads the same block.',
  },
] as const

type ClientId = (typeof CLIENTS)[number]['id']

/* ------------------------------------------------------------------- tools -- */

/**
 * A one-line gloss per tool, keyed by the name the API returns.
 *
 * The names themselves are never written here — they come from
 * `GET /catalogue/mcp` (`surfaces[].tools`), because a hardcoded tool list is a
 * list that lies the first time the gateway gains or loses a tool. What the
 * catalogue endpoint does *not* return is a per-tool description: the full,
 * model-facing descriptions live on the MCP manifest, which is fetched by the
 * consuming agent with its own token and is not reachable from this screen.
 * Rather than show bare identifiers, each known name gets one human line saying
 * what it answers; an unknown name falls through to the honest fallback below
 * instead of being described by guesswork.
 */
const TOOL_GLOSS: Record<string, string> = {
  ask: 'Answers a plain-language question, with citations and a ledger id.',
  index: 'Lists what the product contains, before you spend a query on it.',
  search: 'Finds the concepts matching a phrase.',
  get_concept: 'Returns one concept: its approved definition and where it came from.',
  traverse: 'Walks the graph from a concept to what it touches.',
  query_data: 'Runs a governed query against the data behind a concept.',
}

const TOOL_FALLBACK = 'Described in full by the server manifest your client reads on connect.'

/* -------------------------------------------------------------------- page -- */

/**
 * MCP has TWO directions, and this page shows both — separately.
 *
 * `Exposed` lists the endpoints Helix serves: one per context product, with the
 * grants behind each. `Consumed` lists external MCP servers this organisation
 * has registered and approved for use, read from the shared catalogue in the
 * platform mcp-service — the same shelf Agent Fabric writes.
 *
 * They were one page name covering one direction, which is how a steward comes
 * to read a context product as an external dependency. Tabs, not a merged list:
 * a row that could be either is a row nobody can act on.
 */
type McpTab = 'exposed' | 'consumed'

export function McpServers() {
  const { data, error, loading } = useApi<any>(() => api.catalogueMcp(), [])
  const [tab, setTab] = useState<McpTab>('exposed')
  const consumed = useApi<any>(() => api.consumedMcpServers(), [])

  const [productId, setProductId] = useState('')
  const [client, setClient] = useState<ClientId>('cursor')
  // Tracked separately from `client` because the segmented control has a default:
  // "Cursor is selected" and "the reader has decided which client they use" are
  // different facts, and only the second one advances the stepper.
  const [clientChosen, setClientChosen] = useState(false)
  const [copied, setCopied] = useState(false)

  const wizardRef = useRef<HTMLDivElement>(null)

  const servers: any[] = data?.servers ?? []
  const live = servers.filter((s) => s.live)
  const reachable = servers.filter((s) => s.grants > 0)
  const agentGrants = servers.reduce((n, s) => n + (s.agent_grants ?? 0), 0)

  const selected = useMemo(
    () => servers.find((s) => s.product_id === productId) ?? null,
    [servers, productId],
  )

  // Only fetched once a product is chosen — the endpoint is per-product, and
  // firing it with an empty id would trade a 404 in the console for nothing.
  const config = useApi<any>(() => api.mcpClientConfig(productId), [productId], {
    enabled: Boolean(productId),
  })

  const block = config.data ? JSON.stringify(config.data.config, null, 2) : ''

  // The stepper reflects what has actually happened, not a counter a Next button
  // increments: a wizard that claims progress the reader never made is how a
  // guided flow stops being trusted.
  const done = [Boolean(productId), Boolean(productId) && copied, clientChosen]
  const current = done.findIndex((d) => !d)
  const step = current === -1 ? 3 : current

  const activeClient = CLIENTS.find((c) => c.id === client)!

  // Surfaces are declared per server, so an agent is only promised the tools the
  // product it is pointed at actually exposes.
  const surfaces: any[] = (data?.surfaces ?? []).filter((s: any) =>
    selected ? (selected.surfaces ?? []).includes(s.id) : true,
  )

  const choose = (id: string) => {
    setProductId(id)
    setCopied(false)
    wizardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <div className="space-y-5 animate-fade-up">
      <PageHero
        eyebrow="Catalogue"
        title="MCP servers"
        sub="Manage the endpoints and tools available to agents."
        motif="grid"
      />

      <div className="flex gap-1 border-b border-ink-900/[0.08]">
        {([
          ['exposed', 'Exposed by Helix', servers.length],
          ['consumed', 'Consumed from others', (consumed.data?.servers ?? []).length],
        ] as const).map(([id, label, count]) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={cx(
              'relative px-4 py-2.5 text-[13px] font-medium transition',
              tab === id
                ? 'text-ink-900 after:absolute after:inset-x-0 after:-bottom-px after:h-0.5 after:bg-brand-600'
                : 'text-ink-500 hover:text-ink-800',
            )}
          >
            {label}
            <span className="ml-2 text-[11px] text-ink-400">{count}</span>
          </button>
        ))}
      </div>

      {tab === 'consumed' && (
        <ConsumedServers state={consumed} />
      )}

      {tab === 'exposed' && loading && <Loading rows={4} />}
      {tab === 'exposed' && error && <ErrorNote error={error} />}

      {tab === 'exposed' && data && (
        <>
          <MetricStrip>
            <StatTile
              icon={<Plug size={18} />}
              label="Endpoints"
              value={servers.length}
              caption="One per context product"
            />
            <StatTile
              icon={<Radio size={18} />}
              label="Serving now"
              value={live.length}
              tone={live.length ? 'ok' : 'muted'}
              caption={`${servers.length - live.length} with nothing promoted`}
            />
            <StatTile
              icon={<ShieldCheck size={18} />}
              label="Reachable"
              value={reachable.length}
              tone={reachable.length === servers.length ? 'ok' : 'warn'}
              caption="The rest refuse every caller"
            />
            <StatTile
              icon={<Wrench size={18} />}
              label="Agent grants"
              value={agentGrants}
              tone="muted"
              caption="Held by agents, not people"
            />
          </MetricStrip>

          <div ref={wizardRef}>
            <Panel
              title="Connect an external client"
              icon={<Terminal size={15} />}
              sub="Cursor, Claude Code, LangGraph — anything that reads a config file. Four steps, in the order you do them."
              bodyClass="p-5 space-y-4"
            >
              {/* WHO THIS IS FOR, AND WHO IT IS NOT FOR.
                *
                * There are three ways to reach a Context Product over MCP and
                * this page showed one of them with no indication that the other
                * two exist. A reader whose target was Agent Fabric worked
                * through a copy-and-paste wizard for a client that never needed
                * one, and reasonably concluded the flow made no sense.
                *
                * The wizard is for clients this platform cannot register INTO.
                * Agent Fabric is inside the platform, so it registers directly
                * and skips the config file entirely. */}
              <div className="rounded-lg border border-brand-500/25 bg-brand-500/[0.05] px-4 py-3">
                <p className="text-[12.5px] font-semibold text-ink-900">
                  Building in Agent Fabric? You do not need this.
                </p>
                <p className="mt-1 text-[11.5px] leading-relaxed text-ink-600">
                  It registers a Context Product directly. Create a consumer under{' '}
                  <Link to="../consumers" className="text-brand-600 underline-offset-2 hover:underline">
                    Catalogue → Consumers
                  </Link>{' '}
                  for a client id and secret.
                </p>
                <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-600">
                  Below: clients that read a config file.
                </p>
              </div>

              <Stepper
                steps={['Choose product', 'Copy config', 'Paste into client', 'Verify tools']}
                current={step}
              />

              {/* 1 — choose ------------------------------------------------ */}
              <Step n={1} title="Choose the product to expose" done={done[0]} active={step === 0}>
                {servers.length === 0 ? (
                  <p className="text-[12.5px] text-ink-400">
                    No context products yet — build one in a lake and promote it.
                  </p>
                ) : (
                  <div className="flex flex-wrap items-center gap-3">
                    <div className="min-w-[280px] flex-1">
                      <Select
                        value={productId}
                        onChange={(e) => choose(e.target.value)}
                        aria-label="Context product to expose over MCP"
                        options={[
                          { value: '', label: 'Select a context product…' },
                          ...servers.map((s) => ({
                            value: s.product_id,
                            label: `${s.product} · ${s.lake}${s.live ? '' : ' — nothing promoted'}`,
                          })),
                        ]}
                      />
                    </div>
                    {selected && (
                      <div className="flex flex-wrap items-center gap-2">
                        <code className="font-mono text-[11.5px] text-ink-600">
                          {selected.endpoint}
                        </code>
                        {selected.live ? (
                          <Badge tone="ok">
                            <span className="live-dot !h-1.5 !w-1.5" /> serving{' '}
                            {selected.serving_version}
                          </Badge>
                        ) : (
                          <Badge
                            tone="warn"
                            title="The endpoint resolves, but nothing is promoted behind it — an agent pointed here cannot be answered."
                          >
                            nothing promoted
                          </Badge>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </Step>

              {/* 2 — copy -------------------------------------------------- */}
              <Step n={2} title="Copy the client configuration" done={done[1]} active={step === 1}>
                {!productId ? (
                  <Waiting line="Pick a product above and its block is generated here." />
                ) : (
                  <>
                    {config.loading && <Loading rows={2} className="!p-0" />}
                    {config.error && <ErrorNote error={config.error} />}
                    {config.data && (
                      <>
                        <div className="flex items-center justify-between gap-3">
                          <span className="font-mono text-[11px] text-ink-400">
                            {config.data.product?.key}
                          </span>
                          <button
                            className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                            onClick={() => {
                              void navigator.clipboard?.writeText(block)
                              setCopied(true)
                              setTimeout(() => setCopied(false), 1600)
                            }}
                          >
                            {copied ? <Check size={12} /> : <Copy size={12} />}
                            {copied ? 'Copied' : 'Copy'}
                          </button>
                        </div>
                        <pre className="mt-2 overflow-x-auto rounded-xl border border-ink-900/[0.07] bg-paper-50 p-3 font-mono text-[11px] leading-relaxed text-ink-700">
                          {block}
                        </pre>
                        <div className="mt-2 flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2">
                          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-warn" />
                          {/* The API's own warning, verbatim: this screen never
                              hands out a credential, and softening that line is
                              how a placeholder becomes a shared token. */}
                          <span className="text-[11.5px] leading-relaxed text-ink-700">
                            {config.data.warning}
                          </span>
                        </div>
                        <dl className="mt-2 flex flex-wrap items-baseline gap-x-2 text-[11.5px]">
                          {Object.entries(config.data.environment ?? {}).map(([k, v]) => (
                            <div key={k} className="flex min-w-0 items-baseline gap-2">
                              <dt className="font-mono text-ink-600">{k}</dt>
                              <dd className="truncate text-ink-400">{String(v)}</dd>
                            </div>
                          ))}
                        </dl>
                      </>
                    )}
                  </>
                )}
              </Step>

              {/* 3 — paste ------------------------------------------------- */}
              <Step n={3} title="Paste it into your client" done={done[2]} active={step === 2}>
                <Segmented<ClientId>
                  ariaLabel="MCP client"
                  size="sm"
                  value={client}
                  onChange={(v) => {
                    setClient(v)
                    setClientChosen(true)
                  }}
                  options={CLIENTS.map((c) => ({ value: c.id, label: c.label }))}
                />
                <div className="mt-2.5 rounded-xl border border-ink-900/[0.07] bg-paper-50 px-3.5 py-2.5">
                  <code className="block break-all font-mono text-[11.5px] text-ink-800">
                    {activeClient.path}
                  </code>
                  <p className="mt-1 text-[11.5px] text-ink-400">{activeClient.note}</p>
                </div>
              </Step>

              {/* 4 — verify ------------------------------------------------ */}
              <Step n={4} title="Verify what the agent can call" done={step === 3} active={step === 3}>
                {!selected ? (
                  <Waiting line="The tools a product exposes are listed here once you pick one." />
                ) : (
                  <>
                    {selected.grants === 0 && (
                      <div className="mb-2.5 flex items-start gap-2 rounded-lg border border-warn/30 bg-warn/[0.06] px-3 py-2">
                        <AlertTriangle size={13} className="mt-0.5 shrink-0 text-warn" />
                        <span className="text-[11.5px] leading-relaxed text-ink-700">
                          No grant reaches this endpoint — the tools list, then every call is refused.
                        </span>
                      </div>
                    )}
                    <div className="grid gap-3 lg:grid-cols-2">
                      {surfaces.map((s: any) => (
                        <div
                          key={s.id}
                          className="rounded-xl border border-ink-900/[0.07] bg-paper-50 p-3.5"
                        >
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[13px] font-semibold text-ink-900">{s.label}</span>
                            <Chip variant="brand" title={s.blurb}>
                              certifies {s.certifies}
                            </Chip>
                          </div>
                          <ul className="mt-2 space-y-1.5">
                            {(s.tools ?? []).map((t: string) => (
                              <li key={t} className="flex flex-wrap items-baseline gap-x-2">
                                <code className="rounded bg-ink-900/[0.04] px-1.5 py-0.5 font-mono text-[10.5px] text-ink-700">
                                  {t}
                                </code>
                                <span className="min-w-0 flex-1 text-[11.5px] leading-snug text-ink-500">
                                  {TOOL_GLOSS[t] ?? TOOL_FALLBACK}
                                </span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </div>
                    {(config.data?.next_steps ?? []).length > 0 && (
                      <ol className="mt-3 space-y-1 border-t border-ink-900/[0.06] pt-2.5">
                        {config.data.next_steps.map((n: string, i: number) => (
                          <li
                            key={i}
                            className="flex gap-2 text-[12px] leading-relaxed text-ink-600"
                          >
                            <span className="font-mono text-[11px] text-link">{i + 1}</span>
                            {n}
                          </li>
                        ))}
                      </ol>
                    )}
                  </>
                )}
              </Step>
            </Panel>
          </div>

          <div className="grid gap-5 lg:grid-cols-[1.6fr_1fr]">
            <Panel
              title="Endpoints"
              icon={<Radio size={15} />}
              sub="Derived from the product key, never stored."
              bodyClass="p-0"
            >
              {servers.length === 0 ? (
                <Empty
                  icon={<Plug size={19} />}
                  title="No context products yet."
                  detail="An MCP endpoint exists for every product. Build one in a lake, promote it, and it becomes reachable here."
                />
              ) : (
                <>
                  <div className="hidden grid-cols-[1.4fr_1.5fr_0.9fr_auto] gap-3 border-b border-ink-900/[0.06] px-5 py-2.5 text-[10.5px] font-semibold uppercase tracking-wide text-ink-400 lg:grid">
                    <span>Product</span>
                    <span>Endpoint</span>
                    <span>Grants</span>
                    <span className="text-right">Status</span>
                  </div>
                  <ul className="stagger divide-y divide-ink-900/[0.05]">
                    {servers.map((s) => (
                      <li
                        key={s.product_id}
                        className={cx(
                          'grid gap-x-3 gap-y-1.5 px-5 py-3.5 transition-colors hover:bg-paper lg:grid-cols-[1.4fr_1.5fr_0.9fr_auto] lg:items-center',
                          s.product_id === productId && 'bg-brand-50/60',
                        )}
                      >
                        <div className="flex min-w-0 items-center gap-2">
                          <Link
                            to={`/products/${s.product_id}`}
                            className="truncate text-[13.5px] font-semibold text-ink-900 transition-colors hover:text-link"
                          >
                            {s.product}
                          </Link>
                          <Chip variant="light">{s.lake}</Chip>
                        </div>

                        <code className="truncate font-mono text-[11.5px] text-ink-600">
                          {s.endpoint}
                        </code>

                        <span
                          className={cx('text-[11.5px]', s.grants === 0 ? 'text-warn' : 'text-ink-500')}
                          title={
                            s.grants === 0
                              ? 'No grant reaches this endpoint. It will refuse every caller — which otherwise surfaces only as a 403 in somebody else’s agent logs.'
                              : undefined
                          }
                        >
                          {s.grants === 0 ? (
                            <span className="inline-flex items-center gap-1">
                              <AlertTriangle size={11} /> none
                            </span>
                          ) : (
                            `${s.grants}${s.agent_grants ? ` · ${s.agent_grants} agent` : ''}`
                          )}
                        </span>

                        <div className="flex items-center justify-end gap-2">
                          <span className="inline-flex items-center gap-1.5 text-[11.5px] text-ink-500">
                            <span
                              className="h-1.5 w-1.5 rounded-full"
                              style={{ background: s.live ? '#1F7A6C' : '#969ca5' }}
                            />
                            {s.live ? `v${s.serving_version}` : 'not promoted'}
                          </span>
                          <button
                            className="btn btn-light !px-2.5 !py-1 !text-[11.5px]"
                            onClick={() => choose(s.product_id)}
                          >
                            {s.product_id === productId ? 'Selected' : 'Connect'}
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                  <div className="flex items-center justify-between border-t border-ink-900/[0.06] px-5 py-2.5 text-[11.5px] text-ink-400">
                    <span>1–{servers.length} of {servers.length}</span>
                    <span>{live.length} serving</span>
                  </div>
                </>
              )}
            </Panel>

            <Panel title="Authentication" icon={<KeyRound size={15} />}>
              {/* The auth note is a tooltip, not a paragraph: it explains why the
                  org claim in the token is a hint rather than the proof, which
                  matters to exactly the reader who hovers a token shape. */}
              <dl className="space-y-2.5 text-[12.5px]" title={data.auth?.note}>
                <div className="flex justify-between gap-3">
                  <dt className="text-ink-500">Method</dt>
                  <dd className="font-mono text-ink-800">{data.auth?.method}</dd>
                </div>
                <div className="flex justify-between gap-3">
                  <dt className="text-ink-500">Token shape</dt>
                  <dd className="font-mono text-[11px] text-ink-800">{data.auth?.token_shape}</dd>
                </div>
                <div className="flex flex-wrap justify-between gap-x-3 gap-y-1">
                  <dt className="text-ink-500">Transports</dt>
                  <dd className="font-mono text-[11px] text-ink-800">
                    {(data.transports ?? []).join(' · ')}
                  </dd>
                </div>
              </dl>
            </Panel>
          </div>

          <FooterBanner
            icon={<ShieldCheck size={18} />}
            title="MCP is a protocol, not a second security model."
            detail="Same grant, same masking, same ledger entry as every other consumption path."
            // Sharing moved to the product's own row on Operations, which is
            // also where a Helix product becomes an MCP server for somebody
            // else. This banner is about that equivalence, so it points at the
            // place the credential is actually made.
            action={
              <Link
                to="/operations"
                className="btn btn-light !border-[#D04A02]/40 !px-4 !py-2 !text-[12.5px] !text-link"
              >
                Share a product over MCP
              </Link>
            }
          />
        </>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ pieces -- */

/**
 * One numbered row of the workflow.
 *
 * Every step stays on screen whatever the current one is — collapsing the future
 * steps would hide the fact that the last of them is a *verification*, and the
 * whole argument of this page is that connecting an agent ends with checking
 * what it can call rather than with a config file that parsed.
 */
function Step({
  n,
  title,
  done,
  active,
  children,
}: {
  n: number
  title: string
  done: boolean
  active: boolean
  children: ReactNode
}) {
  return (
    <section
      className={cx(
        'rounded-2xl border p-4 transition-colors',
        active ? 'border-[#D04A02]/30 bg-brand-50/40' : 'border-ink-900/[0.07] bg-paper',
      )}
    >
      <header className="flex items-center gap-2.5">
        <span
          className={cx(
            'grid h-[22px] w-[22px] shrink-0 place-items-center rounded-full text-[11px] font-semibold',
            done ? 'bg-ok/15 text-ok' : active ? 'bg-[#D04A02] text-white' : 'bg-ink-900/[0.05] text-ink-400',
          )}
        >
          {done ? <Check size={12} /> : n}
        </span>
        <h4 className="text-[13.5px] font-semibold text-ink-900">{title}</h4>
      </header>
      <div className="mt-3">{children}</div>
    </section>
  )
}

/** The placeholder a step shows before its input exists. One line, never a nag. */
function Waiting({ line }: { line: string }) {
  return <p className="text-[12px] text-ink-400">{line}</p>
}


/**
 * External MCP servers this organisation consumes.
 *
 * Read from the shared catalogue in the platform mcp-service, scoped to this
 * product — a server registered for Agent Fabric alone does not appear here.
 * Helix does not open MCP connections itself; that service owns the transports,
 * the session pool and the credentials.
 */
function ConsumedServers({ state }: { state: ReturnType<typeof useApi<any>> }) {
  const { data, loading, reload } = state
  const rows: any[] = data?.servers ?? []
  const [adding, setAdding] = useState(false)

  if (loading) return <Loading rows={3} />

  // The catalogue service being down is NOT an error state for this page. The
  // servers stay registered and the rest of the Catalogue still renders; saying
  // so beats a red box that implies configuration was lost.
  if (data && data.available === false) {
    return (
      <Panel title="The MCP catalogue is not reachable" tone="warn">
        <p className="text-[12.5px] leading-relaxed text-ink-600">{data.note}</p>
      </Panel>
    )
  }

  if (adding) {
    return <RegisterServer onDone={() => { setAdding(false); reload() }} onCancel={() => setAdding(false)} />
  }

  if (rows.length === 0) {
    return (
      <Empty
        icon={<Plug size={19} />}
        title="No external MCP server is registered for this product."
        action={
          <button className="btn btn-brand" onClick={() => setAdding(true)}>
            <Plus size={14} /> Register a server
          </button>
        }
      />
    )
  }

  return (
    <>
    <div className="flex justify-end">
      <button className="btn btn-brand" onClick={() => setAdding(true)}>
        <Plus size={14} /> Register a server
      </button>
    </div>
    <ul className="mt-3 divide-y divide-ink-900/[0.05] rounded-xl border border-ink-900/[0.08]">
      {rows.map((s) => (
        <li key={s.id} className="px-5 py-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13.5px] font-semibold text-ink-900">{s.name}</span>
            {s.transport && <Chip>{s.transport}</Chip>}
            {s.is_active === false && <Badge tone="warn">disabled</Badge>}
            {s.approval_status && s.approval_status !== 'approved' && (
              <Badge tone="warn">{s.approval_status}</Badge>
            )}
            {(s.products ?? []).length > 1 && (
              <Chip title="Registered once, used by both sub-products.">shared</Chip>
            )}
          </div>
          {s.description && (
            <p className="mt-1 text-[12px] leading-relaxed text-ink-600">{s.description}</p>
          )}
          {s.url && (
            <div className="mt-1 font-mono text-[10.5px] text-ink-400">{s.url}</div>
          )}
        </li>
      ))}
    </ul>
    </>
  )
}


/**
 * Register an external MCP server, from Helix.
 *
 * The row is written by the platform mcp-service — the same shelf Agent Fabric
 * writes — so this form asks for what that service needs and nothing else.
 *
 * **Transport is asked, not inferred.** `streamable_http` is what MCP
 * standardised on in 2025 and what current servers speak; `sse` is the older
 * two-endpoint form. They are not interchangeable and cannot be told apart from
 * the URL, so guessing produces a handshake that half-works and no way to tell
 * whose fault it is.
 */
function RegisterServer({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [transport, setTransport] = useState<'streamable_http' | 'sse'>('streamable_http')
  const [description, setDescription] = useState('')
  const [alsoAf, setAlsoAf] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<any>(null)

  async function submit() {
    setBusy(true)
    setError(null)
    try {
      await api.registerConsumedMcpServer({
        server_name: name,
        url,
        transport,
        description: description || undefined,
        also_agentfabric: alsoAf,
      })
      onDone()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="Register an MCP server">
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Sanctions lookup" className="field-input mt-1.5 w-full text-[13px]" />
        </label>
        <label className="block">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">Transport</span>
          <select value={transport} onChange={(e) => setTransport(e.target.value as any)}
            className="field-input mt-1.5 w-full text-[13px]">
            <option value="streamable_http">HTTP (Streamable) — current standard</option>
            <option value="sse">SSE — legacy two-endpoint transport</option>
          </select>
        </label>
        <label className="block sm:col-span-2">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">Endpoint URL</span>
          <input value={url} onChange={(e) => setUrl(e.target.value)}
            placeholder="https://…/mcp" className="field-input mt-1.5 w-full font-mono text-[12.5px]" />
        </label>
        <label className="block sm:col-span-2">
          <span className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-500">Description</span>
          <input value={description} onChange={(e) => setDescription(e.target.value)}
            placeholder="What it is for" className="field-input mt-1.5 w-full text-[13px]" />
        </label>
      </div>

      <label className="mt-4 flex items-start gap-2 text-[12.5px]">
        <input type="checkbox" checked={alsoAf} onChange={(e) => setAlsoAf(e.target.checked)}
          className="mt-0.5 h-4 w-4" />
        <span>
          Also offer to Agent Fabric
          <span className="mt-0.5 block text-[11px] leading-snug text-ink-400">
            Reachability is not shared between the two networks.
          </span>
        </span>
      </label>

      {error && <div className="mt-3"><ErrorNote error={error} /></div>}

      <div className="mt-4 flex gap-2">
        <button className="btn btn-brand" disabled={busy || !name.trim() || !url.trim()} onClick={submit}>
          {busy ? 'Registering…' : 'Register'}
        </button>
        <button className="btn" onClick={onCancel} disabled={busy}>Cancel</button>
      </div>
    </Panel>
  )
}
