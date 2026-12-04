// The agent delete dialog (docs/agent-product-deletion-plan.md, D1.5): tick the deployed versions to delete -- all
// of them ("Select all") deletes the agent itself -- then confirm. The backend decides who may (owner / department
// admin / super admin) and sends an owner's PROD deletion for approval; the dialog says so before anything happens.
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
import { Textarea } from "@/components/ui/textarea";
import {
  type AgentDeletionResult,
  type DeletionEnv,
  type DeletionVersion,
  useGetAgentDeletion,
  usePostAgentDeletion,
  whatTakesOver,
} from "@/controllers/API/queries/agents/use-agent-deletion";
import useAlertStore from "@/stores/alertStore";

const ENV_LABEL: Record<DeletionEnv, string> = { prod: "PROD", uat: "UAT" };

function label(rows: { environment: DeletionEnv; version: number }[]) {
  return rows.map((v) => `${ENV_LABEL[v.environment]} v${v.version}`).join(", ");
}

function summary(r: AgentDeletionResult) {
  if (r.agent_deleted) return "Agent deleted, with all its versions.";
  const parts: string[] = [];
  if (r.removed.length) parts.push(`Deleted ${label(r.removed)}.`);
  if (r.requested)
    parts.push(
      `${label(r.requested.versions)}${r.requested.delete_agent ? " and the agent" : ""} sent for approval.`,
    );
  return parts.join(" ");
}

