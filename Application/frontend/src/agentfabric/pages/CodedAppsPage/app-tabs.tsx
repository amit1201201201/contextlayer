import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  apiError,
  type CodedEnv,
  type CodedSpan,
  useAddCodedAccess,
  useDeleteCodedSecret,
  useGetCodedAccess,
  useGetCodedAudit,
  useGetCodedEnvironment,
  useGetCodedLogs,
  useGetCodedSecrets,
  useGetCodedTrace,
  useGetCodedTraces,
  useGetCodedUsage,
  useRemoveCodedAccess,
  useSetCodedSecret,
} from "@/controllers/API/queries/coded-apps";
import useAlertStore from "@/stores/alertStore";
import { useCanDeploy } from "./index";

const SECRET_NAME = /^[a-z0-9][a-z0-9-]{0,62}$/;

export function LogsTab({ appId, env }: { appId: string; env: CodedEnv }) {
  const environment = useGetCodedEnvironment(appId, env);
  const services = environment.data?.services ?? [];
  const [service, setService] = useState("");
  const [follow, setFollow] = useState(true);
  const [hideProbes, setHideProbes] = useState(true);
  const logs = useGetCodedLogs(
    appId,
    env,
    service || services[0]?.name || "",
    follow,
  );
  const bottom = useRef<HTMLDivElement>(null);
  const lines = (logs.data?.lines ?? []).filter(
    (l) => !hideProbes || !/"GET \/(health|healthz)? HTTP/.test(l),
  );

  useEffect(() => {
    if (follow) bottom.current?.scrollIntoView({ block: "end" });
  }, [lines.length, follow]);

  if (environment.isLoading)
    return <div className="text-muted-foreground">Loading…</div>;
  if (!services.length)
    return (
      <div className="text-muted-foreground">
        Nothing is deployed to {env.toUpperCase()} yet.
      </div>
    );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <select
          className="rounded-md border bg-background px-3 py-1.5 text-sm"
          value={service || services[0].name}
          onChange={(e) => setService(e.target.value)}
          data-testid="coded-log-service"
        >
          {services.map((s) => (
            <option key={s.name} value={s.name}>
              {s.name}
            </option>
          ))}
        </select>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={follow}
            onChange={(e) => setFollow(e.target.checked)}
          />{" "}
          Follow
        </label>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={hideProbes}
            onChange={(e) => setHideProbes(e.target.checked)}
          />{" "}
          Hide health checks
        </label>
        {logs.data && (
          <Badge variant={logs.data.source === "live" ? "emerald" : "gray"}>
            {logs.data.source === "live"
              ? "live"
              : "stored (a few minutes behind)"}
          </Badge>
        )}
      </div>
      {logs.data?.note && (
        <p className="text-xs text-muted-foreground">{logs.data.note}</p>
      )}
      {logs.error && (
        <p className="text-sm text-destructive">{apiError(logs.error)}</p>
      )}
      <div className="h-[60vh] overflow-auto rounded-md bg-black p-3 font-mono text-xs text-green-200">
        {lines.length === 0 && !logs.isLoading && (
          <div className="text-muted-foreground">No log lines.</div>
        )}
        {lines.map((l, i) => (
          <div key={i} className="whitespace-pre-wrap">
            {l}
          </div>
        ))}
        <div ref={bottom} />
      </div>
    </div>
  );
}

