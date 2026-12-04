import { lazy } from "react";
import {
  createBrowserRouter,
  createRoutesFromElements,
  Outlet,
  Route,
} from "react-router-dom";
import { ProtectedAdminRoute } from "./components/authorization/authAdminGuard";
import { ProtectedAccessControlRoute } from "./components/authorization/authAccessControlGuard";
import { ProtectedPermissionRoute } from "./components/authorization/permissionGuard";
import { ProtectedRoute } from "./components/authorization/authGuard";
import { ProtectedLoginRoute } from "./components/authorization/authLoginGuard";
import ContextWrapper from "./contexts";
import CustomDashboardWrapperPage from "./customization/components/custom-DashboardWrapperPage";
import { CustomNavigate } from "./customization/components/custom-navigate";
import { BASENAME } from "./customization/config-constants";
import {
  ENABLE_CUSTOM_PARAM,
  ENABLE_FILE_MANAGEMENT,
  ENABLE_KNOWLEDGE_BASES,
} from "./customization/feature-flags";
import { CustomRoutesStore } from "./customization/utils/custom-routes-store";
import { CustomRoutesStorePages } from "./customization/utils/custom-routes-store-pages";
import { AppAuthenticatedPage } from "./pages/AppAuthenticatedPage";
import { AppInitPage } from "./pages/AppInitPage";
import { AppWrapperPage } from "./pages/AppWrapperPage";
import ControlPanelTabs from "./pages/CodedAppsPage/control-panel-tabs";

import useAuthStore from "./stores/authStore";

function DefaultLandingRedirect() {
  const permissions = useAuthStore((state) => state.permissions);
  const role = useAuthStore((state) => state.role);

  if (String(role ?? "").toLowerCase() === "root") {
    return <CustomNavigate replace to="approval" />;
  }

  if (permissions.includes("view_dashboard")) {
    return <CustomNavigate replace to="dashboard-admin" />;
  }

  if (permissions.includes("view_projects_page")) {
    return <CustomNavigate replace to="agents" />;
  }

  if (permissions.includes("view_approval_page")) {
    return <CustomNavigate replace to="approval" />;
  }

  if (permissions.includes("view_published_agents")) {
    return <CustomNavigate replace to="agent-catalogue" />;
  }

  if (permissions.includes("view_models")) {
    return <CustomNavigate replace to="model-catalogue" />;
  }

  if (permissions.includes("view_control_panel")) {
    return <CustomNavigate replace to="workflows" />;
  }

  if (permissions.includes("view_hitl_approvals_page")) {
    return <CustomNavigate replace to="hitl-approvals" />;
  }

  return <CustomNavigate replace to="dashboard-admin" />;
}

