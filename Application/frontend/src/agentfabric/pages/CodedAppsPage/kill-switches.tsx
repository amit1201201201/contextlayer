// Kill switches and daily quotas for coded apps. An admin over an app can suspend it (every platform call refused
// until resumed) and cap its gateway calls a day, overall and per binding. A super admin, or the admin of the
// department that owns a resource, can switch that resource off for every app in the organisation.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  type BoundResource,
  type CodedApp,
  apiError,
  setCodedAppSuspended,
  setCodedQuota,
  switchOffResource,
  switchOnResource,
  useGetBoundResources,
  useGetCodedQuota,
} from "@/controllers/API/queries/coded-apps";
import useAlertStore from "@/stores/alertStore";

const KIND: Record<string, string> = {
  mcp: "MCP server", connector: "Connector", vector_db: "Knowledge base", graph: "Graph",
  agent: "Canvas agent", context_product: "Context product",
};

/** Suspend / Resume, for the admin over the app (the same people who release it to PROD directly). */
export function SuspendCard({ app }: { app: CodedApp & { prod_direct?: boolean } }) {
  const client = useQueryClient();
  const { setErrorData, setSuccessData } = useAlertStore();
  const [busy, setBusy] = useState(false);
  const suspended = app.status === "suspended";
  if (!app.prod_direct && !suspended) return null;

  const toggle = async () => {
    setBusy(true);
    try {
      await setCodedAppSuspended(app.id, !suspended);
      setSuccessData({ title: suspended ? `${app.name} is resumed.` : `${app.name} is suspended.` });
      await client.invalidateQueries({ queryKey: ["useGetCodedApp"] });
    } catch (e) {
      setErrorData({ title: suspended ? "Not resumed" : "Not suspended", list: [apiError(e)] });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`rounded-lg border bg-card p-4 ${suspended ? "border-destructive/50" : ""}`}>
      <h3 className="text-sm font-semibold">{suspended ? "Suspended" : "Suspend app"}</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        {suspended
          ? "The platform refuses every call this app makes: models, MCP, connectors, context and agents. Its containers keep running."
          : "Refuse every platform call this app makes, at once, in every environment. Its containers keep running; Resume undoes it."}
      </p>
      {app.prod_direct && (
        <Button size="sm" variant={suspended ? "default" : "destructive"} loading={busy} onClick={toggle}
                data-testid={suspended ? "resume-app" : "suspend-app"}>
          {suspended ? "Resume" : "Suspend"}
        </Button>
      )}
    </div>
  );
}

function CapField({ value, disabled, onSave }: {
  value: number | null; disabled: boolean; onSave: (v: number | null) => Promise<void>;
}) {
  const [text, setText] = useState(value ? String(value) : "");
  const [busy, setBusy] = useState(false);
  const parsed = text.trim() === "" ? null : Number(text);
  const valid = parsed === null || (Number.isInteger(parsed) && parsed >= 1);
  const dirty = (parsed ?? null) !== (value ?? null);
  return (
    <div className="flex items-center gap-2">
      <Input className="h-8 w-32" type="number" min={1} value={text} placeholder="No cap" disabled={disabled}
             onChange={(e) => setText(e.target.value)} />
      {!disabled && dirty && (
        <Button size="sm" variant="outline" disabled={!valid} loading={busy}
                onClick={async () => { setBusy(true); try { await onSave(parsed); } finally { setBusy(false); } }}>
          Save
        </Button>
      )}
    </div>
  );
}