function SecretsCard({ appId, env }: { appId: string; env: CodedEnv }) {
  const canDeploy = useCanDeploy();
  const { setErrorData, setSuccessData } = useAlertStore();
  const secrets = useGetCodedSecrets(appId, env);
  const setSecret = useSetCodedSecret(appId, env);
  const remove = useDeleteCodedSecret(appId, env);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const fail = (title: string) => (e: unknown) =>
    setErrorData({ title, list: [apiError(e)] });

  const save = () =>
    setSecret.mutate(
      { name, value },
      {
        onSuccess: (r) => {
          setOpen(false);
          setName("");
          setValue("");
          setSuccessData({ title: `Secret ${name} saved. ${r.note}` });
        },
        onError: fail("Could not save the secret"),
      },
    );

  return (
    <div className="rounded-lg border bg-card p-4">
      <div className="mb-2 flex items-center justify-between">
        <div>
          <h3 className="text-sm font-semibold">
            Secrets ({env.toUpperCase()})
          </h3>
          <p className="text-xs text-muted-foreground">
            Stored in Key Vault; only this app's {env.toUpperCase()} identity
            can read them. Values are never shown. Use them in helix.yaml as{" "}
            <code>
              "${"{"}secret:name{"}"}"
            </code>
            .
          </p>
        </div>
        {canDeploy && (
          <Button size="sm" onClick={() => setOpen(true)}>
            Set secret
          </Button>
        )}
      </div>
      <Table>
        <TableBody>
          {secrets.data?.length === 0 && (
            <TableRow>
              <TableCell className="text-muted-foreground">
                No secrets in {env.toUpperCase()}.
              </TableCell>
            </TableRow>
          )}
          {secrets.data?.map((s) => (
            <TableRow key={s.name}>
              <TableCell className="font-mono text-sm">{s.name}</TableCell>
              <TableCell className="text-xs text-muted-foreground">
                updated {s.updated_at.slice(0, 19).replace("T", " ")}
              </TableCell>
              <TableCell className="text-right">
                {canDeploy && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      remove.mutate(s.name, {
                        onError: fail("Could not delete"),
                      })
                    }
                  >
                    Delete
                  </Button>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Set a secret for {env.toUpperCase()}</DialogTitle>
            <DialogDescription>
              Setting an existing name replaces its value. Redeploy to use a new
              secret.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-4 py-2">
            <div className="grid gap-2">
              <Label htmlFor="secret-name">Name</Label>
              <Input
                id="secret-name"
                value={name}
                onChange={(e) => setName(e.target.value.toLowerCase())}
                placeholder="openai-api-key"
                autoFocus
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="secret-value">Value</Label>
              <Input
                id="secret-value"
                type="password"
                autoComplete="off"
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button
              onClick={save}
              disabled={!SECRET_NAME.test(name) || !value}
              loading={setSecret.isPending}
            >
              Save
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function AccessCard({ appId, env }: { appId: string; env: CodedEnv }) {
  const canDeploy = useCanDeploy();
  const { setErrorData, setSuccessData } = useAlertStore();
  const access = useGetCodedAccess(appId, env);
  const add = useAddCodedAccess(appId, env);
  const remove = useRemoveCodedAccess(appId, env);
  const [email, setEmail] = useState("");
  const fail = (title: string) => (e: unknown) =>
    setErrorData({ title, list: [apiError(e)] });

  return (
    <div className="rounded-lg border bg-card p-4">
      <h3 className="text-sm font-semibold">
        Who can sign in ({env.toUpperCase()})
      </h3>
      <p className="mb-2 text-xs text-muted-foreground">
        Only people on this list can open the app. Nobody gets in until
        listed.
      </p>
      {canDeploy && (
        <div className="mb-3 flex gap-2">
          <Input
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="name@company.com"
            className="max-w-sm"
          />
          <Button
            size="sm"
            disabled={!email.includes("@")}
            loading={add.isPending}
            onClick={() =>
              add.mutate(email.trim(), {
                onSuccess: (r) => {
                  setEmail("");
                  setSuccessData({ title: `Added (${r.status})` });
                },
                onError: fail("Could not add"),
              })
            }
          >
            Add
          </Button>
        </div>
      )}
      <Table>
        <TableBody>
          {access.data?.length === 0 && (
            <TableRow>
              <TableCell className="text-muted-foreground">
                Nobody yet, so sign-in refuses everyone.
              </TableCell>
            </TableRow>
          )}
          {access.data?.map((a) => (
            <TableRow key={a.email}>
              <TableCell>{a.email}</TableCell>
              <TableCell className="text-right">
                {canDeploy && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      remove.mutate(a.email, {
                        onError: fail("Could not remove"),
                      })
                    }
                  >
                    Remove
                  </Button>
                )}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export function SettingsTab({ appId, env }: { appId: string; env: CodedEnv }) {
  const environment = useGetCodedEnvironment(appId, env);
  const services = environment.data?.services ?? [];

  return (
    <div className="space-y-6">
      <div className="rounded-lg border bg-card p-4">
        <h3 className="text-sm font-semibold">
          Services in {env.toUpperCase()}
        </h3>
        <p className="mb-3 text-xs text-muted-foreground">
          Read-only: these come from the live version's helix.yaml. Change them
          in code and deploy, so the repo stays the single source of truth.
        </p>
        {!services.length && (
          <p className="text-sm text-muted-foreground">
            Nothing is deployed to {env.toUpperCase()} yet.
          </p>
        )}
        <div className="grid gap-4 lg:grid-cols-2">
          {services.map((s) => (
            <div key={s.name} className="rounded-md border p-3">
              <div className="mb-2 font-medium">{s.name}</div>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
                <dt className="text-muted-foreground">Route</dt>
                <dd>{s.route ?? "private (no route)"}</dd>
                <dt className="text-muted-foreground">Port</dt>
                <dd>{s.port ?? "default"}</dd>
                <dt className="text-muted-foreground">Size</dt>
                <dd>{s.size}</dd>
                <dt className="text-muted-foreground">Replicas</dt>
                <dd>
                  {s.min_replicas}-{s.max_replicas}, scale on {s.scale_on}
                </dd>
                {s.public_paths.length > 0 && (
                  <>
                    <dt className="text-muted-foreground">No sign-in</dt>
                    <dd>{s.public_paths.join(", ")}</dd>
                  </>
                )}
              </dl>
              {s.env.length > 0 && (
                <Table className="mt-2">
                  <TableHeader>
                    <TableRow>
                      <TableHead>Variable</TableHead>
                      <TableHead>Value</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {s.env.map((v) => (
                      <TableRow key={v.name}>
                        <TableCell className="font-mono text-xs">
                          {v.name}
                        </TableCell>
                        <TableCell className="text-xs">
                          {v.secret ? (
                            <Badge variant="secondary">
                              secret: {v.secret}
                            </Badge>
                          ) : (
                            v.value
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </div>
          ))}
        </div>
      </div>
      <SecretsCard appId={appId} env={env} />
      <AccessCard appId={appId} env={env} />
    </div>
  );
}

const ACTIONS: Record<string, string> = {
  created: "Created",
  moved: "Moved",
  uploaded: "Uploaded",
  deploy_started: "Deploy started",
  deployed: "Deployed",
  deploy_failed: "Deploy failed",
  rollback: "Rolled back",
  stopped: "Stopped",
  started: "Started",
  promotion_requested: "PROD requested",
  promotion_direct: "PROD released by an admin",
  promotion_approved: "PROD approved",
  promotion_rejected: "PROD rejected",
  secret_set: "Secret set",
  secret_deleted: "Secret deleted",
  access_added: "Access added",
  access_removed: "Access removed",
  dev_expired: "Dev expired",
  key_issued: "Key issued",
  deleted: "Deleted",
};

/** The app's audit trail: who did what, where and when (plan 4.2). */
export function ActivityTab({ appId }: { appId: string }) {
  const audit = useGetCodedAudit(appId);
  return (
    <div className="rounded-lg border bg-card" data-testid="coded-activity">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>When</TableHead>
            <TableHead>What</TableHead>
            <TableHead>Env</TableHead>
            <TableHead>Version</TableHead>
            <TableHead>Who</TableHead>
            <TableHead>Detail</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {audit.data?.length === 0 && (
            <TableRow>
              <TableCell colSpan={6} className="text-muted-foreground">
                Nothing recorded yet.
              </TableCell>
            </TableRow>
          )}
          {audit.data?.map((a, i) => (
            <TableRow key={`${a.at}-${i}`}>
              <TableCell className="whitespace-nowrap text-muted-foreground">
                {a.at.slice(0, 19).replace("T", " ")}
              </TableCell>
              <TableCell>
                <Badge
                  variant={
                    a.action.endsWith("failed") || a.action === "deleted"
                      ? "destructive"
                      : a.action === "deployed" ||
                          a.action === "promotion_approved"
                        ? "emerald"
                        : "secondary"
                  }
                >
                  {ACTIONS[a.action] ?? a.action}
                </Badge>
              </TableCell>
              <TableCell>{a.environment?.toUpperCase() ?? ""}</TableCell>
              <TableCell>{a.version ? `v${a.version}` : ""}</TableCell>
              <TableCell>{a.by ?? ""}</TableCell>
              <TableCell
                className="max-w-md truncate text-xs text-muted-foreground"
                title={a.message ?? ""}
              >
                {a.message}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

const KIND_COLOUR: Record<
  string,
  "emerald" | "secondary" | "gray" | "destructive"
> = {
  agent: "emerald",
  llm: "secondary",
  guardrail: "gray",
};

/** A trace as a tree: each span under its parent, in time order (plan 5.2). */
function SpanTree({ appId, traceId }: { appId: string; traceId: string }) {
  const spans = useGetCodedTrace(appId, traceId);
  const [open, setOpen] = useState<string | null>(null);
  if (!spans.data) return <div className="p-3 text-sm">Loading…</div>;
  const children = new Map<string | null, CodedSpan[]>();
  const ids = new Set(spans.data.map((s) => s.span_id));
  for (const s of spans.data) {
    const parent = s.parent_id && ids.has(s.parent_id) ? s.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), s]);
  }
  const rows: { span: CodedSpan; depth: number }[] = [];
  const walk = (parent: string | null, depth: number) => {
    for (const s of children.get(parent) ?? []) {
      rows.push({ span: s, depth });
      walk(s.span_id, depth + 1);
    }
  };
  walk(null, 0);
  return (
    <div className="space-y-1 p-3" data-testid="span-tree">
      {rows.map(({ span, depth }) => (
        <div key={span.span_id} style={{ marginLeft: depth * 20 }}>
          <button
            type="button"
            onClick={() => setOpen(open === span.span_id ? null : span.span_id)}
            className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-muted"
          >
            <Badge
              variant={
                span.status === "error"
                  ? "destructive"
                  : (KIND_COLOUR[span.kind] ?? "gray")
              }
            >
              {span.kind}
            </Badge>
            <span className="font-medium">{span.name}</span>
            <span className="text-xs text-muted-foreground">
              {span.duration_ms} ms
              {span.prompt_tokens != null &&
                ` · ${span.prompt_tokens} + ${span.completion_tokens ?? 0} tokens`}
            </span>
          </button>
          {open === span.span_id && (
            <div className="ml-2 grid gap-2 border-l pl-3 text-xs md:grid-cols-2">
              {[
                ["Input", span.input],
                ["Output", span.output],
              ].map(([label, value]) => (
                <div key={label}>
                  <div className="font-semibold">{label}</div>
                  <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">
                    {value ?? "—"}
                  </pre>
                </div>
              ))}
              {span.model && <div>Model: {span.model}</div>}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

/** The app's traces, reported by `agenthelix.trace` (plan 5.2). */
export function TracesTab({ appId }: { appId: string }) {
  const traces = useGetCodedTraces(appId);
  const [openTrace, setOpenTrace] = useState<string | null>(null);
  return (
    <div className="rounded-lg border bg-card" data-testid="coded-traces">
      {traces.data?.length === 0 && (
        <p className="p-4 text-sm text-muted-foreground">
          No traces yet. Wrap your agent's steps in{" "}
          <code>agenthelix.trace.span(...)</code>; calls made with{" "}
          <code>agenthelix.llm</code>, <code>embeddings</code> and{" "}
          <code>guardrails</code> appear inside them on their own.
        </p>
      )}
      {(traces.data ?? []).map((t) => (
        <div key={t.trace_id} className="border-b last:border-0">
          <button
            type="button"
            data-testid={`trace-${t.name}`}
            onClick={() =>
              setOpenTrace(openTrace === t.trace_id ? null : t.trace_id)
            }
            className="flex w-full items-center gap-4 px-4 py-2 text-left text-sm hover:bg-muted"
          >
            <span className="w-40 text-muted-foreground">
              {t.started_at.slice(0, 19).replace("T", " ")}
            </span>
            <span className="flex-1 font-medium">{t.name}</span>
            <span className="w-16 text-xs uppercase">{t.environment}</span>
            <span className="w-20 text-xs">{t.duration_ms ?? "?"} ms</span>
            <span className="w-20 text-xs">{t.spans} spans</span>
            <span className="w-24 text-xs">{t.tokens} tokens</span>
            {t.errors > 0 && (
              <span className="text-xs text-destructive">
                {t.errors} failed step{t.errors > 1 ? "s" : ""}
              </span>
            )}
            <Badge variant={t.status === "error" ? "destructive" : "emerald"}>
              {t.status}
            </Badge>
          </button>
          {openTrace === t.trace_id && (
            <SpanTree appId={appId} traceId={t.trace_id} />
          )}
        </div>
      ))}
    </div>
  );
}

const money = (v: number | null) =>
  v === null
    ? "not priced"
    : `$${v < 0.01 && v > 0 ? v.toFixed(4) : v.toFixed(2)}`;

/** Tokens, cost and guardrail checks for this app (plan 5.4), from the LLM gateway's records. */
export function UsageTab({ appId }: { appId: string }) {
  const [days, setDays] = useState(30);
  const usage = useGetCodedUsage(appId, days);
  if (!usage.data)
    return <div className="text-sm text-muted-foreground">Loading…</div>;
  const { totals, models, daily } = usage.data;
  const peak = Math.max(1, ...daily.map((d) => d.tokens));
  const cards: [string, string, string][] = [
    [
      "Model calls",
      `${totals.calls}`,
      totals.errors ? `${totals.errors} failed` : "all succeeded",
    ],
    [
      "Tokens",
      (totals.prompt_tokens + totals.completion_tokens).toLocaleString(),
      `${totals.prompt_tokens.toLocaleString()} in · ${totals.completion_tokens.toLocaleString()} out`,
    ],
    [
      "Cost",
      money(totals.cost_usd),
      totals.unpriced_calls
        ? `${totals.unpriced_calls} calls without a price (set prices for the models)`
        : "all calls priced",
    ],
    [
      "Guardrail checks",
      `${totals.guardrail_checks}`,
      `${totals.guardrail_blocked} blocked`,
    ],
  ];
  return (
    <div className="space-y-6" data-testid="coded-usage">
      <div className="flex items-center gap-2 text-sm">
        Last
        {[7, 30, 90].map((d) => (
          <Button
            key={d}
            size="sm"
            variant={days === d ? "default" : "outline"}
            onClick={() => setDays(d)}
          >
            {d} days
          </Button>
        ))}
      </div>
      <div className="grid gap-4 md:grid-cols-4">
        {cards.map(([label, value, note]) => (
          <div key={label} className="rounded-lg border bg-card p-4">
            <div className="text-xs uppercase text-muted-foreground">
              {label}
            </div>
            <div
              className="mt-1 text-2xl font-semibold"
              data-testid={`usage-${label}`}
            >
              {value}
            </div>
            <div className="text-xs text-muted-foreground">{note}</div>
          </div>
        ))}
      </div>
      {daily.length > 0 && (
        <div className="rounded-lg border bg-card p-4">
          <div className="mb-2 text-sm font-semibold">Tokens per day</div>
          <div className="flex h-32 items-end gap-1">
            {daily.map((d) => (
              <div
                key={d.day}
                title={`${d.day}: ${d.tokens} tokens, ${d.calls} calls`}
                className="max-w-10 flex-1 rounded-t bg-[var(--button-primary)]"
                style={{ height: `${Math.max(4, (d.tokens / peak) * 100)}%` }}
              />
            ))}
          </div>
        </div>
      )}
      <div className="rounded-lg border bg-card">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Model / guardrail</TableHead>
              <TableHead>Kind</TableHead>
              <TableHead>Calls</TableHead>
              <TableHead>Tokens in / out</TableHead>
              <TableHead>Cost</TableHead>
              <TableHead>Avg latency</TableHead>
              <TableHead>Failed / blocked</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {models.length === 0 && (
              <TableRow>
                <TableCell colSpan={7} className="text-muted-foreground">
                  No model calls in this period. Calls through{" "}
                  <code>OPENAI_BASE_URL</code> or <code>agenthelix.llm</code>{" "}
                  show here.
                </TableCell>
              </TableRow>
            )}
            {models.map((m) => (
              <TableRow
                key={`${m.kind}-${m.model}`}
                data-testid={`usage-row-${m.model}`}
              >
                <TableCell className="font-medium">{m.model}</TableCell>
                <TableCell>{m.kind}</TableCell>
                <TableCell>{m.calls}</TableCell>
                <TableCell>
                  {m.prompt_tokens.toLocaleString()} /{" "}
                  {m.completion_tokens.toLocaleString()}
                </TableCell>
                <TableCell>
                  {m.kind === "guardrail" ? "—" : money(m.cost_usd)}
                </TableCell>
                <TableCell>{m.avg_latency_ms ?? "—"} ms</TableCell>
                <TableCell>
                  {m.kind === "guardrail" ? m.blocked : m.errors}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  );
}
