import { ErrorBoundary } from "react-error-boundary";
import { Outlet } from "react-router-dom";
import AlertDisplayArea from "@/alerts/displayArea";
import CrashErrorComponent from "@/components/common/crashErrorComponent";
import { setLastComponentStack } from "@/components/common/crashErrorComponent/lastCrash";
import { GenericErrorComponent } from "./components/GenericErrorComponent";
import { useHealthCheck } from "./hooks/use-health-check";

export function AppWrapperPage() {
  const { healthCheckTimeout, fetchingHealth, refetch } = useHealthCheck();

  return (
    <div className="flex h-full w-full flex-col">
      <ErrorBoundary
        onReset={() => {
          // any reset function
        }}
        // A CRASH THAT IS NOT LOGGED DID NOT HAPPEN, as far as anyone
        // debugging it later is concerned. Without this the boundary swallowed
        // the error into the fallback screen and nothing reached the console,
        // so "Sorry, we found an unexpected error!" was the entire record of a
        // failure -- no message, no stack, no component. React prints its own
        // warning in development only, which is exactly the environment where
        // it is least needed.
        onError={(error, info) => {
          // Stored before logging: the fallback renders immediately after this
          // and is the only place a person will actually look.
          setLastComponentStack(info?.componentStack);
          console.error(
            "[AgentFabric] render crashed:",
            error,
            info?.componentStack,
          );
        }}
        FallbackComponent={CrashErrorComponent}
      >
        <>
          <GenericErrorComponent
            healthCheckTimeout={healthCheckTimeout}
            fetching={fetchingHealth}
            retry={refetch}
          />
          <Outlet />
        </>
      </ErrorBoundary>
      <div className="app-div">
        <AlertDisplayArea />
      </div>
    </div>
  );
}
