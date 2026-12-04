import { useState } from "react";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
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
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import {
  apiError,
  type CodedAppSummary,
  useGetCodedAccess,
  useGetCodedApps,
  usePromoteCodedApp,
  useStartStopCodedApp,
} from "@/controllers/API/queries/coded-apps";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAlertStore from "@/stores/alertStore";
import { useFolderStore } from "@/stores/foldersStore";
import { AccessCard, LogsTab } from "./app-tabs";
import { ResourcesCard } from "./kill-switches";
import { useCanDeploy, useCanPromote } from "./index";

type Env = "uat" | "prod";

/** Send the version live in UAT to PROD: a request for approval, or -- for an admin, as for agents -- a direct
 * release. Used by the Agent Control Panel and the app's own page. */
export function PromoteDialog({
  appId,
  name,
  version,
  direct,
  onClose,
  onDone,
}: {
  appId: string;
  name: string;
  version?: number;
  direct?: boolean;
  onClose: () => void;
  onDone?: () => void;
}) {
  const uatAccess = useGetCodedAccess(appId, "uat");
  const promote = usePromoteCodedApp();
  const { setErrorData, setSuccessData } = useAlertStore();
  const [emails, setEmails] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const people =
    emails ?? (uatAccess.data ?? []).map((a) => a.email).join("\n");

  const send = () =>
    promote.mutate(
      {
        appId,
        version,
        justification: note,
        emails: people.split(/[\s,;]+/).filter(Boolean),
      },
      {
        onSuccess: (r) => {
          setSuccessData({
            title: r.direct
              ? `Deploying ${name} v${r.version} to PROD`
              : `Sent ${name} v${r.version} for PROD approval${r.approver ? ` to ${r.approver}` : ""}`,
          });
          onDone?.();
          onClose();
        },
        onError: (e) =>
          setErrorData({ title: direct ? "Not deployed" : "Not sent", list: [apiError(e)] }),
      },
    );

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>
            {direct ? "Deploy" : "Promote"} {name} v{version} to PROD
          </DialogTitle>
          <DialogDescription>
            {direct ? (
              <>
                PROD will run exactly the images UAT tested. As an admin you
                release it directly, as for agents: it starts deploying now.
              </>
            ) : (
              <>
                PROD will run exactly the images UAT tested. The department
                admin (the approver of agent promotions) decides in Review &amp;
                Approval; nothing changes in PROD until then.
              </>
            )}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="space-y-1">
            <Label htmlFor="prod-access">Who can open it in PROD</Label>
            <Textarea
              id="prod-access"
              rows={3}
              value={people}
              onChange={(e) => setEmails(e.target.value)}
              placeholder="name@company.com, one per line"
            />
            <p className="text-xs text-muted-foreground">
              Starts as the UAT list.{" "}
              {direct ? "Applied when it deploys." : "Changes apply once approved."}
            </p>
          </div>
          <div className="space-y-1">
            <Label htmlFor="prod-note">
              {direct ? "Note (kept in the activity log)" : "Note for the approver"}
            </Label>
            <Textarea
              id="prod-note"
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="What changed, and how it was tested in UAT"
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={send}
            loading={promote.isPending}
            data-testid="send-for-approval"
          >
            {direct ? "Deploy to PROD" : "Send for approval"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Coded apps in the Agent Control Panel: what runs in UAT or PROD, and the same row actions agents have. */
export default function CodedAppsControlPanel() {
  const [env, setEnv] = useState<Env>("uat");
  const [query, setQuery] = useState("");
  const [dialog, setDialog] = useState<{
    kind: "sharing" | "logs" | "promote" | "stop" | "start";
    app: CodedAppSummary;
  } | null>(null);
  const apps = useGetCodedApps(undefined, { refetchInterval: 30_000 });
  const startStop = useStartStopCodedApp();
  const folders = useFolderStore((s) => s.folders);
  const canDeploy = useCanDeploy();
  const canPromote = useCanPromote();
  const navigate = useCustomNavigate();
  const { setErrorData, setSuccessData } = useAlertStore();

  const q = query.trim().toLowerCase();
  const rows = (apps.data ?? []).filter(
    (a) => a.environments[env] && (!q || a.name.includes(q)),
  );
  const projectName = (id: string | null) =>
    folders.find((f) => f.id === id)?.name ?? "-";

  const toggle = (app: CodedAppSummary, action: "start" | "stop") =>
    startStop.mutate(
      { appId: app.id, env, action },
      {
        onSuccess: () => {
          setSuccessData({
            title: `${app.name} ${action === "stop" ? "stopped" : "started"} in ${env.toUpperCase()}`,
          });
          setDialog(null);
        },
        onError: (e) =>
          setErrorData({ title: `Could not ${action}`, list: [apiError(e)] }),
      },
    );

  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <div className="flex-shrink-0 border-b px-4 py-3 sm:px-6 md:px-8 md:py-4">
        <div className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <h1 className="text-lg font-semibold md:text-xl">
              Agent Control Panel
            </h1>
            <div className="inline-flex rounded-lg border border-border bg-muted/30 p-1">
              {(["uat", "prod"] as const).map((e) => (
                <button
                  key={e}
                  type="button"
                  data-testid={`coded-env-${e}`}
                  className={`rounded-md px-4 py-1.5 text-sm font-medium transition-colors ${
                    env === e
                      ? "bg-[var(--button-primary)] text-[var(--button-primary-foreground)] shadow-sm"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground"
                  }`}
                  onClick={() => setEnv(e)}
                >
                  {e.toUpperCase()}
                </button>
              ))}
            </div>
          </div>
          <input
            type="text"
            placeholder="Search coded apps..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="w-64 rounded-lg border bg-card px-3 py-2 text-sm"
          />
        </div>
      </div>

      <div className="flex-1 overflow-auto p-4 sm:px-6 md:px-8">
        <div className="rounded-lg border bg-card">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>App</TableHead>
                <TableHead>Project</TableHead>
                <TableHead>Version</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Deployed</TableHead>
                <TableHead>Sharing</TableHead>
                <TableHead>Logs</TableHead>
                {canDeploy && <TableHead>Start/Stop</TableHead>}
                {env === "uat" && canPromote && (
                  <TableHead>Move UAT to PROD</TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {apps.isLoading && (
                <TableRow>
                  <TableCell colSpan={9} className="text-muted-foreground">
                    Loading…
                  </TableCell>
                </TableRow>
              )}
              {apps.data && rows.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={9}
                    className="py-10 text-center text-muted-foreground"
                  >
                    {env === "uat"
                      ? "No coded apps run in UAT yet. Deploy one with helix deploy or from its project."
                      : "No coded apps run in PROD yet. Promote one from the UAT list."}
                  </TableCell>
                </TableRow>
              )}
              {rows.map((app) => {
                const live = app.environments[env]!;
                const pending = app.pending_promotion;
                return (
                  <TableRow key={app.id} data-testid={`cp-app-${app.name}`}>
                    <TableCell>
                      <button
                        type="button"
                        className="font-medium hover:underline"
                        onClick={() =>
                          app.project_id &&
                          navigate(
                            `/coded-apps/folder/${app.project_id}/app/${app.id}`,
                          )
                        }
                      >
                        {app.name}
                      </button>
                      <div className="line-clamp-1 text-xs text-muted-foreground">
                        {app.description || "Coded app"}
                      </div>
                    </TableCell>
                    <TableCell>{projectName(app.project_id)}</TableCell>
                    <TableCell>v{live.version}</TableCell>
                    <TableCell>
                      {live.paused ? (
                        <Badge variant="gray">Stopped</Badge>
                      ) : (
                        <Badge variant="emerald">Live</Badge>
                      )}
                      {live.url && !live.paused && (
                        <a
                          href={live.url}
                          target="_blank"
                          rel="noreferrer"
                          className="ml-2 text-xs underline"
                        >
                          Open ↗
                        </a>
                      )}
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {live.deployed_at?.slice(0, 16).replace("T", " ") ?? "-"}
                    </TableCell>
                    <TableCell>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setDialog({ kind: "sharing", app })}
                        aria-label="Sharing"
                      >
                        <ForwardedIconComponent
                          name="Share2"
                          className="h-4 w-4"
                        />
                      </Button>
                    </TableCell>
                    <TableCell>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setDialog({ kind: "logs", app })}
                        aria-label="Logs"
                      >
                        <ForwardedIconComponent
                          name="FileText"
                          className="h-4 w-4"
                        />
                      </Button>
                    </TableCell>
                    {canDeploy && (
                      <TableCell>
                        <Button
                          size="sm"
                          variant="outline"
                          data-testid={`cp-${live.paused ? "start" : "stop"}-${app.name}`}
                          onClick={() =>
                            setDialog({
                              kind: live.paused ? "start" : "stop",
                              app,
                            })
                          }
                        >
                          {live.paused ? "Start" : "Stop"}
                        </Button>
                      </TableCell>
                    )}
                    {env === "uat" && canPromote && (
                      <TableCell>
                        {pending ? (
                          <Button size="sm" variant="outline" disabled>
                            Pending (v{pending.version})
                          </Button>
                        ) : app.environments.prod?.version === live.version ? (
                          <span className="text-xs text-muted-foreground">
                            In PROD
                          </span>
                        ) : (
                          <Button
                            size="sm"
                            data-testid={`cp-promote-${app.name}`}
                            onClick={() => setDialog({ kind: "promote", app })}
                          >
                            Move
                          </Button>
                        )}
                      </TableCell>
                    )}
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
          <ResourcesCard />
        </div>
      </div>

      {dialog?.kind === "promote" && (
        <PromoteDialog
          appId={dialog.app.id}
          name={dialog.app.name}
          version={dialog.app.environments.uat?.version}
          direct={dialog.app.prod_direct}
          onClose={() => setDialog(null)}
        />
      )}
      {(dialog?.kind === "sharing" || dialog?.kind === "logs") && (
        <Dialog open onOpenChange={(o) => !o && setDialog(null)}>
          <DialogContent className="max-w-4xl">
            <DialogHeader>
              <DialogTitle>
                {dialog.app.name} ({env.toUpperCase()}):{" "}
                {dialog.kind === "sharing" ? "who can open it" : "logs"}
              </DialogTitle>
            </DialogHeader>
            {dialog.kind === "sharing" ? (
              <AccessCard appId={dialog.app.id} env={env} />
            ) : (
              <LogsTab appId={dialog.app.id} env={env} />
            )}
          </DialogContent>
        </Dialog>
      )}
      {(dialog?.kind === "stop" || dialog?.kind === "start") && (
        <Dialog open onOpenChange={(o) => !o && setDialog(null)}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle>
                {dialog.kind === "stop" ? "Stop" : "Start"} {dialog.app.name} in{" "}
                {env.toUpperCase()}?
              </DialogTitle>
              <DialogDescription>
                {dialog.kind === "stop"
                  ? "Everything the app runs here stops and its URL stops answering. The version, settings and URL are kept, so Start brings back exactly what ran."
                  : "Starts the same version, settings and URL that were stopped."}
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="outline" onClick={() => setDialog(null)}>
                Cancel
              </Button>
              <Button
                variant={dialog.kind === "stop" ? "destructive" : "default"}
                loading={startStop.isPending}
                data-testid="confirm-start-stop"
                onClick={() =>
                  toggle(dialog.app, dialog.kind as "start" | "stop")
                }
              >
                {dialog.kind === "stop" ? "Stop" : "Start"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}
