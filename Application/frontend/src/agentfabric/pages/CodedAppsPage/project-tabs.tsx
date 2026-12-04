import { useContext } from "react";
import { useParams } from "react-router-dom";
import { AuthContext } from "@/contexts/authContext";
import { useGetCodedApps } from "@/controllers/API/queries/coded-apps";
import { useGetFolderQuery } from "@/controllers/API/queries/folders/use-get-folder";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useFolderStore } from "@/stores/foldersStore";
import { useUtilityStore } from "@/stores/utilityStore";

/** Coded apps are switched on, and this person may see them. */
export function useCodedAppsVisible() {
  const on = useUtilityStore((s) => s.featureFlags?.coded_apps);
  const { permissions, role } = useContext(AuthContext);
  return (
    !!on && (role === "root" || !!permissions?.includes("view_coded_apps"))
  );
}

/** The project in the URL, or the default one (same rule as the agents page). */
export function useProjectId() {
  const { folderId } = useParams();
  const myCollectionId = useFolderStore((s) => s.myCollectionId);
  return folderId ?? myCollectionId ?? "";
}

/** How many coded apps a project has; 0 when coded apps are off or hidden from this person. */
export function useProjectAppCount(projectId: string) {
  const visible = useCodedAppsVisible();
  const apps = useGetCodedApps(projectId, { enabled: visible && !!projectId });
  return visible ? (apps.data?.length ?? 0) : 0;
}

/**
 * "Agents | Coded Apps" on the line under the project name (decision D12). Renders nothing when
 * coded apps are off, so the agents page is exactly as before.
 */
export default function ProjectTabs({
  active,
  ownLine = true,
}: {
  active: "agents" | "coded-apps";
  ownLine?: boolean; // false where the page already draws the line under the tabs (the agents page)
}) {
  const visible = useCodedAppsVisible();
  const projectId = useProjectId();
  const navigate = useCustomNavigate();
  const agents = useGetFolderQuery(
    {
      id: projectId,
      page: 1,
      size: 1,
      is_component: false,
      is_agent: true,
      search: "",
    },
    { enabled: visible && !!projectId },
  );
  const apps = useProjectAppCount(projectId);
  if (!visible || !projectId) return null;

  const tabs = [
    {
      key: "agents",
      label: "Agents",
      count: agents.data?.agents?.total,
      to: `/agents/folder/${projectId}`,
    },
    {
      key: "coded-apps",
      label: "Coded Apps",
      count: apps,
      to: `/coded-apps/folder/${projectId}`,
    },
  ];
  return (
    <div
      className={`flex gap-6 ${ownLine ? "mb-4 border-b dark:border-border" : ""}`}
      data-testid="project-tabs"
    >
      {tabs.map((t) => (
        <button
          key={t.key}
          type="button"
          onClick={() => t.key !== active && navigate(t.to)}
          data-testid={`tab-${t.key}`}
          className={`-mb-px border-b-2 pb-2 text-sm font-medium transition-colors ${
            t.key === active
              ? "border-[var(--button-primary)] text-foreground"
              : "border-transparent text-muted-foreground hover:text-foreground"
          }`}
        >
          {t.label}
          {t.count !== undefined && (
            <span className="ml-1 text-muted-foreground">({t.count})</span>
          )}
        </button>
      ))}
    </div>
  );
}
