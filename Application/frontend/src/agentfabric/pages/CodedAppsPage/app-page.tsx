import { useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ArrowLeft,
  BarChart3,
  Boxes,
  Check,
  Copy,
  FileText,
  GitBranch,
  History,
  LayoutDashboard,
  Settings,
} from "lucide-react";
import { useContext, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AuthContext } from "@/contexts/authContext";
import {
  apiError,
  type CodedApp,
  type CodedEnv,
  fetchDeployment,
  useDeleteCodedApp,
  useDeployCodedApp,
  useGetCodedApp,
  useGetCodedEnvironment,
  useRollbackCodedApp,
} from "@/controllers/API/queries/coded-apps";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAlertStore from "@/stores/alertStore";
import { useFolderStore } from "@/stores/foldersStore";
import { useUtilityStore } from "@/stores/utilityStore";
import {
  ActivityTab,
  LogsTab,
  SettingsTab,
  TracesTab,
  UsageTab,
} from "./app-tabs";
import { CodedAppsOff, useCanDeploy, useCanPromote } from "./index";
import { PromoteDialog } from "./control-panel";
import { QuotaCard, SuspendCard } from "./kill-switches";

const STATUS: Record<string, "emerald" | "destructive" | "secondary" | "gray"> =
  {
    running: "emerald",
    failed: "destructive",
    deploying: "secondary",
    superseded: "gray",
    paused: "gray",
    removed: "gray",
    expired: "gray",
  };