function VersionRow({
  v,
  checked,
  onChange,
}: {
  v: DeletionVersion;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const ties = [
    v.api_keys ? `${v.api_keys} API key${v.api_keys > 1 ? "s" : ""}` : null,
    v.triggers ? `${v.triggers} trigger${v.triggers > 1 ? "s" : ""}` : null,
    v.shared_with ? `shared with ${v.shared_with}` : null,
    v.in_registry ? "listed in the registry" : null,
    v.moved_to_prod ? "promoted to PROD (that copy stays)" : null,
  ].filter(Boolean);
  return (
    <label className="flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2 hover:bg-muted/50">
      <Checkbox
        checked={checked}
        onCheckedChange={(c) => onChange(c === true)}
        aria-label={`${ENV_LABEL[v.environment]} version ${v.version}`}
        className="mt-0.5"
      />
      <div className="flex-1">
        <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
          v{v.version}
          {v.default ? (
            <Badge variant="successStatic" size="sm">Live</Badge>
          ) : v.serving ? (
            <Badge variant="secondaryStatic" size="sm">Running</Badge>
          ) : (
            <Badge variant="gray" size="sm">{v.status.toLowerCase().replace("_", " ")}</Badge>
          )}
          {!v.enabled && <Badge variant="errorStatic" size="sm">disabled</Badge>}
        </div>
        {ties.length > 0 && <div className="text-xs text-muted-foreground">{ties.join(" · ")}</div>}
      </div>
    </label>
  );
}

export default function DeleteAgentModal({
  open,
  setOpen,
  agentId,
  agentName,
  onAgentDeleted,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  agentId: string;
  agentName: string;
  onAgentDeleted?: () => void;
}) {
  const { data, isLoading, error } = useGetAgentDeletion(agentId, open);
  const remove = usePostAgentDeletion(agentId);
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const [selected, setSelected] = useState<string[]>([]);
  const [confirmName, setConfirmName] = useState("");
  const [reason, setReason] = useState("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    if (open) {
      setSelected([]);
      setConfirmName("");
      setReason("");
      setSubmitError(null);
      setConfirming(false);
    }
  }, [open]);

  const name = data?.agent.name ?? agentName;
  const versions = data?.versions ?? [];
  const chosen = useMemo(() => new Set(selected), [selected]);
  const chosenRows = versions.filter((v) => chosen.has(v.deployment_id));
  const allSelected = versions.length > 0 && chosenRows.length === versions.length;
  const complete = versions.length === 0 || allSelected; // every version (or none deployed): the agent goes too
  const prodChosen = chosenRows.filter((v) => v.environment === "prod");
  const ownerWaits = !!data && !data.rights.prod_direct && prodChosen.length > 0;
  const takesOver = allSelected ? {} : whatTakesOver(versions, chosen);
  const nameOk = confirmName.trim() === name;
  const pending = data?.pending_request;
  const busy = remove.isPending;
  const canDelete =
    !!data?.rights.can_delete && (complete || chosenRows.length > 0) && (!prodChosen.length || nameOk);
  const loadError =
    (error as any)?.response?.data?.detail || (error ? "Could not load what is deployed." : null);

  const submit = () => {
    setSubmitError(null);
    remove.mutate(
      {
        deployment_ids: complete ? [] : selected,
        delete_agent: complete,
        confirm_name: confirmName.trim() || undefined,
        reason: reason.trim() || undefined,
      },
      {
        onSuccess: (r) => {
          setSuccessData({ title: summary(r) || "Done." });
          if (r.agent_deleted) onAgentDeleted?.();
          setConfirming(false);
          setOpen(false);
        },
        onError: (e: any) => {
          setConfirming(false);
          setSubmitError(e?.response?.data?.detail || e?.message || "Please try again.");
        },
      },
    );
  };

  const section = (env: DeletionEnv) => {
    const rows = versions.filter((v) => v.environment === env);
    if (!rows.length) return null;
    return (
      <div className="space-y-2">
        <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{ENV_LABEL[env]}</div>
        {rows.map((v) => (
          <VersionRow
            key={v.deployment_id}
            v={v}
            checked={chosen.has(v.deployment_id)}
            onChange={(c) =>
              setSelected((s) => (c ? [...s, v.deployment_id] : s.filter((id) => id !== v.deployment_id)))
            }
          />
        ))}
      </div>
    );
  };

  // What the "Are you sure?" popup says will happen.
  const confirmText = (() => {
    const now = ownerWaits ? chosenRows.filter((v) => v.environment !== "prod") : chosenRows;
    const lines: string[] = [];
    if (complete && !ownerWaits) {
      lines.push(
        `This will permanently delete the agent ${name}` + (versions.length ? ` and all its versions (${label(versions)}).` : "."),
      );
    } else if (now.length) {
      lines.push(`This will permanently delete ${label(now)} of ${name}.`);
    }
    if (ownerWaits) {
      lines.push(
        `${label(prodChosen)}${complete ? " and the agent itself" : ""} will be sent to ` +
          `${data?.approver?.name ?? "the approver"} for approval, and deleted once they approve.`,
      );
    }
    return lines;
  })();

  return (
    <>
      <Dialog open={open} onOpenChange={(o) => !busy && setOpen(o)}>
        <DialogContent className="max-w-2xl" onClick={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>Delete {name}</DialogTitle>
            <DialogDescription>
              Deleting is permanent. A deleted version stops running, and its API keys, triggers and conversation
              history go with it.
            </DialogDescription>
          </DialogHeader>

          {isLoading && <div className="py-6 text-sm text-muted-foreground">Checking what is deployed...</div>}
          {loadError && (
            <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{loadError}</div>
          )}
          {data && !data.rights.can_delete && (
            <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{data.rights.reason}</div>
          )}

          {data && data.rights.can_delete && (
            <div className="max-h-[55vh] space-y-4 overflow-y-auto pr-1">
              {pending && (
                <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                  A request to delete {pending.versions.map((v) => `PROD v${v.version}`).join(", ")}
                  {pending.delete_agent ? " and the agent" : ""} is waiting for approval.
                </div>
              )}
              {versions.length === 0 ? (
                <p className="text-sm">
                  This agent is not deployed anywhere. Deleting it removes the agent and its message history.
                  {data.teams_app && " Its Teams app must also be removed in the Teams admin centre."}
                </p>
              ) : (
                <>
                  <label className="flex cursor-pointer items-center gap-3 rounded-md bg-muted/60 px-3 py-2 text-sm font-medium">
                    <Checkbox
                      checked={allSelected ? true : chosenRows.length ? "indeterminate" : false}
                      onCheckedChange={(c) => setSelected(c === true ? versions.map((v) => v.deployment_id) : [])}
                      aria-label="Select all versions"
                      data-testid="checkbox-select-all-versions"
                    />
                    Select all
                    <span className="font-normal text-muted-foreground">(deletes the agent itself)</span>
                  </label>
                  {section("prod")}
                  {section("uat")}
                </>
              )}

              {(Object.keys(takesOver) as DeletionEnv[]).map((env) => (
                <div key={env} className="text-sm">
                  {takesOver[env] != null
                    ? `${ENV_LABEL[env]} callers that name no version will get v${takesOver[env]} instead.`
                    : `${ENV_LABEL[env]} will have no running version.`}
                </div>
              ))}

              {ownerWaits && (
                <div className="rounded-md bg-muted p-3 text-sm">
                  {data.approver
                    ? `PROD versions are sent to ${data.approver.name} for approval; UAT versions are deleted now.`
                    : "Nobody can approve deleting PROD versions: the department has no admin and the organisation no super admin."}
                </div>
              )}

              {prodChosen.length > 0 && (
                <div className="space-y-1">
                  <label className="text-sm font-medium" htmlFor="confirm-agent-name">
                    PROD is involved: type <span className="font-mono">{name}</span> to confirm
                  </label>
                  <Input
                    id="confirm-agent-name"
                    value={confirmName}
                    onChange={(e) => setConfirmName(e.target.value)}
                    autoComplete="off"
                  />
                </div>
              )}
              {ownerWaits && (
                <Textarea
                  placeholder="Why (sent with the approval request)"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  rows={2}
                />
              )}
              {submitError && (
                <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{submitError}</div>
              )}
            </div>
          )}

          <DialogFooter className="gap-2">
            <Button variant="outline" onClick={() => setOpen(false)} disabled={busy}>
              Cancel
            </Button>
            {data?.rights.can_delete && (
              <Button
                variant="destructive"
                disabled={busy || !canDelete}
                onClick={() => setConfirming(true)}
                data-testid="btn-delete-agent"
              >
                Delete
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* "Are you sure?" -- the same look as the app's delete confirmation, saying exactly what will happen. */}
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
            {confirmText.map((line) => (
              <p key={line}>{line}</p>
            ))}
            <p>This can't be undone.</p>
          </div>
          <DialogFooter>
            <Button variant="outline" className="mr-1" onClick={() => setConfirming(false)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="destructive" loading={busy} onClick={submit} data-testid="btn-confirm-delete-agent">
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