// EVERY PAGE BEHIND THE ROUTER IS LAZY, AND THAT IS THE WHOLE POINT.
//
// These were static imports, so Rollup had to put all ~34 pages into the
// entry chunk: 13 MB, 3.5 MB gzipped, downloaded and parsed before the
// first pixel. Only one of them ever renders at a time. `vite build` has
// been printing the "chunks are larger than 500 kB" warning about exactly
// this.
//
// SAFE BECAUSE THE SUSPENSE BOUNDARY ALREADY EXISTS. App.tsx wraps the
// outlet in `<Suspense fallback={<LoadingPage />}>`, which is what the six
// pages below were already relying on -- this extends the same treatment to
// the rest rather than introducing a new mechanism.
//
// The guards, wrappers and `CustomNavigate` stay STATIC on purpose: they run
// on the way to a route, so lazy-loading them would put a spinner in front
// of the decision about which page to show.
const loadAgentBuilderPage = () => import("./pages/AgentBuilderPage");
const AgentBuilderPage = lazy(loadAgentBuilderPage);
const loadLoginPage = () => import("./pages/LoginPage");
const LoginPage = lazy(loadLoginPage);
const loadForgotPasswordPage = () => import("./pages/ForgotPasswordPage");
const ForgotPasswordPage = lazy(loadForgotPasswordPage);
const loadResetPasswordPage = () => import("./pages/ResetPasswordPage");
const ResetPasswordPage = lazy(loadResetPasswordPage);
const loadFilesPage = () => import("./pages/MainPage/pages/filesPage");
const FilesPage = lazy(loadFilesPage);
const loadHomePage = () => import("./pages/MainPage/pages/homePage");
const HomePage = lazy(loadHomePage);
const loadKnowledgePage = () => import("./pages/MainPage/pages/knowledgePage");
const KnowledgePage = lazy(loadKnowledgePage);
const loadCollectionPage = () => import("./pages/MainPage/pages/main-page");
const CollectionPage = lazy(loadCollectionPage);
const loadHelpSupportPage = () => import("./pages/SettingsPage/pages/HelpSupportPage");
const HelpSupportPage = lazy(loadHelpSupportPage);
const loadMCPServersPage = () => import("./pages/McpServersPage");
const MCPServersPage = lazy(loadMCPServersPage);
const loadPackagesPage = () => import("./pages/SettingsPage/pages/PackagesPage");
const PackagesPage = lazy(loadPackagesPage);
const loadViewPage = () => import("./pages/ViewPage");
const ViewPage = lazy(loadViewPage);
const loadApprovalPage = () => import("./pages/ApprovalPage");
const ApprovalPage = lazy(loadApprovalPage);
const loadApprovalPreviewPage = () => import("./pages/ApprovalPreviewPage");
const ApprovalPreviewPage = lazy(loadApprovalPreviewPage);
const loadModelCatalogue = () => import("./pages/ModelCatalogue");
const ModelCatalogue = lazy(loadModelCatalogue);
const loadComposerPage = () => import("./pages/ComposerPage");
const ComposerPage = lazy(loadComposerPage);
const loadCodedAppsPage = () => import("./pages/CodedAppsPage");
const CodedAppsPage = lazy(loadCodedAppsPage);
const loadCodedAppPage = () => import("./pages/CodedAppsPage/app-page");
const CodedAppPage = lazy(loadCodedAppPage);
const OldCodedAppLink = lazy(() =>
  loadCodedAppPage().then((m) => ({ default: m.OldAppLink })),
);
const loadAgentOrchestrator = () => import("./pages/OrchestratorChat");
const AgentOrchestrator = lazy(loadAgentOrchestrator);
const loadSharePointCallback = () => import("./pages/SharePointCallback");
const SharePointCallback = lazy(loadSharePointCallback);
const loadAgentCatalogueView = () => import("./pages/AgentCatalogue");
const AgentCatalogueView = lazy(loadAgentCatalogueView);
const loadAgentCataloguePreviewPage = () => import("./pages/AgentCataloguePreview");
const AgentCataloguePreviewPage = lazy(loadAgentCataloguePreviewPage);
const loadWorkflowsView = () => import("./pages/WorkflowPage");
const WorkflowsView = lazy(loadWorkflowsView);
const loadDashboard = () => import("./pages/DashboardPage");
const Dashboard = lazy(loadDashboard);
const loadDashboardAdmin = () => import("./pages/DashboardPage");
const DashboardAdmin = lazy(loadDashboardAdmin);
const loadObservabilityDashboard = () => import("./pages/ObservabilityPage");
const ObservabilityDashboard = lazy(loadObservabilityDashboard);
const loadEvaluationPage = () => import("./pages/EvaluationPage");
const EvaluationPage = lazy(loadEvaluationPage);
const loadGuardrailsView = () => import("./pages/GuardrailsCatalogue");
const GuardrailsView = lazy(loadGuardrailsView);
const loadVectorDBView = () => import("./pages/VectorDbPage");
const VectorDBView = lazy(loadVectorDBView);
const loadConnectorsCatalogueView = () => import("./pages/ConnectorsCatalogue");
const ConnectorsCatalogueView = lazy(loadConnectorsCatalogueView);
const loadHITLApprovalsPage = () => import("./pages/HITLApprovalsPage");
const HITLApprovalsPage = lazy(loadHITLApprovalsPage);

const loadAdminPage = () => import("./pages/AdminPage");
const AdminPage = lazy(loadAdminPage);
const loadAccessControlPage = () => import("./pages/AccessControlPage");
const AccessControlPage = lazy(loadAccessControlPage);
const loadCostLimitsPage = () => import("./pages/CostLimitsPage");
const CostLimitsPage = lazy(loadCostLimitsPage);
const loadLoginAdminPage = () => import("./pages/AdminPage/LoginPage");
const LoginAdminPage = lazy(loadLoginAdminPage);
const loadDeleteAccountPage = () => import("./pages/DeleteAccountPage");
const DeleteAccountPage = lazy(loadDeleteAccountPage);
const loadPlaygroundPage = () => import("./pages/Playground");
const PlaygroundPage = lazy(loadPlaygroundPage);