/** Commands for one step, with a Copy button. The `>` prompts are decoration: Copy takes only the commands. */
function Commands({ lines }: { lines: string[] }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="relative rounded-md border bg-muted/60">
      <pre className="overflow-x-auto p-3 pr-24 font-mono text-xs leading-6">
        {lines.map((line) => (
          <div key={line}>
            <span className="select-none text-muted-foreground">&gt; </span>
            {line}
          </div>
        ))}
      </pre>
      <Button
        size="sm"
        variant="outline"
        className="absolute right-2 top-2 h-7 gap-1 px-2 text-xs"
        onClick={() => {
          void navigator.clipboard.writeText(lines.join("\n"));
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }}
      >
        {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

/** A small either-or switch, styled like the DEV / UAT / PROD one. */
function Choice<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div className="flex flex-wrap items-center rounded-md border bg-muted/50 p-0.5">
      {options.map(([v, label]) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          className={`rounded px-2.5 py-1 text-xs font-medium ${
            value === v
              ? "bg-[var(--button-primary)] text-white shadow-sm"
              : "text-muted-foreground hover:bg-muted"
          }`}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function Step({
  n,
  title,
  aside,
  children,
}: {
  n: number;
  title: string;
  aside?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <li className="flex gap-3">
      <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-[var(--button-primary)] text-xs font-semibold text-white">
        {n}
      </span>
      <div className="min-w-0 flex-1 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-medium">{title}</div>
          {aside}
        </div>
        {children}
      </div>
    </li>
  );
}

type ProjectKind = "web-api" | "python-api" | "existing";

/** What a developer runs to get code onto this app, step by step. */
function GetStarted({ app, env }: { app: CodedApp; env: CodedEnv }) {
  const { userData } = useContext(AuthContext);
  const origin = window.location.origin;
  const email = userData?.email ?? "you@company.com";
  const [os, setOs] = useState<"windows" | "unix">(
    navigator.userAgent.includes("Windows") ? "windows" : "unix",
  );
  const [kind, setKind] = useState<ProjectKind>("web-api");
  const note = "text-xs text-muted-foreground";
  return (
    <div className="rounded-lg border bg-card p-5">
      <h3 className="text-sm font-semibold">Deploy from your terminal</h3>
      <p className={`mb-5 ${note}`}>
        Run these in a terminal{os === "windows" ? " (PowerShell)" : ""}.
        Step 1 is needed only once.
      </p>
      <ol className="space-y-6">
        <Step
          n={1}
          title="Install the SDK and sign in"
          aside={
            <Choice
              value={os}
              onChange={setOs}
              options={[
                ["windows", "Windows"],
                ["unix", "macOS / Linux"],
              ]}
            />
          }
        >
          <Commands
            lines={[
              "python -m venv .venv",
              os === "windows"
                ? ".venv\\Scripts\\activate"
                : "source .venv/bin/activate",
              `pip install agenthelix --index-url ${origin}/api/sdk/pypi/simple/`,
              `helix auth --url ${origin} --email ${email}`,
            ]}
          />
          <p className={note}>
            pip and helix ask for your Agent Helix email and password.
          </p>
        </Step>

        <Step
          n={2}
          title="Create the project"
          aside={
            <Choice
              value={kind}
              onChange={setKind}
              options={[
                ["web-api", "Web UI + Python API"],
                ["python-api", "Python API or agent"],
                ["existing", "Code I already have"],
              ]}
            />
          }
        >
          <Commands
            lines={
              kind === "existing"
                ? ["helix init"]
                : [`helix init ${app.name} --template ${kind}`, `cd ${app.name}`]
            }
          />
          <p className={note}>
            {kind === "existing" ? (
              <>
                Run it in your project's folder, then check that helix.yaml
                says <code>name: {app.name}</code>.
              </>
            ) : (
              <>
                Makes a <code>{app.name}</code> folder with a starter app you
                can change.
              </>
            )}
          </p>
        </Step>

        <Step n={3} title={`Deploy to ${env.toUpperCase()}`}>
          <Commands lines={[`helix deploy --env ${env}`]} />
          <p className={note}>
            To try it on your computer first, run <code>helix dev</code>.
          </p>
        </Step>

        <Step n={4} title="Share it">
          <p className={note}>
            The app's owner and whoever deploys it can open it. To let others
            in, add their Agent Helix email under{" "}
            <b>Settings → Who can sign in</b>.
          </p>
        </Step>
      </ol>
    </div>
  );
}

/** Follows one deploy: polls its status and streams its log lines until it finishes. */
function DeployProgress({
  appId,
  deploymentId,
  onClose,
}: {
  appId: string;
  deploymentId: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [lines, setLines] = useState<string[]>([]);
  const [state, setState] = useState<{
    status: string;
    url: string | null;
    detail: string | null;
  }>({ status: "deploying", url: null, detail: null });
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let after = 0;
    let stopped = false;
    const poll = async () => {
      while (!stopped) {
        try {
          const d = await fetchDeployment(appId, deploymentId, after);
          after = d.next;
          if (d.events.length) setLines((prev) => [...prev, ...d.events]);
          setState({ status: d.status, url: d.url, detail: d.detail });
          if (d.status !== "deploying") {
            queryClient.invalidateQueries({
              queryKey: ["useGetCodedApp", appId],
            });
            queryClient.invalidateQueries({
              queryKey: ["useGetCodedEnvironment", appId],
            });
            return;
          }
        } catch {
          // transient: keep polling
        }
        await new Promise((r) => setTimeout(r, 2000));
      }
    };
    poll();
    return () => {
      stopped = true;
    };
  }, [appId, deploymentId, queryClient]);

  // Braces matter: newer browsers return a Promise from scrollIntoView, and an effect must not return one.
  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [lines]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            Deploy{" "}
            <Badge variant={STATUS[state.status] ?? "secondary"}>
              {state.status}
            </Badge>
          </DialogTitle>
          <DialogDescription>
            Build in the registry, health-checked rollout, then the sign-in
            entry point. Closing this window does not stop the deploy.
          </DialogDescription>
        </DialogHeader>
        <div className="h-[55vh] overflow-auto rounded-md bg-black p-3 font-mono text-xs text-green-200">
          {lines.map((l, i) => (
            <div key={i} className="whitespace-pre-wrap">
              {l}
            </div>
          ))}
          {state.status === "deploying" && (
            <div className="animate-pulse">…</div>
          )}
          <div ref={bottom} />
        </div>
        {state.status === "running" && state.url && (
          <p className="text-sm">
            Live:{" "}
            <a
              className="underline"
              href={state.url}
              target="_blank"
              rel="noreferrer"
            >
              {state.url}
            </a>
          </p>
        )}
        {state.status === "failed" && (
          <p className="text-sm text-destructive">
            {state.detail} The version that was already running keeps serving.
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}

function OverviewTab({
  app,
  env,
  onDeployed,
}: {
  app: CodedApp;
  env: CodedEnv;
  onDeployed: (id: string) => void;
}) {
  const canDeploy = useCanDeploy();
  const setErrorData = useAlertStore((s) => s.setErrorData);
  const environment = useGetCodedEnvironment(app.id, env);
  const deploy = useDeployCodedApp(app.id);
  const latest = app.versions[0];
  const lastAttempt = app.deployments.find((d) => d.environment === env);
  const live = environment.data?.live;
  // DEV -> UAT -> PROD, as for agents: UAT takes what DEV runs; PROD is requested (admins: deployed) from UAT.
  const canPromote = useCanPromote();
  const queryClient = useQueryClient();
  const [promoting, setPromoting] = useState(false);
  const uatNow = app.deployments.find((d) => d.environment === "uat");
  const inUat = !!live && !!uatNow && uatNow.version === live.version && ["running", "deploying", "paused"].includes(uatNow.status);
  const prodNow = app.deployments.find((d) => d.environment === "prod" && d.status === "running");

  const fail = (title: string) => (error: unknown) =>
    setErrorData({ title, list: [apiError(error)] });
  const deployVersion = (version: number) =>
    deploy.mutate(
      { environment: env, version },
      { onSuccess: (d) => onDeployed(d.id), onError: fail("Deploy refused") },
    );
  return (
    <div className="space-y-6">
      <div className="grid gap-4 md:grid-cols-3">
        <div className="rounded-lg border bg-card p-4">
          <div className="text-xs uppercase text-muted-foreground">
            Live in {env.toUpperCase()}
          </div>
          {live ? (
            <>
              <div className="mt-1 flex items-center gap-2 text-2xl font-semibold">
                v{live.version}
                {live.paused && <Badge variant="gray">stopped</Badge>}
              </div>
              {environment.data?.url && (
                <a
                  href={environment.data.url}
                  target="_blank"
                  rel="noreferrer"
                  className="break-all text-sm underline"
                >
                  {environment.data.url}
                </a>
              )}
              <div className="mt-1 text-xs text-muted-foreground">
                {environment.data?.auth === "none"
                  ? "Public (no sign-in)"
                  : environment.data?.signin === "agenthelix"
                    ? "Agent Helix sign-in + access list"
                    : "Microsoft sign-in + access list"}
              </div>
            </>
          ) : (
            <div className="mt-1 text-sm text-muted-foreground">
              {environment.isLoading ? "Loading…" : "Nothing deployed yet"}
            </div>
          )}
        </div>
        <div className="rounded-lg border bg-card p-4">
          <div className="text-xs uppercase text-muted-foreground">
            Last deploy to {env.toUpperCase()}
          </div>
          {lastAttempt ? (
            <>
              <div className="mt-1 flex items-center gap-2">
                v{lastAttempt.version}{" "}
                <Badge variant={STATUS[lastAttempt.status] ?? "secondary"}>
                  {lastAttempt.status}
                </Badge>
              </div>
              {lastAttempt.status === "failed" && (
                <p className="mt-1 line-clamp-3 text-xs text-destructive">
                  {lastAttempt.detail}
                </p>
              )}
              {lastAttempt.status === "deploying" && (
                <Button
                  size="sm"
                  variant="outline"
                  className="mt-2"
                  onClick={() => onDeployed(lastAttempt.id)}
                >
                  Watch
                </Button>
              )}
            </>
          ) : (
            <div className="mt-1 text-sm text-muted-foreground">None</div>
          )}
        </div>
        <div className="rounded-lg border bg-card p-4">
          <div className="text-xs uppercase text-muted-foreground">
            Latest version
          </div>
          <div className="mt-1 text-2xl font-semibold">
            {latest ? `v${latest.number}` : "-"}
          </div>
          {env === "prod" ? (
            <p className="mt-2 text-xs text-muted-foreground">
              PROD runs only what UAT tested: use{" "}
              <b>{app.prod_direct ? "Deploy to PROD" : "Request PROD"}</b> on
              the UAT tab (or the Agent Control Panel, or{" "}
              <code>helix promote</code>).{" "}
              {app.prod_direct
                ? "As an admin you release it directly, as for agents."
                : "An approver decides in Review & Approval."}
            </p>
          ) : env === "uat" ? (
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {!live ? (
                <span>Move a version here from DEV.</span>
              ) : app.pending_promotion ? (
                <span>
                  v{app.pending_promotion.version} is waiting for PROD approval.
                </span>
              ) : prodNow?.version === live.version ? (
                <span>v{live.version} runs in PROD.</span>
              ) : (
                canPromote && (
                  <Button
                    size="sm"
                    onClick={() => setPromoting(true)}
                    data-testid="coded-request-prod"
                  >
                    {app.prod_direct ? "Deploy" : "Request"} v{live.version} to
                    PROD
                  </Button>
                )
              )}
            </div>
          ) : (
            canDeploy && (
              <div className="mt-2 flex flex-wrap gap-2">
                {latest && latest.number !== live?.version && (
                  <Button
                    size="sm"
                    onClick={() => deployVersion(latest.number)}
                    loading={deploy.isPending}
                  >
                    Deploy v{latest.number} to DEV
                  </Button>
                )}
                {live && !inUat && (
                  <Button
                    size="sm"
                    onClick={() =>
                      deploy.mutate(
                        { environment: "uat", version: live.version },
                        {
                          onSuccess: (d) => onDeployed(d.id),
                          onError: fail("Move refused"),
                        },
                      )
                    }
                    loading={deploy.isPending}
                    data-testid="coded-move-uat"
                  >
                    Move v{live.version} to UAT
                  </Button>
                )}
              </div>
            )
          )}
          {promoting && live && (
            <PromoteDialog
              appId={app.id}
              name={app.name}
              version={live.version}
              direct={app.prod_direct}
              onClose={() => setPromoting(false)}
              onDone={() =>
                queryClient.invalidateQueries({
                  queryKey: ["useGetCodedApp", app.id],
                })
              }
            />
          )}
        </div>
      </div>

      {live && (
        <div className="rounded-lg border bg-card">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Service</TableHead>
                <TableHead>Route</TableHead>
                <TableHead>State</TableHead>
                <TableHead>Replicas</TableHead>
                <TableHead>Size</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {environment.data?.services.map((s) => (
                <TableRow key={s.name}>
                  <TableCell className="font-medium">{s.name}</TableCell>
                  <TableCell>
                    {s.route ?? (
                      <span className="text-muted-foreground">private</span>
                    )}
                  </TableCell>
                  <TableCell>{s.state}</TableCell>
                  <TableCell>
                    {s.replicas}{" "}
                    <span className="text-xs text-muted-foreground">
                      ({s.min_replicas}-{s.max_replicas})
                    </span>
                  </TableCell>
                  <TableCell>{s.size}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      {(!latest || !live) && env === "dev" && (
        <GetStarted app={app} env={env} />
      )}
    </div>
  );
}

function VersionsTab({
  app,
  env,
  onDeployed,
}: {
  app: CodedApp;
  env: CodedEnv;
  onDeployed: (id: string) => void;
}) {
  const canDeploy = useCanDeploy();
  const canPromote = useCanPromote();
  const setErrorData = useAlertStore((s) => s.setErrorData);
  const deploy = useDeployCodedApp(app.id);
  const rollback = useRollbackCodedApp(app.id);
  // PROD only goes back to versions that ran there before (they were approved then).
  const ranInProd = new Set(
    app.deployments
      .filter((d) => d.environment === "prod" && d.status === "superseded")
      .map((d) => d.version),
  );
  const liveVersion = app.deployments.find(
    (d) =>
      d.environment === env &&
      (d.status === "running" || d.status === "paused"),
  )?.version;

  return (
    <div className="space-y-6">
      <div className="rounded-lg border bg-card">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Version</TableHead>
              <TableHead>Build</TableHead>
              <TableHead>Size</TableHead>
              <TableHead>SHA-256</TableHead>
              <TableHead>Uploaded</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {app.versions.map((v) => (
              <TableRow key={v.number}>
                <TableCell className="font-medium">
                  v{v.number}{" "}
                  {v.number === liveVersion && (
                    <Badge variant="emerald" className="ml-1">
                      live in {env.toUpperCase()}
                    </Badge>
                  )}
                </TableCell>
                <TableCell>{v.status}</TableCell>
                <TableCell>
                  {Math.max(1, Math.round(v.bytes / 1024))} KB
                </TableCell>
                <TableCell className="font-mono text-xs">
                  {v.sha256.slice(0, 12)}
                </TableCell>
                <TableCell className="text-muted-foreground">
                  {v.created_at.slice(0, 19).replace("T", " ")}
                </TableCell>
                <TableCell className="text-right">
                  {canDeploy && env !== "prod" && v.number !== liveVersion && (
                    <Button
                      size="sm"
                      variant="outline"
                      loading={
                        deploy.isPending &&
                        deploy.variables?.version === v.number
                      }
                      onClick={() =>
                        deploy.mutate(
                          { environment: env, version: v.number },
                          {
                            onSuccess: (d) => onDeployed(d.id),
                            onError: (e) =>
                              setErrorData({
                                title: "Deploy refused",
                                list: [apiError(e)],
                              }),
                          },
                        )
                      }
                    >
                      {liveVersion && v.number < liveVersion
                        ? "Roll back to"
                        : "Deploy"}{" "}
                      v{v.number}
                    </Button>
                  )}
                  {env === "prod" &&
                    canPromote &&
                    v.number !== liveVersion &&
                    ranInProd.has(v.number) && (
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid={`prod-rollback-v${v.number}`}
                        loading={
                          rollback.isPending &&
                          rollback.variables?.version === v.number
                        }
                        onClick={() =>
                          rollback.mutate(
                            { environment: "prod", version: v.number },
                            {
                              onSuccess: (d) => onDeployed(d.id),
                              onError: (e) =>
                                setErrorData({
                                  title: "Rollback refused",
                                  list: [apiError(e)],
                                }),
                            },
                          )
                        }
                      >
                        Roll back PROD to v{v.number}
                      </Button>
                    )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <div>
        <h3 className="mb-2 text-sm font-semibold">Deploy history</h3>
        <div className="rounded-lg border bg-card">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>Env</TableHead>
                <TableHead>Version</TableHead>
                <TableHead>Result</TableHead>
                <TableHead>Detail</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {app.deployments.map((d) => (
                <TableRow
                  key={d.id}
                  className="cursor-pointer"
                  onClick={() => d.status === "deploying" && onDeployed(d.id)}
                >
                  <TableCell className="text-muted-foreground">
                    {d.created_at.slice(0, 19).replace("T", " ")}
                  </TableCell>
                  <TableCell>{d.environment.toUpperCase()}</TableCell>
                  <TableCell>v{d.version}</TableCell>
                  <TableCell>
                    <Badge variant={STATUS[d.status] ?? "secondary"}>
                      {d.status}
                    </Badge>
                  </TableCell>
                  <TableCell
                    className="max-w-md truncate text-xs text-muted-foreground"
                    title={d.detail ?? ""}
                  >
                    {d.detail}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </div>
    </div>
  );
}

/** Remove the app from Azure everywhere; typing its name confirms (plan 4.2). */
function DeleteCard({ app, folderId }: { app: CodedApp; folderId: string }) {
  const canDeploy = useCanDeploy();
  const navigate = useCustomNavigate();
  const remove = useDeleteCodedApp();
  const { setErrorData, setSuccessData } = useAlertStore();
  const [typed, setTyped] = useState("");
  if (!canDeploy) return null;
  return (
    <div className="rounded-lg border border-destructive/40 bg-card p-4">
      <h3 className="text-sm font-semibold text-destructive">Delete app</h3>
      <p className="mb-3 text-xs text-muted-foreground">
        Removes {app.name} from Azure in every environment (UAT, DEV and PROD):
        its containers, identities, secrets, images and URLs. Its history stays
        in the audit trail. Type <b>{app.name}</b> to confirm.
      </p>
      <div className="flex gap-2">
        <input
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          placeholder={app.name}
          className="w-64 rounded-md border bg-background px-3 py-1.5 text-sm"
          data-testid="delete-confirm"
        />
        <Button
          variant="destructive"
          size="sm"
          disabled={typed !== app.name}
          loading={remove.isPending}
          data-testid="delete-app"
          onClick={() =>
            remove.mutate(
              { appId: app.id, confirm: typed },
              {
                onSuccess: (r) => {
                  setSuccessData({
                    title: `Deleted ${r.deleted} (${r.removed.length} things removed from Azure)`,
                  });
                  navigate(`/coded-apps/folder/${folderId}`);
                },
                onError: (e) =>
                  setErrorData({ title: "Not deleted", list: [apiError(e)] }),
              },
            )
          }
        >
          Delete
        </Button>
      </div>
    </div>
  );
}

/** Links from before 3.4 (`/coded-apps/<appId>`) open the app in its project. */
export function OldAppLink() {
  const { appId = "" } = useParams();
  const navigate = useCustomNavigate();
  const app = useGetCodedApp(appId);
  useEffect(() => {
    if (app.data) {
      navigate(
        app.data.project_id
          ? `/coded-apps/folder/${app.data.project_id}/app/${appId}`
          : "/agents",
        { replace: true },
      );
    } else if (app.error) {
      navigate("/agents", { replace: true });
    }
  }, [app.data, app.error, appId, navigate]);
  return <div className="p-8 text-muted-foreground">Opening…</div>;
}

export default function CodedAppPage() {
  const enabled = useUtilityStore((s) => s.featureFlags?.coded_apps);
  const { appId = "", folderId = "" } = useParams();
  const projectName = useFolderStore(
    (s) => s.folders.find((f) => f.id === folderId)?.name ?? "Project",
  );
  const navigate = useCustomNavigate();
  const [env, setEnv] = useState<CodedEnv>("dev"); // where an app starts: the setup steps live there
  const [tab, setTab] = useState("overview");
  const [watching, setWatching] = useState<string | null>(null);
  const app = useGetCodedApp(appId);

  if (!enabled) return <CodedAppsOff />;
  if (app.isLoading)
    return <div className="p-8 text-muted-foreground">Loading…</div>;
  if (!app.data)
    return (
      <div className="p-8 text-muted-foreground">
        {app.error ? apiError(app.error) : "No such app."}
      </div>
    );

  const tabs = [
    { value: "overview", label: "Overview", icon: LayoutDashboard },
    { value: "versions", label: "Versions", icon: History },
    { value: "logs", label: "Logs", icon: FileText },
    { value: "traces", label: "Traces", icon: GitBranch },
    { value: "usage", label: "AI usage", icon: BarChart3 },
    { value: "settings", label: "Settings", icon: Settings },
    { value: "activity", label: "Activity", icon: Activity },
  ];

  return (
    <div className="flex h-full w-full flex-col overflow-auto bg-background">
      <div className="border-b bg-card px-4 py-3 shadow-sm sm:px-6 md:px-8 md:py-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-center gap-3">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => navigate(`/coded-apps/folder/${folderId}`)}
              data-testid="back-to-project"
            >
              <ArrowLeft className="h-4 w-4" />
            </Button>
            <Boxes className="h-6 w-6 text-[var(--button-primary)]" />
            <div>
              <div
                className="text-xs text-muted-foreground"
                data-testid="breadcrumb"
              >
                <button
                  type="button"
                  className="hover:underline"
                  onClick={() => navigate(`/coded-apps/folder/${folderId}`)}
                >
                  {projectName}
                </button>{" "}
                › Coded Apps
              </div>
              <h1
                className="text-lg font-semibold md:text-xl"
                data-testid="coded-app-name"
              >
                {app.data.name}
                {app.data.status === "suspended" && (
                  <span className="ml-2 rounded bg-destructive/10 px-2 py-0.5 align-middle text-xs font-medium text-destructive"
                        data-testid="app-suspended">
                    Suspended
                  </span>
                )}
              </h1>
              <p className="text-sm text-muted-foreground">
                {app.data.description || "Coded agent / app"}
              </p>
            </div>
          </div>
          <div className="flex items-center rounded-lg border bg-muted/50 p-1">
            {(["dev", "uat", "prod"] as const).map((e) => (
              <button
                key={e}
                onClick={() => setEnv(e)}
                className={`rounded-md px-4 py-1.5 text-sm font-medium ${
                  env === e
                    ? "bg-[var(--button-primary)] text-white shadow-sm"
                    : "text-muted-foreground hover:bg-muted"
                }`}
              >
                {e.toUpperCase()}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="flex-1 p-4 sm:p-6">
        <Tabs value={tab} onValueChange={setTab} className="space-y-6">
          <TabsList className="rounded-lg border bg-card p-1 shadow-sm">
            {tabs.map((t) => (
              <TabsTrigger
                key={t.value}
                value={t.value}
                className="flex items-center gap-2 px-4"
              >
                <t.icon className="h-4 w-4" />
                {t.label}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value="overview">
            {tab === "overview" && (
              <OverviewTab
                app={app.data}
                env={env}
                onDeployed={setWatching}
              />
            )}
          </TabsContent>
          <TabsContent value="versions">
            {tab === "versions" && (
              <VersionsTab app={app.data} env={env} onDeployed={setWatching} />
            )}
          </TabsContent>
          <TabsContent value="logs">
            {tab === "logs" && <LogsTab appId={app.data.id} env={env} />}
          </TabsContent>
          <TabsContent value="traces">
            {tab === "traces" && <TracesTab appId={app.data.id} />}
          </TabsContent>
          <TabsContent value="usage">
            {tab === "usage" && <UsageTab appId={app.data.id} />}
          </TabsContent>
          <TabsContent value="settings">
            {tab === "settings" && (
              <div className="space-y-6">
                <SettingsTab appId={app.data.id} env={env} />
                <SuspendCard app={app.data} />
                <QuotaCard appId={app.data.id} />
                <DeleteCard app={app.data} folderId={folderId} />
              </div>
            )}
          </TabsContent>
          <TabsContent value="activity">
            {tab === "activity" && <ActivityTab appId={app.data.id} />}
          </TabsContent>
        </Tabs>
      </div>
      {watching && (
        <DeployProgress
          appId={app.data.id}
          deploymentId={watching}
          onClose={() => setWatching(null)}
        />
      )}
    </div>
  );
}
