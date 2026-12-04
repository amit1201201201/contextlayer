import { useContext, useState } from "react";
import { useSearchParams } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AuthContext } from "@/contexts/authContext";
import {
  apiError,
  type CodedAppSummary,
  useGetCodedApps,
  useGetUnassignedCodedApps,
  useMoveCodedApp,
} from "@/controllers/API/queries/coded-apps";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAlertStore from "@/stores/alertStore";
import { useFolderStore } from "@/stores/foldersStore";
import { useUtilityStore } from "@/stores/utilityStore";
import NewCodedAppDialog from "./new-app-dialog";
import ProjectTabs, { useProjectId } from "./project-tabs";

export function useCanDeploy() {
  const { permissions, role } = useContext(AuthContext);
  return role === "root" || !!permissions?.includes("deploy_coded_apps");
}

/** May ask for PROD, roll PROD back or take it down (`promote_coded_apps`, plan 4.1). */
export function useCanPromote() {
  const { permissions, role } = useContext(AuthContext);
  return role === "root" || !!permissions?.includes("promote_coded_apps");
}

export function CodedAppsOff() {
  return (
    <div className="flex h-full items-center justify-center p-8 text-center text-muted-foreground">
      Coded agents and apps are not switched on for this platform
      (CODED_APPS_ENABLED).
    </div>
  );
}

function AppCard({
  app,
  projectId,
  highlight,
}: {
  app: CodedAppSummary;
  projectId: string;
  highlight: boolean;
}) {
  const navigate = useCustomNavigate();
  const uat = app.environments.uat;
  const details = `/coded-apps/folder/${projectId}/app/${app.id}`;
  return (
    <div
      onClick={() => navigate(details)}
      data-testid={`app-card-${app.name}`}
      className={`flex cursor-pointer flex-col justify-between rounded-lg border bg-card p-4 transition-colors hover:border-[var(--button-primary)] ${
        highlight
          ? "border-[var(--button-primary)] ring-1 ring-[var(--button-primary)]"
          : ""
      }`}
    >
      <div>
        <div className="flex items-center gap-2 font-semibold">
          <ForwardedIconComponent
            name="Boxes"
            className="h-4 w-4 text-[var(--button-primary)]"
          />
          {app.name}
        </div>
        <p className="mt-1 line-clamp-2 min-h-10 text-sm text-muted-foreground">
          {app.description || "Coded app"}
        </p>
      </div>
      <div className="mt-3 flex items-center gap-4 text-xs">
        {uat ? (
          <span className="flex items-center gap-1.5">
            UAT <b>v{uat.version}</b>{" "}
            <span className="h-2 w-2 rounded-full bg-emerald-500" /> live
          </span>
        ) : (
          <span className="rounded-full bg-muted px-2 py-0.5 text-muted-foreground">
            Not deployed yet
          </span>
        )}
        <span className="text-muted-foreground">PROD –</span>
      </div>
      <div className="mt-3 flex items-center justify-between border-t pt-3 text-sm">
        {uat?.url ? (
          <a
            href={uat.url}
            target="_blank"
            rel="noreferrer"
            onClick={(e) => e.stopPropagation()}
            className="underline"
          >
            Open app ↗
          </a>
        ) : (
          <span />
        )}
        <span className="font-medium text-[var(--button-primary)]">
          {uat ? "Details →" : "Set up →"}
        </span>
      </div>
    </div>
  );
}

/** The one-time move (decision D12): apps created before every app had a project. */
function UnassignedBanner({
  projectId,
  projectName,
}: {
  projectId: string;
  projectName: string;
}) {
  const unassigned = useGetUnassignedCodedApps();
  const move = useMoveCodedApp();
  const { setErrorData, setSuccessData } = useAlertStore();
  const [moving, setMoving] = useState(false);
  const apps = unassigned.data ?? [];
  if (!apps.length) return null;

  const moveAll = async () => {
    setMoving(true);
    try {
      for (const app of apps)
        await move.mutateAsync({ appId: app.id, projectId });
      setSuccessData({
        title: `Moved ${apps.length} app${apps.length > 1 ? "s" : ""} into ${projectName}`,
      });
    } catch (e) {
      setErrorData({ title: "Could not move the apps", list: [apiError(e)] });
    } finally {
      setMoving(false);
    }
  };

  return (
    <div
      className="mb-4 flex items-center justify-between gap-4 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm dark:bg-amber-950/30"
      data-testid="unassigned-banner"
    >
      <span>
        {apps.length} app{apps.length > 1 ? "s aren't" : " isn't"} in a project
        yet: <b>{apps.map((a) => a.name).join(", ")}</b>. Every app now belongs
        to a project.
      </span>
      <Button
        size="sm"
        variant="outline"
        onClick={moveAll}
        loading={moving}
        data-testid="move-here"
      >
        Move to {projectName}
      </Button>
    </div>
  );
}

/** A project's "Coded Apps" tab: the counterpart of its agents list (decision D12, plan 3.4). */
export default function ProjectCodedAppsPage() {
  const enabled = useUtilityStore((s) => s.featureFlags?.coded_apps);
  const projectId = useProjectId();
  const projectName = useFolderStore(
    (s) => s.folders.find((f) => f.id === projectId)?.name ?? "",
  );
  const canDeploy = useCanDeploy();
  const [params] = useSearchParams();
  const [creating, setCreating] = useState(false);
  const [query, setQuery] = useState("");
  const apps = useGetCodedApps(projectId, {
    enabled: !!projectId && !!enabled,
  });

  if (!enabled) return <CodedAppsOff />;

  const q = query.trim().toLowerCase();
  const shown = (apps.data ?? []).filter(
    (a) => !q || `${a.name} ${a.description ?? ""}`.toLowerCase().includes(q),
  );

  return (
    <div className="flex h-full w-full flex-col overflow-y-auto p-4">
      <div className="pb-4 text-sm font-medium" data-testid="mainpage_title">
        {projectName}
      </div>
      <ProjectTabs active="coded-apps" />
      {canDeploy && (
        <UnassignedBanner projectId={projectId} projectName={projectName} />
      )}
      <div className="flex justify-between gap-2">
        <Input
          icon="Search"
          type="text"
          placeholder="Search coded apps..."
          className="w-full !text-mmd xl:w-5/12"
          inputClassName="!text-mmd"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        {canDeploy && (
          <Button
            size="iconMd"
            className="px-2.5 !text-mmd"
            onClick={() => setCreating(true)}
            data-testid="new-coded-app"
          >
            <ForwardedIconComponent name="Plus" className="h-4 w-4" />
            <span className="hidden whitespace-nowrap font-semibold md:inline">
              New Coded App
            </span>
          </Button>
        )}
      </div>

      {apps.isLoading && (
        <div className="mt-6 text-sm text-muted-foreground">Loading…</div>
      )}
      {apps.data && shown.length === 0 && (
        <div className="pt-24 text-center text-sm text-secondary-foreground">
          {q
            ? "No coded apps match your search."
            : "No coded apps in this project yet."}{" "}
          {!q && canDeploy && (
            <a
              onClick={() => setCreating(true)}
              className="cursor-pointer underline"
            >
              Create one
            </a>
          )}
        </div>
      )}
      <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
        {shown.map((app) => (
          <AppCard
            key={app.id}
            app={app}
            projectId={projectId}
            highlight={app.id === params.get("created")}
          />
        ))}
      </div>
      <NewCodedAppDialog
        open={creating}
        setOpen={setCreating}
        projectId={projectId}
      />
    </div>
  );
}
