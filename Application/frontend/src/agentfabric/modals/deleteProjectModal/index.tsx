// The project delete dialog (docs/agent-product-deletion-plan.md, D3). All or nothing: it lists every agent in the
// project and where each runs, then deletes the project with all of them -- no ticking. A single agent or version is
// deleted from the agent's own dialog. The backend decides who may, and sends an owner's project with agents in PROD
// for approval as one request; the dialog says so before anything happens.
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
import { Textarea } from "@/components/ui/textarea";
import type { DeletionVersion } from "@/controllers/API/queries/agents/use-agent-deletion";
import {
  type ProjectDeletionResult,
  useGetProjectDeletion,
  usePostProjectDeletion,
} from "@/controllers/API/queries/folders/use-project-deletion";
import useAlertStore from "@/stores/alertStore";

function versionBadge(v: DeletionVersion) {
  const label = `${v.environment.toUpperCase()} v${v.version}`;
  if (v.default) return <Badge key={v.deployment_id} variant="successStatic" size="sm">{label} · Live</Badge>;
  if (v.serving) return <Badge key={v.deployment_id} variant="secondaryStatic" size="sm">{label}</Badge>;
  return <Badge key={v.deployment_id} variant="gray" size="sm">{label} · {v.status.toLowerCase().replace("_", " ")}</Badge>;
}

function summary(name: string, r: ProjectDeletionResult) {
  if (r.project_deleted)
    return `Project ${name} deleted` + (r.agents_deleted ? `, with its ${r.agents_deleted} agent${r.agents_deleted > 1 ? "s" : ""}.` : ".");
  return `Deleting project ${name} was sent for approval.`;
}

export default function DeleteProjectModal({
  open,
  setOpen,
  projectId,
  projectName,
  onProjectDeleted,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  projectId: string;
  projectName: string;
  onProjectDeleted?: () => void;
}) {
  const { data, isLoading, error } = useGetProjectDeletion(projectId, open);
  const remove = usePostProjectDeletion(projectId);
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const [confirmName, setConfirmName] = useState("");
  const [reason, setReason] = useState("");
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    if (open) {
      setConfirmName("");
      setReason("");
      setSubmitError(null);
      setConfirming(false);
    }
  }, [open]);

  const name = data?.project.name ?? projectName;
  const agents = data?.agents ?? [];
  const prodInvolved = (data?.prod.length ?? 0) > 0;
  const waits = !!data?.needs_approval;
  const busy = remove.isPending;
  const stoppedBy = data?.protected
    ? `The ${name} can't be deleted.`
    : data?.blocked.length
      ? "These agents keep the project from being deleted. Ask their owner or an admin, or move them out first."
      : waits && data?.pending_request
        ? "A request to delete this project is already waiting for approval."
        : waits && !data?.approver
          ? "Nobody can approve deleting this project: its department has no admin and its organisation no super admin."
          : null;
  const canDelete = !!data?.rights.can_delete && !stoppedBy && (!prodInvolved || confirmName.trim() === name);
  const loadError =
    (error as any)?.response?.data?.detail || (error ? "Could not load what is in this project." : null);

  const submit = () => {
    setSubmitError(null);
    remove.mutate(
      { confirm_name: confirmName.trim() || undefined, reason: reason.trim() || undefined },
      {
        onSuccess: (r) => {
          setSuccessData({ title: summary(name, r) });
          if (r.project_deleted) onProjectDeleted?.();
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

  const prodLabel = (data?.prod ?? [])
    .map((a) => `${a.name} (${a.versions.map((v) => `PROD v${v.version}`).join(", ")})`)
    .join(", ");

  return (
    <>
      <Dialog open={open} onOpenChange={(o) => !busy && setOpen(o)}>
        <DialogContent className="max-w-2xl" onClick={(e) => e.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>Delete project {name}</DialogTitle>
            <DialogDescription>
              Deleting is permanent. The project goes with every agent in it and every version they have deployed:
              each version stops running, and its API keys, triggers and conversation history go with it.
            </DialogDescription>
          </DialogHeader>

          {isLoading && <div className="py-6 text-sm text-muted-foreground">Checking what is in this project...</div>}
          {loadError && (
            <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{loadError}</div>
          )}

          {data && (
            <div className="max-h-[55vh] space-y-4 overflow-y-auto pr-1">
              {agents.length === 0 ? (
                <p className="text-sm">This project has no agents. Deleting it removes only the project.</p>
              ) : (
                <div className="space-y-2">
                  <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {agents.length} agent{agents.length > 1 ? "s" : ""} {stoppedBy ? "in this project" : "will be deleted"}
                  </div>
                  {agents.map((a) => (
                    <div key={a.id} className="rounded-md border px-3 py-2">
                      <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                        {a.name}
                        {a.versions.length ? a.versions.map(versionBadge) : (
                          <Badge variant="gray" size="sm">not deployed</Badge>
                        )}
                      </div>
                      {!a.may_delete ? (
                        <div className="text-xs text-error-foreground">{a.reason}</div>
                      ) : a.owner_name ? (
                        <div className="text-xs text-muted-foreground">Owner: {a.owner_name}</div>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}

              {stoppedBy && (
                <div className="rounded-md bg-error-background p-3 text-sm text-error-foreground">{stoppedBy}</div>
              )}

              {!stoppedBy && waits && (
                <div className="rounded-md bg-muted p-3 text-sm">
                  Agents in PROD ({prodLabel}) mean this needs approval: the whole deletion is sent to{" "}
                  {data.approver?.name ?? "the approver"}, and nothing is deleted until they approve.
                </div>
              )}

              {!stoppedBy && prodInvolved && (
                <div className="space-y-1">
                  <label className="text-sm font-medium" htmlFor="confirm-project-name">
                    PROD is involved: type <span className="font-mono">{name}</span> to confirm
                  </label>
                  <Input
                    id="confirm-project-name"
                    value={confirmName}
                    onChange={(e) => setConfirmName(e.target.value)}
                    autoComplete="off"
                  />
                </div>
              )}
              {!stoppedBy && waits && (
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
                data-testid="btn-delete-project"
              >
                Delete
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* "Are you sure?" -- the same small popup as the agent dialog, saying exactly what will happen. */}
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
            {waits ? (
              <p>
                This will send deleting the project {name} to {data?.approver?.name ?? "the approver"} for approval.
                Once they approve, the project and its {agents.length} agent{agents.length === 1 ? "" : "s"} are
                deleted permanently.
              </p>
            ) : (
              <p>
                This will permanently delete the project {name}
                {agents.length
                  ? ` and its ${agents.length} agent${agents.length > 1 ? "s" : ""} (${agents.map((a) => a.name).join(", ")}), with all their versions.`
                  : "."}
              </p>
            )}
            {!waits && <p>This can't be undone.</p>}
          </div>
          <DialogFooter>
            <Button variant="outline" className="mr-1" onClick={() => setConfirming(false)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="destructive" loading={busy} onClick={submit} data-testid="btn-confirm-delete-project">
              {waits ? "Send for approval" : "Delete"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