// WARM EVERY ROUTE CHUNK ONCE THE APP IS IDLE.
//
// Lazy routes cut the first load from 3.7 MB to 1.8 MB gzipped, and bought
// that with a Suspense fallback on the FIRST visit to each page -- which
// reads as the whole page blinking when you click along the navigation. It
// looks like a full reload and it did not happen before the split.
//
// So: keep the small first paint, then fetch the rest in the background
// while nobody is waiting. React.lazy caches a resolved component, so once a
// chunk has arrived the next render is synchronous and no fallback is shown.
// The navigation is instant again and the first pixel is still early.
//
// requestIdleCallback so this never competes with the page the person is
// actually looking at; the setTimeout is for Safari, which does not have it.
// Failures are swallowed on purpose -- this is a prefetch, and a chunk that
// misses here will simply be fetched again when the route is opened.
const ROUTE_CHUNKS = [
  loadAgentBuilderPage,
  loadLoginPage,
  loadForgotPasswordPage,
  loadResetPasswordPage,
  loadFilesPage,
  loadHomePage,
  loadKnowledgePage,
  loadCollectionPage,
  loadHelpSupportPage,
  loadMCPServersPage,
  loadPackagesPage,
  loadViewPage,
  loadApprovalPage,
  loadApprovalPreviewPage,
  loadModelCatalogue,
  loadComposerPage,
  loadCodedAppsPage,
  loadCodedAppPage,
  loadAgentOrchestrator,
  loadSharePointCallback,
  loadAgentCatalogueView,
  loadAgentCataloguePreviewPage,
  loadWorkflowsView,
  loadDashboard,
  loadDashboardAdmin,
  loadObservabilityDashboard,
  loadEvaluationPage,
  loadGuardrailsView,
  loadVectorDBView,
  loadConnectorsCatalogueView,
  loadHITLApprovalsPage,
  loadAdminPage,
  loadAccessControlPage,
  loadCostLimitsPage,
  loadLoginAdminPage,
  loadDeleteAccountPage,
  loadPlaygroundPage,
];

if (typeof window !== "undefined") {
  const warmRouteChunks = () => {
    for (const load of ROUTE_CHUNKS) {
      try {
        void load().catch(() => {});
      } catch {
        /* a prefetch must never break the app */
      }
    }
  };
  const idle = (window as any).requestIdleCallback;
  if (typeof idle === "function") idle(warmRouteChunks, { timeout: 3000 });
  else window.setTimeout(warmRouteChunks, 1500);
}



