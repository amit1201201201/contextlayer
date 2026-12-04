// Deleting a department (docs/agent-product-deletion-plan.md, U2). The department is the same row Helix calls a
// workspace, so the dialog shows both products' contents. All or nothing: everything inside is deleted. People whose
// only department this is are moved to another one, or deleted the U1 way. Two popups: the typed name, then
// "Are you sure?". Order: people (if deleting them), Helix's part, then Agent Fabric's part, which archives the unit.
import { Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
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
import { api } from "@/controllers/API/api";
import { removeFromAgentFabric, removeFromHelix } from "@/controllers/API/queries/auth/use-user-removal";
import useAlertStore from "@/stores/alertStore";

interface Person { principal_id: string; name: string; email: string; roles: string[]; only_here: boolean }
interface AfPreview {
  department: { id: string; name: string; protected: boolean };
  agents: { id: string; name: string; owner_name: string | null; uat: boolean; prod: boolean }[];
  projects: { id: string; name: string }[];
  catalogue: { kind: string; id: string; name: string }[];
  datasets: number;
  cost_limits: number;
  coded_apps: { id: string; name: string }[]; // never deleted with the department: moved out first
  people: Person[];
  move_targets: { id: string; name: string }[];
}
interface HxPreview {
  lakes: { id: string; name: string; products: { name: string; prod: boolean }[] }[];
  loose_products: number;
  connections: { id: string; name: string }[];
  service_accounts: number;
}

const KIND: Record<string, string> = {
  mcp_servers: "MCP server", connectors: "Connector", knowledge_bases: "Knowledge base", guardrails: "Guardrail",
  models: "Model", vector_dbs: "Vector DB",
};
const errorText = (e: any) => e?.response?.data?.detail || e?.message || "Please try again.";

async function helix<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/helix/api/v1/admin/workspaces/${path}`, {
    method: body ? "POST" : "GET",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const json = await res.json().catch(() => null);
  if (!res.ok) throw new Error(json?.error?.message || json?.detail?.error?.message || `Helix answered ${res.status}.`);
  return json as T;
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</div>
      <div className="rounded-md border px-3 py-2 text-sm">{children}</div>
    </div>
  );
}

export function DeleteDepartmentModal({
  open, setOpen, departmentId, departmentName, onDeleted,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  departmentId: string;
  departmentName: string;
  onDeleted?: () => void;
}) {
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const [af, setAf] = useState<AfPreview | null>(null);
  const [hx, setHx] = useState<HxPreview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [hxError, setHxError] = useState<string | null>(null);
  const [peopleChoice, setPeopleChoice] = useState<"move" | "delete">("move");
  const [moveTo, setMoveTo] = useState("");
  const [typed, setTyped] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setAf(null); setHx(null); setLoadError(null); setHxError(null); setTyped(""); setError(null);
    setConfirming(false); setPeopleChoice("move");
    api.get<AfPreview>(`/api/departments/${departmentId}/deletion`).then(
      (r) => { setAf(r.data); setLoadError(null); setMoveTo(r.data.move_targets[0]?.id ?? ""); },
      // The client cancels a duplicate of a request already in flight (React runs this effect twice in dev):
      // that is not a failure to show.
      (e) => e?.code !== "ERR_CANCELED" && e?.message !== "canceled" && setLoadError(errorText(e)),
    );
    helix<HxPreview>(`${departmentId}/deletion`).then(setHx, (e) => setHxError(e.message));
  }, [open, departmentId]);

  const name = af?.department.name ?? departmentName;
  const movers = (af?.people ?? []).filter((p) => p.only_here);
  const stays = (af?.people ?? []).filter((p) => !p.only_here);
  const stoppedBy = af?.department.protected
    ? `The ${name} can't be deleted.`
    : af?.coded_apps?.length
      ? `${name} has coded apps (${af.coded_apps.map((c) => c.name).join(", ")}). Move them to a project in another department first.`
    : hxError
      ? `Context Helix could not be checked, so nothing can be deleted yet: ${hxError}`
      : peopleChoice === "move" && movers.length > 0 && !moveTo
        ? "Choose where their people go."
        : null;
  const canDelete = !!af && !!hx && !stoppedBy && typed.trim() === name;

  const submit = async () => {
    setBusy(true);
    setError(null);
    let step = "";
    try {
      if (peopleChoice === "delete") {
        for (const p of movers) {
          step = `deleting ${p.name}`;
          const body = { mode: "delete" as const, owners: {}, confirm: p.email };
          if (p.roles.some((r) => r.startsWith("helix:"))) await removeFromHelix(p.principal_id, body);
          if (p.roles.some((r) => r.startsWith("agentcore:"))) await removeFromAgentFabric(p.principal_id, body);
        }
      }
      step = "deleting its Context Helix work";
      await helix(`${departmentId}/deletion`, { confirm_name: name });
      step = "deleting its Agent Fabric work and archiving it";
      await api.post(`/api/departments/${departmentId}/deletion`, {
        confirm_name: name, finish: true, move_people_to: peopleChoice === "move" ? moveTo || null : null,
      });
      setSuccessData({ title: `Department ${name} was deleted.` });
      setConfirming(false);
      setOpen(false);
      onDeleted?.();
    } catch (e: any) {
      setConfirming(false);
      setError(`Stopped while ${step}: ${errorText(e)} What finished stays done; try again to finish the rest.`);
    } finally {
      setBusy(false);
    }
  };

  const agents = af?.agents ?? [];
  const lakes = hx?.lakes ?? [];
  return (
    <>
      <Dialog open={open} onOpenChange={(o) => !busy && setOpen(o)}>
        <DialogContent className="max-w-2xl" onClick={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>Delete department {name}</DialogTitle>
            <DialogDescription>
              Everything inside is deleted, in Agent Fabric and Context Helix. Agents and products stop running.
              The department is then archived: hidden everywhere, with its audit and cost history kept.
            </DialogDescription>
          </DialogHeader>
          {!af && !loadError && <div className="py-6 text-sm text-muted-foreground">Checking what is inside...</div>}
          {loadError && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{loadError}</div>}
          {af && (
            <div className="max-h-[60vh] space-y-4 overflow-y-auto pr-1">
              <Section title="Agent Fabric">
                {agents.length + af.projects.length + af.catalogue.length + af.datasets + (af.coded_apps?.length ?? 0) === 0 && (
                  <span className="text-muted-foreground">Nothing here.</span>)}
                {agents.map((a) => (
                  <div key={a.id} className="flex flex-wrap items-center gap-2">
                    <span className="text-muted-foreground">Agent</span>{a.name}
                    {a.uat && <Badge variant="secondaryStatic" size="sm">UAT</Badge>}
                    {a.prod && <Badge variant="successStatic" size="sm">PROD</Badge>}
                    {a.owner_name && <span className="text-xs text-muted-foreground">({a.owner_name})</span>}
                  </div>
                ))}
                {af.projects.map((p) => <div key={p.id}><span className="text-muted-foreground">Project</span> {p.name}</div>)}
                {af.catalogue.map((c) => (
                  <div key={c.id}><span className="text-muted-foreground">{KIND[c.kind] ?? c.kind}</span> {c.name}</div>))}
                {(af.coded_apps ?? []).map((c) => (
                  <div key={c.id}><span className="text-muted-foreground">Coded app</span> {c.name}</div>))}
                {af.datasets > 0 && <div className="text-muted-foreground">{af.datasets} dataset(s)</div>}
                {af.cost_limits > 0 && <div className="text-muted-foreground">its cost limit</div>}
              </Section>
              <Section title="Context Helix">
                {!hx && !hxError && <span className="text-muted-foreground">Checking...</span>}
                {hxError && <span className="text-error-foreground">{hxError}</span>}
                {hx && lakes.length + hx.connections.length + hx.loose_products === 0 && (
                  <span className="text-muted-foreground">Nothing here.</span>)}
                {lakes.map((l) => (
                  <div key={l.id}>
                    <span className="text-muted-foreground">Lake</span> {l.name}
                    {l.products.map((p) => (
                      <span key={p.name} className="ml-2 inline-flex items-center gap-1">
                        · {p.name} {p.prod && <Badge variant="successStatic" size="sm">PROD</Badge>}
                      </span>))}
                  </div>
                ))}
                {hx?.connections.map((c) => <div key={c.id}><span className="text-muted-foreground">Connection</span> {c.name}</div>)}
                {(hx?.service_accounts ?? 0) > 0 && <div className="text-muted-foreground">{hx!.service_accounts} share(s) revoked</div>}
              </Section>
              <Section title="People">
                {movers.length === 0 && stays.length === 0 && <span className="text-muted-foreground">Nobody works here.</span>}
                {movers.length > 0 && (
                  <div className="space-y-2">
                    <div>{movers.map((p) => p.name).join(", ")} work only here.</div>
                    <label className="flex items-center gap-2">
                      <input type="radio" checked={peopleChoice === "move"} onChange={() => setPeopleChoice("move")} />
                      Move them to
                      <select className="rounded-md border bg-background px-2 py-1 text-foreground" value={moveTo} onChange={(e) => setMoveTo(e.target.value)}>
                        {af.move_targets.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                      </select>
                      <span className="text-xs text-muted-foreground">(admins become developers there)</span>
                    </label>
                    <label className="flex items-center gap-2">
                      <input type="radio" checked={peopleChoice === "delete"} onChange={() => setPeopleChoice("delete")} />
                      Delete them, with their work
                    </label>
                  </div>
                )}
                {stays.length > 0 && (
                  <div className="mt-1 text-muted-foreground">
                    {stays.map((p) => p.name).join(", ")} also work elsewhere and only lose their role here.
                  </div>
                )}
              </Section>
              {stoppedBy && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{stoppedBy}</div>}
              {!af.department.protected && (
                <div className="space-y-1">
                  <label className="text-sm font-medium" htmlFor="confirm-department-name">
                    Type <span className="font-mono">{name}</span> to confirm
                  </label>
                  <Input id="confirm-department-name" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
                </div>
              )}
              {error && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{error}</div>}
            </div>
          )}
          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setOpen(false)} disabled={busy}>Cancel</Button>
            <Button variant="destructive" disabled={busy || !canDelete} onClick={() => setConfirming(true)}
                    data-testid="btn-delete-department">Delete</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={confirming} onOpenChange={(o) => !busy && setConfirming(o)}>
        <DialogContent onClick={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>
              <div className="flex items-center">
                <Trash2 className="h-6 w-6 pr-1 text-foreground" strokeWidth={1.5} />
                <span className="pl-2">Are you sure?</span>
              </div>
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-2 pb-3 text-sm">
            <p>
              This will permanently delete everything in {name}: {agents.length} agent(s), {af?.projects.length ?? 0}{" "}
              project(s), {lakes.length} lake(s) and {hx?.connections.length ?? 0} connection(s).{" "}
              {movers.length > 0 && (peopleChoice === "move"
                ? `${movers.length} person(s) move to ${af?.move_targets.find((t) => t.id === moveTo)?.name}.`
                : `${movers.length} person(s) are deleted.`)}
            </p>
            <p>This can't be undone.</p>
          </div>
          <DialogFooter>
            <Button variant="outline" className="mr-1" onClick={() => setConfirming(false)} disabled={busy}>Cancel</Button>
            <Button variant="destructive" loading={busy} onClick={submit} data-testid="btn-confirm-delete-department">
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** The Admin page's list of departments, each with Delete (super admins only). */
export default function DepartmentsDialog({
  open, setOpen, departments, onChanged,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  departments: { id: string; name: string }[];
  onChanged: () => void;
}) {
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  return (
    <>
      <Dialog open={open && !deleting} onOpenChange={setOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Departments</DialogTitle>
            <DialogDescription>In Context Helix these are the workspaces.</DialogDescription>
          </DialogHeader>
          <div className="max-h-[50vh] divide-y overflow-y-auto rounded-md border">
            {departments.map((d) => (
              <div key={d.id} className="flex items-center justify-between px-3 py-2 text-sm">
                {d.name}
                <Button variant="outline" size="sm" onClick={() => setDeleting(d)} data-testid={`delete-department-${d.name}`}>
                  <Trash2 className="mr-1 h-4 w-4" /> Delete
                </Button>
              </div>
            ))}
          </div>
        </DialogContent>
      </Dialog>
      {deleting && (
        <DeleteDepartmentModal
          open={!!deleting}
          setOpen={(o) => { if (!o) setDeleting(null); }}
          departmentId={deleting.id}
          departmentName={deleting.name}
          onDeleted={() => { setDeleting(null); setOpen(false); onChanged(); }}
        />
      )}
    </>
  );
}
