// The delete-user dialog (docs/agent-product-deletion-plan.md, U1). The admin chooses which products to delete the
// person from and whether their work goes to a new owner (one per department / workspace) or is deleted with them.
// Each product does its own part; the person is signed out everywhere only when no product role is left.
//
// With `deactivate`, the same choice of what happens to their work, but they keep their roles and are switched off in
// every product until someone activates them (the Active box on the Users page).
import { Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  type RemovalGroup,
  deactivateInAgentFabric,
  deactivateInHelix,
  removeFromAgentFabric,
  removeFromHelix,
  useGetHelixRemoval,
  useGetUserRemoval,
} from "@/controllers/API/queries/auth/use-user-removal";
import useAlertStore from "@/stores/alertStore";

type Product = "agentcore" | "helix";
const PRODUCT_NAME: Record<Product, string> = { agentcore: "Agent Fabric", helix: "Context Helix" };
const KIND: Record<string, string> = {
  agents: "Agent", projects: "Project", mcp_servers: "MCP server", connectors: "Connector",
  knowledge_bases: "Knowledge base", guardrails: "Guardrail", models: "Model", vector_dbs: "Vector DB",
  datasets: "Dataset", coded_apps: "Coded app", lakes: "Lake", products: "Context product", shares: "Share", consumers: "Consumer",
  threads: "Autopilot thread", concepts: "concepts", views: "saved views",
};
const ROLE = (r: string) => r.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

function errorText(e: any) {
  return e?.response?.data?.detail || e?.message || "Please try again.";
}