/** Daily caps (UTC) for the app and each binding, with today's use. Over a cap: "quota exceeded" until midnight. */
export function QuotaCard({ appId }: { appId: string }) {
  const quota = useGetCodedQuota(appId);
  const { setErrorData, setSuccessData } = useAlertStore();
  if (!quota.data) return null;
  const q = quota.data;
  const save = (bindingId?: string) => async (v: number | null) => {
    try {
      await setCodedQuota(appId, v, bindingId);
      setSuccessData({ title: v ? `Daily cap set to ${v}.` : "Daily cap removed." });
      await quota.refetch();
    } catch (e) {
      setErrorData({ title: "Cap not saved", list: [apiError(e)] });
    }
  };
  return (
    <div className="rounded-lg border bg-card p-4">
      <h3 className="text-sm font-semibold">Daily limits</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        The most platform calls a day (UTC) this app may make, in all environments. Past a limit its calls are refused
        with "quota exceeded" until midnight UTC. Empty means no limit.
        {!q.may_edit && " Only the department admin or a super admin can change them."}
      </p>
      <div className="space-y-2 text-sm">
        <div className="flex items-center justify-between gap-4">
          <span className="font-medium">Whole app <span className="text-xs text-muted-foreground">({q.used_today} today)</span></span>
          <CapField value={q.daily_quota} disabled={!q.may_edit} onSave={save()} />
        </div>
        {q.bindings.map((b) => (
          <div key={b.id} className="flex items-center justify-between gap-4">
            <span>
              {KIND[b.kind] ?? b.kind} <b>{b.name}</b>{" "}
              <Badge variant="secondaryStatic" size="sm">{b.stage.toUpperCase()}</Badge>{" "}
              <span className="text-xs text-muted-foreground">({b.used_today} today)</span>
            </span>
            <CapField value={b.daily_quota} disabled={!q.may_edit} onSave={save(b.id)} />
          </div>
        ))}
      </div>
    </div>
  );
}

/** Every resource the organisation's coded apps use, and the switch that turns it off for all of them. */
export function ResourcesCard() {
  const resources = useGetBoundResources();
  const { setErrorData, setSuccessData } = useAlertStore();
  const [busy, setBusy] = useState<string | null>(null);
  if (!resources.data?.length) return null;

  const flip = async (r: BoundResource) => {
    let reason = "";
    if (!r.switched_off) {
      const typed = window.prompt(`Switch ${r.name} off for every coded app? Say why (shown to the apps):`, "");
      if (typed === null) return;
      reason = typed;
    }
    setBusy(r.resource_id);
    try {
      if (r.switched_off) await switchOnResource(r.switched_off.id);
      else await switchOffResource(r, reason);
      setSuccessData({ title: `${r.name} is switched ${r.switched_off ? "back on" : "off"} for every app.` });
      await resources.refetch();
    } catch (e) {
      setErrorData({ title: "Not changed", list: [apiError(e)] });
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="mt-6 rounded-lg border bg-card p-4" data-testid="coded-resources">
      <h3 className="text-sm font-semibold">Resources used by coded apps</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        Switching a resource off refuses every app's calls to it at once; their bindings stay, so switching it back
        on restores them. A super admin can switch any; a department admin, what their department owns.
      </p>
      <div className="space-y-2 text-sm">
        {resources.data.map((r) => (
          <div key={`${r.kind}:${r.resource_id}`} className="flex items-center justify-between gap-4">
            <span className="min-w-0">
              <span className="text-muted-foreground">{KIND[r.kind] ?? r.kind}</span> <b>{r.name}</b>{" "}
              <span className="text-xs text-muted-foreground">
                used by {r.apps} app{r.apps === 1 ? "" : "s"} ({r.stages.map((s) => s.toUpperCase()).join(", ")})
              </span>
              {r.switched_off && (
                <span className="ml-2 text-xs text-destructive">
                  Switched off{r.switched_off.reason ? `: ${r.switched_off.reason}` : ""}
                </span>
              )}
            </span>
            {r.may_switch && (
              <Button size="sm" variant={r.switched_off ? "default" : "destructive"}
                      loading={busy === r.resource_id} onClick={() => flip(r)}
                      data-testid={`switch-${r.kind}-${r.resource_id}`}>
                {r.switched_off ? "Switch on" : "Switch off"}
              </Button>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
