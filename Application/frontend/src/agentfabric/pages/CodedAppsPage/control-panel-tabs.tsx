import { lazy, type ReactNode, Suspense } from "react";
import { useSearchParams } from "react-router-dom";
import { useCodedAppsVisible } from "./project-tabs";

const CodedAppsControlPanel = lazy(() => import("./control-panel"));

/**
 * The Agent Control Panel with an "Agents | Coded Apps" inner tab (decision D12). The agents page
 * is rendered exactly as before; with coded apps off or hidden there is no tab at all.
 */
export default function ControlPanelTabs({ agents }: { agents: ReactNode }) {
  const visible = useCodedAppsVisible();
  const [params, setParams] = useSearchParams();
  if (!visible) return <>{agents}</>;
  const tab = params.get("tab") === "coded-apps" ? "coded-apps" : "agents";
  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <div
        className="flex flex-shrink-0 gap-6 border-b px-4 pt-3 sm:px-6 md:px-8"
        data-testid="control-panel-tabs"
      >
        {(
          [
            ["agents", "Agents"],
            ["coded-apps", "Coded Apps"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            data-testid={`cp-tab-${key}`}
            onClick={() =>
              setParams(key === "agents" ? {} : { tab: key }, { replace: true })
            }
            className={`-mb-px border-b-2 pb-2 text-sm font-medium transition-colors ${
              tab === key
                ? "border-[var(--button-primary)] text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">
        {tab === "agents" ? (
          agents
        ) : (
          <Suspense fallback={null}>
            <CodedAppsControlPanel />
          </Suspense>
        )}
      </div>
    </div>
  );
}