function GroupBlock({
  group, mode, owner, setOwner,
}: {
  group: RemovalGroup;
  mode: "handover" | "delete";
  owner: string | undefined;
  setOwner: (id: string) => void;
}) {
  const counted = Object.entries(group.counts ?? {}).filter(([k]) => k === "concepts" || k === "views");
  const kept = group.items.filter((i) => i.on_delete === "keep").length + counted.length;
  return (
    <div className="rounded-md border px-3 py-2">
      <div className="mb-1 text-sm font-medium">{group.name}</div>
      <div className="space-y-1">
        {group.items.map((i) => (
          <div key={i.id} className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted-foreground">{KIND[i.kind] ?? i.kind}</span>
            <span>{i.name}</span>
            {i.uat && <Badge variant="secondaryStatic" size="sm">UAT</Badge>}
            {i.prod && <Badge variant="successStatic" size="sm">PROD</Badge>}
            {!!i.coded_apps?.length && (
              <span className="text-xs text-muted-foreground">(coded apps: {i.coded_apps.join(", ")})</span>
            )}
            {mode === "delete" && (
              <Badge variant={i.on_delete === "delete" ? "errorStatic" : "gray"} size="sm">
                {i.on_delete === "delete" ? "deleted" : "kept"}
              </Badge>
            )}
          </div>
        ))}
        {counted.map(([k, n]) => (
          <div key={k} className="text-sm text-muted-foreground">{n} {KIND[k]}</div>
        ))}
      </div>
      {mode === "handover" ? (
        <div className="mt-2 flex items-center gap-2 text-sm">
          <span className="shrink-0">New owner:</span>
          {group.candidates.length ? (
            <Select value={owner} onValueChange={setOwner}>
              <SelectTrigger className="h-8"><SelectValue placeholder="Choose someone" /></SelectTrigger>
              <SelectContent>
                {group.candidates.map((c) => (
                  <SelectItem key={c.id} value={c.id}>{c.name} ({ROLE(c.role)})</SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <span className="text-error-foreground">Nobody here can own it. Give someone a role here first, or delete it.</span>
          )}
        </div>
      ) : kept ? (
        <div className="mt-2 text-xs text-muted-foreground">Kept, because others use it: it goes to you.</div>
      ) : null}
    </div>
  );
}

export default function DeleteUserModal({
  open, setOpen, userId, userName, onDeleted, deactivate = false,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  userId: string;
  userName: string;
  onDeleted?: () => void;
  deactivate?: boolean;
}) {
  const af = useGetUserRemoval(userId, open);
  const principal = af.data?.user.principal_id;
  // Asked whenever they have a platform identity: Helix answers whether they hold a role or own anything there.
  const hx = useGetHelixRemoval(principal, open && !!af.data);
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const [products, setProducts] = useState<Record<Product, boolean>>({ agentcore: true, helix: false });
  const [mode, setMode] = useState<"handover" | "delete">("handover");
  const [owners, setOwners] = useState<Record<Product, Record<string, string>>>({ agentcore: {}, helix: {} });
  const [confirm, setConfirm] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setMode("handover");
      setConfirm("");
      setConfirming(false);
      setError(null);
    }
  }, [open]);
  useEffect(() => {
    setProducts({ agentcore: !!af.data?.in_products.agentcore, helix: !!hx.data?.in_products.helix });
    const pick = (gs?: RemovalGroup[]) =>
      Object.fromEntries((gs ?? []).filter((g) => g.default_owner).map((g) => [g.key, g.default_owner as string]));
    setOwners({ agentcore: pick(af.data?.groups), helix: pick(hx.data?.groups) });
  }, [af.data, hx.data]);

  const name = af.data?.user.name ?? userName;
  const email = af.data?.user.email || af.data?.user.username || "";
  const groups: Record<Product, RemovalGroup[]> = { agentcore: af.data?.groups ?? [], helix: hx.data?.groups ?? [] };
  const chosen = (Object.keys(products) as Product[]).filter((p) => products[p]);
  const verb = deactivate ? "Deactivate" : "Delete";
  const prodInvolved =
    mode === "delete" && ((products.agentcore && !!af.data?.has_prod) || (products.helix && !!hx.data?.has_prod));
  const missingOwner =
    mode === "handover" && chosen.some((p) => groups[p].some((g) => !owners[p][g.key]));
  // A coded app keeps its project from being deleted; handing the work over is fine.
  const heldByApps =
    mode === "delete" && products.agentcore &&
    groups.agentcore.some((g) => g.items.some((i) => i.kind === "projects" && i.on_delete === "delete" && !!i.coded_apps?.length));
  const canDelete =
    chosen.length > 0 && !missingOwner && !heldByApps &&
    (!prodInvolved || confirm.trim().toLowerCase() === email.toLowerCase());
  const everywhere =
    deactivate ||
    chosen.length > 0 &&
    (["agentcore", "helix"] as Product[]).every((p) => products[p] || !(p === "agentcore" ? af.data?.in_products.agentcore : hx.data?.in_products.helix));
  const running = af.data?.running;
  const loadError = af.error ? errorText(af.error) : null;

  const plan = useMemo(() => {
    const n = chosen.reduce((s, p) => s + groups[p].reduce((t, g) => t + g.items.length, 0), 0);
    if (!n) return "They own nothing in the chosen products.";
    return mode === "handover"
      ? `Their ${n} item${n === 1 ? "" : "s"} will go to the new owners you chose.`
      : `Their agents, projects, lakes and products will be deleted; anything others use is kept and goes to you.`;
  }, [chosen, groups, mode]);

  const submit = async () => {
    setBusy(true);
    setError(null);
    const done: string[] = [];
    try {
      if (products.helix && principal) {
        const body = { mode, owners: owners.helix, confirm: confirm.trim() || undefined };
        await (deactivate ? deactivateInHelix : removeFromHelix)(principal, body);
        done.push(PRODUCT_NAME.helix);
      }
      if (products.agentcore) {
        const body = { mode, owners: owners.agentcore, confirm: confirm.trim() || undefined };
        await (deactivate ? deactivateInAgentFabric : removeFromAgentFabric)(userId, body);
        done.push(PRODUCT_NAME.agentcore);
      }
      setSuccessData({
        title: deactivate ? `${name} was deactivated.` : `${name} was deleted from ${done.join(" and ")}.`,
      });
      setConfirming(false);
      setOpen(false);
      onDeleted?.();
    } catch (e: any) {
      setConfirming(false);
      setError((done.length ? `Done in ${done.join(" and ")}, but not the rest: ` : "") + errorText(e));
      af.refetch();
      if (principal) hx.refetch();
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Dialog open={open} onOpenChange={(o) => !busy && setOpen(o)}>
        <DialogContent className="max-w-2xl" onClick={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>{verb} user {name}</DialogTitle>
            <DialogDescription>
              {deactivate
                ? "They keep their roles but can't sign in to any product until someone activates them. Choose what " +
                  "happens to their work: it stays with its new owner when they come back."
                : "Choose the products to delete them from, and what happens to their work. Their name stays on " +
                  "history (who deployed or approved what)."}
            </DialogDescription>
          </DialogHeader>

          {af.isLoading && <div className="py-6 text-sm text-muted-foreground">Checking what they own...</div>}
          {loadError && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{loadError}</div>}

          {af.data && (
            <div className="max-h-[60vh] space-y-4 overflow-y-auto pr-1">
              <div className={deactivate ? "hidden" : "space-y-1"}>
                <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Delete from</div>
                <div className="flex flex-wrap gap-4">
                  {(["agentcore", "helix"] as Product[])
                    .filter((p) => (p === "helix" ? !!hx.data?.in_products.helix || !!hx.error : af.data!.in_products[p]))
                    .map((p) => (
                      <label key={p} className="flex items-center gap-2 text-sm">
                        <Checkbox
                          checked={products[p]}
                          disabled={p === "helix" && !hx.data}
                          onCheckedChange={(v) => setProducts((s) => ({ ...s, [p]: !!v }))}
                        />
                        {PRODUCT_NAME[p]}
                      </label>
                    ))}
                </div>
                {hx.error && af.data.in_products.helix && (
                  <div className="text-xs text-error-foreground">Context Helix: {errorText(hx.error)}</div>
                )}
              </div>

              <div className="space-y-1">
                <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Their work</div>
                <label className="flex items-center gap-2 text-sm">
                  <input type="radio" checked={mode === "handover"} onChange={() => setMode("handover")} />
                  Give it to a new owner (PROD keeps running)
                </label>
                <label className="flex items-center gap-2 text-sm">
                  <input type="radio" checked={mode === "delete"} onChange={() => setMode("delete")} />
                  Delete it with the user
                </label>
              </div>

              {chosen.map((p) => (
                <div key={p} className="space-y-2">
                  <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {PRODUCT_NAME[p]}
                  </div>
                  {groups[p].length ? (
                    groups[p].map((g) => (
                      <GroupBlock
                        key={g.key}
                        group={g}
                        mode={mode}
                        owner={owners[p][g.key]}
                        setOwner={(id) => setOwners((s) => ({ ...s, [p]: { ...s[p], [g.key]: id } }))}
                      />
                    ))
                  ) : (
                    <p className="text-sm text-muted-foreground">They own nothing here.</p>
                  )}
                </div>
              ))}

              {products.agentcore && running && (running.triggers || running.api_keys || running.teams_apps) ? (
                <div className="rounded-md bg-muted p-3 text-sm">
                  {running.triggers} trigger(s), {running.api_keys} API key(s) and {running.teams_apps} Teams app(s)
                  they set up {mode === "handover" ? "keep working and move to the agent's new owner" : "go with the agents they belong to"}.
                  {running.email_triggers > 0 && mode === "handover" && (
                    <> {running.email_triggers} email trigger(s) read their own mailbox and stop when their Microsoft
                    account is closed: link another mailbox.</>
                  )}
                </div>
              ) : null}
              {(af.data.waiting_on_them > 0 || (hx.data?.waiting_on_them ?? 0) > 0) && (
                <p className="text-sm text-muted-foreground">
                  Requests waiting for their approval go to their department or workspace admins.
                </p>
              )}
              {heldByApps && (
                <p className="rounded-md bg-error-background p-3 text-sm text-error-foreground">
                  Some of their projects hold coded apps, so they can't be deleted. Move the apps to another project
                  first, or give the work to a new owner.
                </p>
              )}
              {everywhere && (
                <p className="text-sm">
                  {deactivate
                    ? "They will be signed out and can't sign in until someone activates them."
                    : "They will be signed out and can't sign in again."}
                </p>
              )}

              {prodInvolved && (
                <div className="space-y-1">
                  <label className="text-sm font-medium" htmlFor="confirm-user-email">
                    PROD is involved: type <span className="font-mono">{email}</span> to confirm
                  </label>
                  <Input id="confirm-user-email" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
                </div>
              )}
              {error && <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{error}</div>}
            </div>
          )}

          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setOpen(false)} disabled={busy}>Cancel</Button>
            {af.data && (
              <Button variant="destructive" disabled={busy || !canDelete} onClick={() => setConfirming(true)}
                      data-testid={deactivate ? "btn-deactivate-user" : "btn-delete-user"}>
                {verb}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* "Are you sure?" -- the same small popup as the agent and project dialogs. */}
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
            {deactivate ? (
              <>
                <p>This will deactivate {name}: they are signed out and can't sign in. {plan}</p>
                <p>Their roles are kept. Activate them on the Users page to let them back in.</p>
              </>
            ) : (
              <>
                <p>This will delete {name} from {chosen.map((p) => PRODUCT_NAME[p]).join(" and ")}. {plan}</p>
                <p>This can't be undone.</p>
              </>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" className="mr-1" onClick={() => setConfirming(false)} disabled={busy}>Cancel</Button>
            <Button variant="destructive" loading={busy} onClick={submit}
                    data-testid={deactivate ? "btn-confirm-deactivate-user" : "btn-confirm-delete-user"}>
              {verb}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