const router = createBrowserRouter(
  createRoutesFromElements([
    <Route path="/sharepoint-callback" element={<SharePointCallback />} />,
    <Route path="/playground/:id/">
      <Route
        path=""
        element={
          <ContextWrapper key={1}>

              <PlaygroundPage />

          </ContextWrapper>
        }
      />
    </Route>,
    <Route
      path={ENABLE_CUSTOM_PARAM ? "/:customParam?" : "/"}
      element={
        <ContextWrapper key={2}>
          <Outlet />
        </ContextWrapper>
      }
    >
      <Route path="" element={<AppInitPage />}>
        <Route path="" element={<AppWrapperPage />}>
          <Route
            path=""
            element={
              <ProtectedRoute>
                <Outlet />
              </ProtectedRoute>
            }
          >
            <Route path="" element={<AppAuthenticatedPage />}>
                <Route path="" element={<CustomDashboardWrapperPage />}>
                <Route path="" element={<CollectionPage />}>
                  <Route index element={<DefaultLandingRedirect />} />
                  <Route
                    path="help-support"
                    element={
                      <ProtectedPermissionRoute permission="view_help_support_page">
                        <HelpSupportPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="approval"
                    element={
                      <ProtectedPermissionRoute permission="view_approval_page">
                        <ApprovalPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="hitl-approvals"
                    element={
                      <ProtectedPermissionRoute permission="view_hitl_approvals_page">
                        <HITLApprovalsPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="model-catalogue"
                    element={
                      <ProtectedPermissionRoute permission="view_models">
                        <ModelCatalogue />
                      </ProtectedPermissionRoute>
                    }
                  />
                  {/* Gated on `view_projects_page`, the SAME permission as the
                      agents pages below -- not `view_agents_page`, which is a
                      different right that a Department Admin does not
                      necessarily hold. The Composer's entry point sits on the
                      agents page, so anyone who can reach the button must be
                      able to reach the page it opens; two different
                      permissions guarantees the Access Denied this replaces. */}
                  {/* Coded agents & apps live inside projects (decision D12): a project's "Coded Apps"
                      tab and each app under it. The pages say so when CODED_APPS_ENABLED is off. */}
                  <Route
                    path="coded-apps/folder/:folderId"
                    element={
                      <ProtectedPermissionRoute permission="view_coded_apps">
                        <CodedAppsPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="coded-apps/folder/:folderId/app/:appId"
                    element={
                      <ProtectedPermissionRoute permission="view_coded_apps">
                        <CodedAppPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  {/* Addresses from before 3.4 */}
                  <Route path="coded-apps" element={<CustomNavigate replace to="/agents" />} />
                  <Route
                    path="coded-apps/:appId"
                    element={
                      <ProtectedPermissionRoute permission="view_coded_apps">
                        <OldCodedAppLink />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="composer"
                    element={
                      <ProtectedPermissionRoute permission="view_projects_page">
                        <ComposerPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="orchestrator-chat"
                    element={
                      <ProtectedPermissionRoute permission="view_orchastration_page">
                        <AgentOrchestrator />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="guardrails"
                    element={
                      <ProtectedPermissionRoute permission="view_guardrail_page">
                        <GuardrailsView />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="vector-db"
                    element={
                      <ProtectedPermissionRoute permission="view_vectordb_page">
                        <VectorDBView />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="connectors"
                    element={
                      <ProtectedPermissionRoute permission="view_connector_page">
                        <ConnectorsCatalogueView />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="mcp-servers"
                    element={
                      <ProtectedPermissionRoute permission="view_mcp_page">
                        <MCPServersPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="dashboard-admin"
                    element={
                      <ProtectedPermissionRoute permission="view_dashboard">
                        <DashboardAdmin />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="packages"
                    element={
                      <ProtectedPermissionRoute permission="view_packages_page">
                        <PackagesPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  
                  <Route
                    path="agent-catalogue"
                    element={
                      <ProtectedPermissionRoute permission="view_published_agents">
                        <AgentCatalogueView />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="agent-catalogue/:registryId/view"
                    element={
                      <ProtectedPermissionRoute permission="view_published_agents">
                        <AgentCataloguePreviewPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="observability-dashboard"
                    element={
                      <ProtectedPermissionRoute permission="view_observability_page">
                        <ObservabilityDashboard />
                      </ProtectedPermissionRoute>
                    }
                  />

                  <Route
                    path="workflows"
                    element={
                      <ProtectedPermissionRoute permission="view_control_panel">
                        <ControlPanelTabs agents={<WorkflowsView />} />
                      </ProtectedPermissionRoute>
                    }
                  />
                  <Route
                    path="evaluation"
                    element={
                      <ProtectedPermissionRoute permission="view_evaluation_page">
                        <EvaluationPage />
                      </ProtectedPermissionRoute>
                    }
                  />
                  {ENABLE_FILE_MANAGEMENT && (
                    <Route path="assets">
                      <Route
                        index
                        element={<CustomNavigate replace to="files" />}
                      />
                      <Route
                        path="files"
                        element={
                          
                            <FilesPage />
                          
                        }
                      />
                      
                        <Route
                          path="knowledge-bases"
                          element={
                            <ProtectedPermissionRoute permission="view_knowledge_base">
                              <KnowledgePage />
                            </ProtectedPermissionRoute>
                          }
                        />
                      
                    </Route>
                  )}
                  <Route
                    path="agents/"
                    element={
                      <ProtectedPermissionRoute permission="view_projects_page">
                        <Outlet />
                      </ProtectedPermissionRoute>
                    }
                  >
                    <Route index element={<CollectionPage />} />
                    <Route
                      path="folder/:folderId"
                      element={<HomePage type="agents" />}
                    />
                  </Route>
                  <Route
                    path="components/"
                    element={
                      <ProtectedPermissionRoute permission="view_projects_page">
                        <HomePage key="components" type="components" />
                      </ProtectedPermissionRoute>
                    }
                  >
                    <Route
                      path="folder/:folderId"
                      element={<HomePage key="components" type="components" />}
                    />
                  </Route>
                  <Route
                    path="all/"
                    element={
                      <ProtectedPermissionRoute permission="view_projects_page">
                        <HomePage key="agents" type="agents" />
                      </ProtectedPermissionRoute>
                    }
                  >
                    <Route
                      path="folder/:folderId"
                      element={<HomePage key="agents" type="agents" />}
                    />
                  </Route>
                  <Route
                    path="mcp/"
                    element={
                      <ProtectedPermissionRoute permission="view_projects_page">
                        <HomePage key="mcp" type="mcp" />
                      </ProtectedPermissionRoute>
                    }
                  >
                    <Route
                      path="folder/:folderId"
                      element={<HomePage key="mcp" type="mcp" />}
                    />
                  </Route>
                </Route>
                <Route
                  path="settings/*"
                  element={<CustomNavigate replace to="/" />}
                />
                {CustomRoutesStorePages()}
                <Route path="account">
                  <Route path="delete" element={<DeleteAccountPage />}></Route>
                </Route>
                <Route
                  path="admin"
                  element={
                    <ProtectedAdminRoute>
                      <AdminPage />
                    </ProtectedAdminRoute>
                  }
                />
                <Route
                  path="cost-limits"
                  element={<CostLimitsPage />}
                />
                <Route
                  path="access-control"
                  element={
                    <ProtectedAccessControlRoute>
                      <AccessControlPage />
                    </ProtectedAccessControlRoute>
                  }
                />
              </Route>
              <Route path="approval/:agentId/review" element={<CustomDashboardWrapperPage />}>
                <Route
                  path=""
                  element={
                    <ProtectedPermissionRoute permission="view_approval_page">
                      <ApprovalPreviewPage />
                    </ProtectedPermissionRoute>
                  }
                />
              </Route>
              <Route path="agent/:id/">
                <Route path="" element={<CustomDashboardWrapperPage />}>
                  <Route
                    path="folder/:folderId/"
                    element={<AgentBuilderPage />}
                  />
                  <Route
                    path="view"
                    element={<AgentBuilderPage view={true} />}
                  />
                  <Route
                    path=""
                    element={<AgentBuilderPage />}
                  />
                </Route>
              </Route>
            </Route>
          </Route>
          <Route path="forgot-password" element={<ForgotPasswordPage />} />
          <Route path="reset-password" element={<ResetPasswordPage />} />
          <Route
            path="login"
            element={
              <ProtectedLoginRoute>
                <LoginPage />
              </ProtectedLoginRoute>
            }
          />

          
          <Route
            path="login/admin"
            element={
              <ProtectedLoginRoute>
                <LoginAdminPage />
              </ProtectedLoginRoute>
            }
          />
        </Route>
      </Route>
      <Route path="*" element={<CustomNavigate replace to="/" />} />
    </Route>,
  ]),
  {
    basename: BASENAME || undefined,
    // THIS is what stops a route change from blanking the page, and the idle
    // prefetch above is only insurance.
    //
    // By default React Router applies a navigation as an urgent state update.
    // React must then render the new route immediately, the lazy component is
    // not ready, and the nearest Suspense boundary swaps in its fallback --
    // which here is a FULL-PAGE loader, so the whole application disappears and
    // comes back. That is the blink, and it looks like a reload because
    // visually it is one.
    //
    // `v7_startTransition` wraps the navigation in `startTransition`, and React
    // treats a suspension inside a transition differently: it KEEPS THE CURRENT
    // PAGE ON SCREEN until the new one is ready, and never shows the fallback.
    // The route change becomes invisible instead of jarring, whether the chunk
    // takes 5 ms from cache or 2 s on a bad connection.
    //
    // Prefetch alone could not promise this. `requestIdleCallback` may fire
    // late on a busy page, or a prefetch may fail, and then the first click on
    // that route blinks exactly as before -- the fix would hold only when it
    // was not needed.
    //
    // It is React Router's own opt-in for behaviour that becomes the default in
    // v7. The console has been printing "React Router will begin wrapping state
    // updates in React.startTransition in v7" on every load, which is this flag
    // asking to be turned on; that warning goes too.
    future: { v7_startTransition: true },
  },
);

export default router;
