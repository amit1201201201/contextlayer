import { useContext, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";
import { ForwardedIconComponent } from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import InputListComponent from "@/components/core/parameterRenderComponent/components/inputListComponent";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { MAX_MCP_SERVER_NAME_LENGTH } from "@/constants/constants";
import { AuthContext } from "@/contexts/authContext";
import useAlertStore from "@/stores/alertStore";
import { api } from "@/controllers/API/api";
import { useNameAvailability } from "@/controllers/API/queries/common/use-name-availability";
import { useAddMCPServer } from "@/controllers/API/queries/mcp/use-add-mcp-server";
import { usePatchMCPServer } from "@/controllers/API/queries/mcp/use-patch-mcp-server";
import { useRequestMCPServer } from "@/controllers/API/queries/mcp/use-request-mcp-server";
import { useTestMCPConnection } from "@/controllers/API/queries/mcp/use-test-mcp-connection";
import { useRegisterContextProduct } from "@/controllers/API/queries/mcp/use-register-context-product";
import {
  type ContextProductOption,
  useListContextProducts,
} from "@/controllers/API/queries/mcp/use-list-context-products";
import { useTestContextProduct } from "@/controllers/API/queries/mcp/use-test-context-product";
import { useAnalyzeMCPRisk } from "@/controllers/API/queries/mcp/use-analyze-mcp-risk";
import RiskAssessmentPanel from "@/components/RiskAssessmentPanel";
import HighRiskConfirmDialog from "@/components/HighRiskConfirmDialog";
import BaseModal from "@/modals/baseModal";
import IOKeyPairInput from "@/modals/IOModal/components/IOFieldView/components/key-pair-input";
import type {
  McpRegistryType,
  McpRegistryCreateRequest,
  McpTestConnectionRequest,
  McpTransportMode,
  McpRiskAnalysisResponse,
  McpRiskAnalyzeRequest,
  McpRiskFinding,
  McpTestConnectionResponse,
} from "@/types/mcp";
import type { MCPServerType } from "@/types/mcp";
import { extractMcpServersFromJson } from "@/utils/mcpUtils";
import { cn } from "@/utils/utils";

type VisibilityOptions = {
  organizations: { id: string; name: string }[];
  departments: { id: string; name: string; org_id: string }[];
};

/**
 * The two URL transports, and which one a tab means.
 *
 * They share every field — a name, a URL, headers, env — and differ only in the
 * wire protocol, which cannot be told from the URL. `streamable_http` is the one
 * MCP standardised on in 2025: a single endpoint answering POST/GET/DELETE with
 * the session in an `Mcp-Session-Id` header. `sse` is the 2024 two-endpoint
 * transport, kept because servers in the field still speak only that.
 *
 * Registering a Streamable HTTP server as `sse` does not degrade — it fails to
 * connect, which is why this is a choice the person makes rather than something
 * inferred from the address.
 */
type McpTransportTab = "CONTEXT" | "HTTP" | "SSE" | "STDIO" | "JSON";

const isUrlType = (t: string) => t === "HTTP" || t === "SSE";

const urlMode = (t: string): McpTransportMode =>
  t === "SSE" ? "sse" : "streamable_http";

/** An existing row reopens on the tab it was registered with. */
const MODE_TO_TYPE: Record<string, McpTransportTab> = {
  stdio: "STDIO",
  sse: "SSE",
  streamable_http: "HTTP",
};

export default function AddMcpServerModal({
  children,
  initialData,
  requestMode = false,
  open: myOpen,
  setOpen: mySetOpen,
  onSuccess,
}: {
  children?: JSX.Element;
  initialData?: McpRegistryType;
  requestMode?: boolean;
  open?: boolean;
  setOpen?: (a: boolean | ((o?: boolean) => boolean)) => void;
  onSuccess?: (server: string) => void;
}): JSX.Element {
  const [open, setOpen] =
    mySetOpen !== undefined && myOpen !== undefined
      ? [myOpen, mySetOpen]
      : useState(false);
  const { role } = useContext(AuthContext);
  const normalizedRole = String(role || "").toLowerCase();
  const canMultiDept = normalizedRole === "super_admin" || normalizedRole === "root";
  const isEditMode = !!initialData;

  const [type, setType] = useState(
    initialData ? MODE_TO_TYPE[initialData.mode] ?? "SSE" : "HTTP",
  );
  const [deploymentEnvSelection, setDeploymentEnvSelection] = useState<"uat" | "prod" | "both">(
    (() => {
      const normalized = String(initialData?.deployment_env || "DEV").toLowerCase();
      if (normalized === "uat" || normalized === "prod") return normalized as "uat" | "prod";
      return "uat";
    })(),
  );
  const [error, setError] = useState<string | null>(null);
  const addMutation = useAddMCPServer();
  const patchMutation = usePatchMCPServer();
  const requestMutation = useRequestMCPServer();
  const testMutation = useTestMCPConnection();
  const analyzeRiskMutation = useAnalyzeMCPRisk();
  const [riskAnalysis, setRiskAnalysis] = useState<McpRiskAnalysisResponse | null>(null);
  const [pendingRiskAction, setPendingRiskAction] = useState<
    null | { kind: "test" | "submit"; findings: McpRiskFinding[] }
  >(null);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);

  const isPending =
    addMutation.isPending || patchMutation.isPending || requestMutation.isPending;
  // SUBMITTING COVERS THE WHOLE ACT, and `isPending` does not.
  //
  // `submitFormInner` runs an implicit connection test before it writes
  // anything -- `requiresTest` is true for every non-edit, non-request,
  // non-JSON registration -- and that test is the slow half. While it ran,
  // `addMutation.isPending` was still false, so the Register button showed no
  // spinner, kept its label and stayed clickable: the modal simply sat there
  // for several seconds looking frozen, and a second click started a second
  // registration. Reported as "it shows nothing and it looks stuck".
  //
  // A state flag rather than `testMutation.isPending`, because that mutation is
  // ALSO what the Test Connection button drives -- reusing it would make
  // Register announce "Registering…" while somebody was only testing.
  const [submitting, setSubmitting] = useState(false);
  const busy = isPending || submitting;
  const [testResult, setTestResult] =
    useState<McpTestConnectionResponse | null>(null);
  const [testPayloadKey, setTestPayloadKey] = useState<string | null>(null);

  const [stdioName, setStdioName] = useState(initialData?.server_name || "");
  const [stdioCommand, setStdioCommand] = useState(initialData?.command || "");
  const [stdioArgs, setStdioArgs] = useState<string[]>(initialData?.args || [""]);
  const [stdioEnv, setStdioEnv] = useState<any>([]);
  const [stdioDescription, setStdioDescription] = useState(initialData?.description || "");

  const [sseName, setSseName] = useState(initialData?.server_name || "");
  const [sseUrl, setSseUrl] = useState(initialData?.url || "");
  const [sseEnv, setSseEnv] = useState<any>([]);
  const [sseHeaders, setSseHeaders] = useState<any>([]);
  const [sseDescription, setSseDescription] = useState(initialData?.description || "");
  const [cpName, setCpName] = useState("");
  // Until the operator types their own, this mirrors the name the server would
  // derive. What they see is then exactly what gets registered -- and the name
  // availability check can finally run for a Context Product, which it never
  // did because `activeNameInput` returned "" for this transport.
  const [cpNameEdited, setCpNameEdited] = useState(false);
  const [cpNameError, setCpNameError] = useState<string | null>(null);
  const activeNameInput =
    type === "STDIO" ? stdioName
      : isUrlType(type) ? sseName
        : type === "CONTEXT" ? cpName
          : "";
  const normalizedActiveName = activeNameInput.trim().slice(0, MAX_MCP_SERVER_NAME_LENGTH);
  const nameAvailability = useNameAvailability({
    entity: "mcp",
    name: normalizedActiveName,
    exclude_id: initialData?.id ?? null,
    enabled: open && type !== "JSON" && activeNameInput.trim().length > 0,
  });
  const isNameTaken = nameAvailability.isNameTaken;

  // ONE ANSWER TO "IS THIS NAME TAKEN", wherever it came from: the availability
  // check before Register, or the server's 409 after it. Must sit below
  // `nameAvailability` -- reading it above is a temporal dead zone, not a
  // hoisted `undefined`.
  const cpNameConflict =
    cpNameError ??
    (type === "CONTEXT" &&
    cpName.trim().length > 0 &&
    !nameAvailability.isFetching &&
    isNameTaken
      ? (nameAvailability.reason ?? "Name is already taken.")
      : null);

  const [jsonInput, setJsonInput] = useState("");

  // WHICH SUB-PRODUCT may consume this server.
  //
  // Both products read one MCP catalogue now, so registering a server and
  // offering it to a product stopped being one act. Defaults to Agent Fabric
  // alone: a server reachable from this product's network is not automatically
  // reachable from Helix's, and a row claiming otherwise fails at somebody
  // else's first tool call.
  //
  // Absent on an existing row means EVERY product -- those predate the column
  // and were written when there was one product that could consume them, so
  // reading them as "neither" would report every existing server as available
  // nowhere.
  // READ-ONLY NOW. The picker that set these is gone; they still decide what
  // `buildProducts()` sends, so an edit preserves the server's existing
  // products and a new one defaults to the product it is registered from.
  const [inAgentFabric] = useState(
    !(initialData as any)?.products ||
      (initialData as any).products.includes("agentfabric"),
  );
  const [inHelix] = useState(
    !!(initialData as any)?.products &&
      (initialData as any).products.includes("helix"),
  );

  // A Context Product needs four facts and derives the rest. Kept in their own
  // state rather than reusing the SSE fields: the URL is computed by the
  // service from the product id, and a form that let somebody type a URL here
  // would be inviting them to get it wrong.
  // Blank, not a production hostname. A prefilled default is the value most
  // people submit, and this form's whole job is to reach the deployment they
  // are actually running -- which for everybody outside production is not that
  // host. The placeholder still shows the shape.
  const [cpGateway, setCpGateway] = useState("");
  const [cpProductId, setCpProductId] = useState("");
  const [cpClientId, setCpClientId] = useState("");
  const [cpSecret, setCpSecret] = useState("");
  const [cpProducts, setCpProducts] = useState<ContextProductOption[] | null>(null);
  const [cpLookupError, setCpLookupError] = useState<string | null>(null);
  const listContextProducts = useListContextProducts();
  const testContextProduct = useTestContextProduct();

  const cpCredentialsReady =
    cpClientId.trim() !== "" && cpSecret !== "";

  // WHAT THIS GRANT ACTUALLY READS, in the words the row uses elsewhere.
  // An unpinned grant follows its stage, so naming a version there would be a
  // promise the grant does not make.
  const cpBindingLabel = (p: ContextProductOption) => {
    const stage = String(p.stage || "").toUpperCase() || "—";
    if (p.version) return `${stage} · ${p.version}`;
    return p.pinned ? `${stage} · pinned` : `${stage} · follows latest`;
  };

  async function loadContextProducts() {
    setCpLookupError(null);
    try {
      const found = await listContextProducts.mutateAsync({
        gateway_url: cpGateway.trim(),
        client_id: cpClientId.trim(),
        client_secret: cpSecret,
      });
      setCpProducts(found);
      // One product is not a choice. Selecting it saves a click and, more
      // usefully, means the form cannot sit in a state where the only possible
      // answer is still unselected.
      if (found.length === 1) setCpProductId(found[0].id);
    } catch (e: any) {
      // The service answers with a sentence naming what to fix -- a wrong
      // secret, a credential with no grants. Showing a status code instead
      // would send somebody to raise a ticket for something they can correct.
      setCpLookupError(
        e?.response?.data?.detail ?? e?.message ?? "Could not list products.",
      );
      setCpProducts(null);
    }
  }

  // THE DERIVED NAME, MADE VISIBLE. The server falls back to
  // `helix-{product_name}` when no name is sent, so registering the same
  // product twice always collided on a name the operator was never shown and
  // could not check. Prefilling it means the field they can edit is the field
  // the collision is about.
  useEffect(() => {
    setCpNameError(null);
    if (cpNameEdited) return;
    const picked = cpProducts?.find((p) => p.id === cpProductId);
    setCpName(picked ? `helix-${picked.name}` : "");
  }, [cpProductId, cpProducts, cpNameEdited]);
  const registerContextProduct = useRegisterContextProduct();
  const [visibilityScope, setVisibilityScope] = useState<"private" | "department" | "organization">(() => {
    if (initialData?.visibility === "public") {
      return initialData?.public_scope === "organization" ? "organization" : "department";
    }
    return "private";
  });
  const [orgId, setOrgId] = useState(initialData?.org_id || "");
  const [deptId, setDeptId] = useState(initialData?.dept_id || "");
  const [publicDeptIds, setPublicDeptIds] = useState<string[]>(
    initialData?.public_dept_ids || [],
  );
  const [visibilityOptions, setVisibilityOptions] = useState<VisibilityOptions>({
    organizations: [],
    departments: [],
  });
  const formScrollRef = useRef<HTMLDivElement | null>(null);
  const tenancySectionRef = useRef<HTMLDivElement | null>(null);

  const departmentsForSelectedOrg = useMemo(
    () =>
      visibilityOptions.departments.filter((d) => !orgId || d.org_id === orgId),
    [visibilityOptions.departments, orgId],
  );
  const selectedDeptLabel = useMemo(() => {
    if (publicDeptIds.length === 0) return "Select departments";
    const names = departmentsForSelectedOrg
      .filter((dept) => publicDeptIds.includes(dept.id))
      .map((dept) => dept.name);
    if (names.length === 0) return "Select departments";
    if (names.length <= 2) return names.join(", ");
    return `${names.slice(0, 2).join(", ")} +${names.length - 2}`;
  }, [departmentsForSelectedOrg, publicDeptIds]);

  function parseEnvList(envList: any): Record<string, string> {
    const env: Record<string, string> = {};
    if (Array.isArray(envList)) {
      envList.forEach((obj) => {
        const key = Object.keys(obj)[0];
        if (key && key.trim() !== "") env[key] = obj[key];
      });
    }
    return env;
  }

  // Explicitly typed. Without a declared return type TypeScript widens the
  // union's `mode` to `string`, and every call site then fails against
  // `McpTestConnectionRequest` — an error that points at the caller while
  // the cause is here.
  function buildTestPayload(): McpTestConnectionRequest | null {
    if (type === "STDIO") {
      return {
        mode: "stdio",
        command: stdioCommand,
        args: stdioArgs.filter((a) => a.trim() !== ""),
        env_vars: parseEnvList(stdioEnv),
      };
    }
    if (isUrlType(type)) {
      return {
        mode: urlMode(type),
        url: sseUrl,
        env_vars: parseEnvList(sseEnv),
        headers: parseEnvList(sseHeaders),
      };
    }
    return null;
  }

  function buildTestKey(payload: ReturnType<typeof buildTestPayload>) {
    if (!payload) return null;
    return JSON.stringify(payload);
  }

  function formatServerName(value: string) {
    return value.trim().slice(0, MAX_MCP_SERVER_NAME_LENGTH);
  }

  function buildRiskPayload(): McpRiskAnalyzeRequest | null {
    if (type === "STDIO") {
      if (
        !stdioCommand.trim() &&
        stdioArgs.every((a) => !a.trim()) &&
        !stdioEnv.length
      )
        return null;
      return {
        mode: "stdio",
        command: stdioCommand,
        args: stdioArgs.filter((a) => a.trim() !== ""),
        env_vars: parseEnvList(stdioEnv),
      };
    }
    if (isUrlType(type)) {
      if (!sseUrl.trim() && !sseHeaders.length && !sseEnv.length) return null;
      return {
        mode: urlMode(type),
        url: sseUrl,
        env_vars: parseEnvList(sseEnv),
        headers: parseEnvList(sseHeaders),
      };
    }
    return null;
  }

  function getHighFindings(): McpRiskFinding[] {
    if (!riskAnalysis) return [];
    return riskAnalysis.findings.filter((f) => f.severity === "high");
  }

  /** Which sub-products may consume this server. Never empty -- see the UI. */
  function buildProducts(): string[] {
    const arr: string[] = [];
    if (inAgentFabric) arr.push("agentfabric");
    if (inHelix) arr.push("helix");
    return arr.length ? arr : ["agentfabric"];
  }

  function buildTenancyPayload() {
    const isPublic = visibilityScope !== "private";
    const resolvedPrivateDeptId = canMultiDept
      ? deptId || publicDeptIds[0] || undefined
      : deptId || undefined;
    return {
      visibility: isPublic ? "public" : "private",
      public_scope: isPublic ? visibilityScope : null,
      org_id: orgId || undefined,
      dept_id:
        visibilityScope === "department"
          ? (canMultiDept ? undefined : deptId || undefined)
          : visibilityScope === "private"
            ? resolvedPrivateDeptId
            : undefined,
      public_dept_ids:
        visibilityScope === "department"
          ? (canMultiDept ? publicDeptIds : deptId ? [deptId] : [])
          : [],
    };
  }

  useEffect(() => {
    if (!open || type === "JSON") {
      setRiskAnalysis(null);
      return;
    }
    const payload = buildRiskPayload();
    if (!payload) {
      setRiskAnalysis(null);
      return;
    }
    const handle = setTimeout(() => {
      analyzeRiskMutation
        .mutateAsync(payload)
        .then((res) => setRiskAnalysis(res))
        .catch(() => setRiskAnalysis(null));
    }, 400);
    return () => clearTimeout(handle);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    open,
    type,
    stdioCommand,
    JSON.stringify(stdioArgs),
    JSON.stringify(stdioEnv),
    sseUrl,
    JSON.stringify(sseEnv),
    JSON.stringify(sseHeaders),
  ]);

  async function testConnection() {
    const highs = getHighFindings();
    if (highs.length > 0 && !pendingRiskAction) {
      setPendingRiskAction({ kind: "test", findings: highs });
      return;
    }
    await testConnectionInner();
  }

  async function testConnectionInner() {
    setTestResult(null);
    setError(null);
    try {
      if (type === "STDIO") {
        if (!stdioCommand.trim()) return setError("Command is required to test connection.");
        const payload = buildTestPayload();
        const result = await testMutation.mutateAsync(payload!);
        setTestResult(result);
        setTestPayloadKey(buildTestKey(payload));
      } else if (isUrlType(type)) {
        if (!sseUrl.trim()) return setError("URL is required to test connection.");
        const payload = buildTestPayload();
        const result = await testMutation.mutateAsync(payload!);
        setTestResult(result);
        setTestPayloadKey(buildTestKey(payload));
      } else if (type === "CONTEXT") {
        // THE BRANCH THAT WAS MISSING. Without it this function ran to the end
        // and returned, so the button issued no request, showed no spinner and
        // reported nothing -- which reads as "tested, fine".
        if (!cpProductId || !cpClientId.trim() || !cpSecret) {
          return setError(
            "Gateway, credentials and a product are all required to test.",
          );
        }
        const result = await testContextProduct.mutateAsync({
          gateway_url: cpGateway.trim(),
          product_id: cpProductId,
          client_id: cpClientId.trim(),
          client_secret: cpSecret,
        });
        setTestResult({
          success: result.success,
          message: result.message,
          // `tools_count` is what the result banner reads. Passing the array
          // alone rendered "Connected - 0 tool(s) found" for a connection that
          // had just listed fourteen.
          tools_count: result.tools?.length ?? 0,
          tools: result.tools,
        } as any);
        setTestPayloadKey(
          // Keyed on what was actually tested, so editing any of it invalidates
          // the pass -- the secret by length only, because a key is not a place
          // to keep one.
          `context:${cpGateway.trim()}|${cpProductId}|${cpClientId.trim()}|${cpSecret.length}`,
        );
      }
    } catch (err: any) {
      const message = err?.message || "Connection failed.";
      setTestResult({ success: false, message });
      setTestPayloadKey(buildTestKey(buildTestPayload()));
      setErrorData({ title: "Connection test failed", list: [message] });
    }
  }

  async function submitForm() {
    const highs = getHighFindings();
    if (highs.length > 0 && !pendingRiskAction && type !== "JSON") {
      setPendingRiskAction({ kind: "submit", findings: highs });
      return;
    }
    await submitFormInner();
  }

  async function submitFormInner() {
    // Wrapped rather than re-indented: the body has a dozen early returns and
    // two callers -- `submitForm` and the high-risk confirm dialog -- so the
    // flag belongs at the boundary they both pass through.
    setSubmitting(true);
    try {
      await submitFormBody();
    } finally {
      setSubmitting(false);
    }
  }

  async function submitFormBody() {
    setError(null);
    if (type !== "JSON" && isNameTaken) {
      setError(nameAvailability.reason || "Name is already taken.");
      return;
    }
    const tenancyPayload = buildTenancyPayload();
    const desiredEnvs =
      deploymentEnvSelection === "both" ? ["uat", "prod"] : [deploymentEnvSelection];
    const primaryEnv = desiredEnvs[0] ?? "uat";
    const requiresTest = !isEditMode && !requestMode && type !== "JSON";

    if (type === "STDIO") {
      if (!stdioName.trim() || !stdioCommand.trim()) return setError("Name and command are required.");
      const serverName = formatServerName(stdioName);
      try {
        if (requiresTest) {
          const payload = buildTestPayload();
          const key = buildTestKey(payload);
          let result = testResult && testPayloadKey === key ? testResult : null;
          let autoTestRan = false;
          if (!result) {
            result = await testMutation.mutateAsync(payload!);
            setTestResult(result);
            setTestPayloadKey(key);
            autoTestRan = true;
          }
          if (!result.success) {
            const msg = result.message || "Connection test failed.";
            setError(msg);
            setErrorData({ title: "Connection test failed", list: [msg] });
            return;
          }
          if (autoTestRan) {
            setSuccessData({ title: result.message || "Connection successful" });
          }
        }
        const payload: McpRegistryCreateRequest = {
          server_name: serverName,
          description: stdioDescription || null,
          mode: "stdio",
          deployment_env: primaryEnv,
          environments: desiredEnvs,
          command: stdioCommand,
          args: stdioArgs.filter((a) => a.trim() !== ""),
          env_vars: parseEnvList(stdioEnv),
          ...tenancyPayload,
          products: buildProducts(),
        };
        if (isEditMode && initialData) {
          await patchMutation.mutateAsync({ id: initialData.id, data: payload });
        } else if (requestMode) {
          await requestMutation.mutateAsync(payload);
        } else {
          await addMutation.mutateAsync(payload);
        }
        setSuccessData({
          title: isEditMode
            ? "MCP server updated"
            : requestMode
              ? "MCP server request submitted"
              : "MCP server registered",
          list: requestMode
            ? ["Your request has been sent for approval."]
            : ["If approval is required, you'll see it in Review & Approval."],
        });
        onSuccess?.(serverName);
        setOpen(false);
        resetForm();
      } catch (err: any) {
        const message = err?.message || "Failed to save MCP server.";
        setError(message);
        setErrorData({ title: "MCP server save failed", list: [message] });
      }
      return;
    }

    if (isUrlType(type)) {
      if (!sseName.trim() || !sseUrl.trim()) return setError("Name and URL are required.");
      const serverName = formatServerName(sseName);
      try {
        if (requiresTest) {
          const payload = buildTestPayload();
          const key = buildTestKey(payload);
          let result = testResult && testPayloadKey === key ? testResult : null;
          let autoTestRan = false;
          if (!result) {
            result = await testMutation.mutateAsync(payload!);
            setTestResult(result);
            setTestPayloadKey(key);
            autoTestRan = true;
          }
          if (!result.success) {
            const msg = result.message || "Connection test failed.";
            setError(msg);
            setErrorData({ title: "Connection test failed", list: [msg] });
            return;
          }
          if (autoTestRan) {
            setSuccessData({ title: result.message || "Connection successful" });
          }
        }
        const payload: McpRegistryCreateRequest = {
          server_name: serverName,
          description: sseDescription || null,
          mode: urlMode(type),
          deployment_env: primaryEnv,
          environments: desiredEnvs,
          url: sseUrl,
          env_vars: parseEnvList(sseEnv),
          headers: parseEnvList(sseHeaders),
          ...tenancyPayload,
          products: buildProducts(),
        };
        if (isEditMode && initialData) {
          await patchMutation.mutateAsync({ id: initialData.id, data: payload });
        } else if (requestMode) {
          await requestMutation.mutateAsync(payload);
        } else {
          await addMutation.mutateAsync(payload);
        }
        setSuccessData({
          title: isEditMode
            ? "MCP server updated"
            : requestMode
              ? "MCP server request submitted"
              : "MCP server registered",
          list: requestMode
            ? ["Your request has been sent for approval."]
            : ["If approval is required, you'll see it in Review & Approval."],
        });
        onSuccess?.(serverName);
        setOpen(false);
        resetForm();
      } catch (err: any) {
        const message = err?.message || "Failed to save MCP server.";
        setError(message);
        setErrorData({ title: "MCP server save failed", list: [message] });
      }
      return;
    }

    if (type === "CONTEXT") {
      if (!cpProductId.trim() || !cpClientId.trim() || !cpSecret.trim())
        return setError("Gateway URL, product id, client id and secret are all required.");
      try {
        const out = await registerContextProduct.mutateAsync({
          gateway_url: cpGateway.trim(),
          product_id: cpProductId.trim(),
          client_id: cpClientId.trim(),
          client_secret: cpSecret,
          server_name: cpName.trim() || undefined,
          deployment_env: primaryEnv,
          // "UAT + PROD" is TWO environments. The STDIO, URL and JSON branches
          // all sent this list and this one sent only the first entry, so
          // choosing both silently registered UAT alone.
          environments: desiredEnvs,
          // The "Available in" choice, which this branch dropped while the
          // STDIO and URL branches both sent it. A Context Product registered
          // for Agent Fabric alone was stored with no targeting.
          products: buildProducts(),
          ...buildTenancyPayload(),
        });
        setSuccessData({
          // The service names what it did. In request mode it has filed an
          // approval rather than published a server, and saying "registered"
          // would send the developer looking for a row that is not live yet.
          title: requestMode
            ? "MCP server request submitted — it is awaiting approval."
            : out.message,
        });
        onSuccess?.(out.server.server_name);
        setOpen(false);
      } catch (err: any) {
        // The service verifies before it saves and returns a sentence naming
        // what to fix — a wrong secret, a product with no grant. Showing a
        // status code instead would discard the only useful part.
        const detail =
          err?.response?.data?.detail || err?.message || "Registration failed.";
        // A NAME CLASH GOES ON THE NAME FIELD. At the top of the modal it says
        // what is wrong without saying where, and this form has one editable
        // name several scrolls down. 409 is the signal; the sentence is not,
        // because matching on wording breaks the first time it is reworded.
        if (err?.response?.status === 409) {
          setCpNameError(detail);
          return;
        }
        setError(detail);
      }
      return;
    }

    if (type === "JSON") {
      if (!jsonInput.trim()) return setError("JSON configuration is required.");
      let servers: MCPServerType[];
      try {
        servers = extractMcpServersFromJson(jsonInput);
      } catch (err: any) {
        return setError(err?.message || "Invalid JSON format.");
      }
      try {
        for (const srv of servers) {
          const serverName = formatServerName(srv.name);
          // A `.mcp.json` entry says `"type": "http"` or `"transport"` when it
          // knows; Claude Code and Cursor both write one. Only when it says
          // nothing do we infer, and the inference is Streamable HTTP because
          // that is what a URL means in 2026 — an imported config that silently
          // became SSE would fail to connect against almost every server.
          const declared = String((srv as any).type ?? (srv as any).transport ?? "").toLowerCase();
          const mode: "streamable_http" | "sse" | "stdio" = srv.command
            ? "stdio"
            : declared === "sse"
              ? "sse"
              : "streamable_http";
          if (!requestMode) {
            const testPayload =
              mode === "stdio"
                ? {
                    mode,
                    command: srv.command,
                    args: srv.args?.filter((a) => a.trim() !== ""),
                    env_vars: srv.env ?? undefined,
                  }
                : {
                    mode,
                    url: srv.url,
                    env_vars: srv.env ?? undefined,
                    headers: srv.headers ?? undefined,
                  };
            const testResult = await testMutation.mutateAsync(testPayload as any);
            if (!testResult.success) {
              const msg = testResult.message || "Connection test failed.";
              setError(msg);
              setErrorData({ title: "Connection test failed", list: [msg] });
              return;
            }
          }
          const createReq: McpRegistryCreateRequest = {
            server_name: serverName,
            mode,
            deployment_env: primaryEnv,
            environments: desiredEnvs,
            ...(mode === "stdio" && {
              command: srv.command,
              args: srv.args?.filter((a) => a.trim() !== ""),
            }),
            ...(mode === "sse" && {
              url: srv.url,
              headers: srv.headers && Object.keys(srv.headers).length > 0 ? srv.headers : undefined,
            }),
            env_vars: srv.env && Object.keys(srv.env).length > 0 ? srv.env : undefined,
            ...tenancyPayload,
          };
          if (requestMode) {
            await requestMutation.mutateAsync(createReq);
          } else {
            await addMutation.mutateAsync(createReq);
          }
        }
        setSuccessData({
          title: requestMode ? "MCP server request submitted" : "MCP server(s) registered",
          list: requestMode
            ? ["Your request has been sent for approval."]
            : ["If approval is required, you'll see it in Review & Approval."],
        });
        onSuccess?.(servers[0]?.name || "");
        setOpen(false);
        resetForm();
      } catch (err: any) {
        const message = err?.message || "Failed to import MCP server(s).";
        setError(message);
        setErrorData({ title: "MCP server import failed", list: [message] });
      }
    }
  }

  function resetForm() {
    setStdioName("");
    setStdioCommand("");
    setStdioArgs([""]);
    setStdioEnv([]);
    setStdioDescription("");
    setSseName("");
    setSseUrl("");
    setSseEnv([]);
    setSseHeaders([]);
    setSseDescription("");
    setJsonInput("");
    setDeploymentEnvSelection("uat");
    setVisibilityScope("private");
    setOrgId("");
    setDeptId("");
    setPublicDeptIds([]);
    setError(null);
    setTestResult(null);
    setTestPayloadKey(null);
  }

  useEffect(() => {
    if (!open) return;
    setType(initialData ? MODE_TO_TYPE[initialData.mode] ?? "SSE" : "HTTP");
    setError(null);
    setStdioName(initialData?.server_name || "");
    setStdioCommand(initialData?.command || "");
    setStdioArgs(initialData?.args || [""]);
    setStdioEnv([]);
    setStdioDescription(initialData?.description || "");
    setSseName(initialData?.server_name || "");
    setSseUrl(initialData?.url || "");
    setSseEnv([]);
    setSseHeaders([]);
    setSseDescription(initialData?.description || "");
    {
      const envs = (initialData?.environments || []).map((env) => String(env).toLowerCase());
      if (envs.includes("uat") && envs.includes("prod")) {
        setDeploymentEnvSelection("both");
      } else {
        const normalized = String(initialData?.deployment_env || "UAT").toLowerCase();
        setDeploymentEnvSelection(
          normalized === "uat" || normalized === "prod" ? (normalized as "uat" | "prod") : "uat",
        );
      }
    }
    setVisibilityScope(
      initialData?.visibility === "public"
        ? (initialData?.public_scope === "organization" ? "organization" : "department")
        : "private",
    );
    setOrgId(initialData?.org_id || "");
    setDeptId(initialData?.dept_id || "");
    setPublicDeptIds(initialData?.public_dept_ids || []);
  }, [open, initialData]);

  useEffect(() => {
    if (!open) return;
    api.get("/api/mcp/registry/visibility-options").then((res) => {
      const options: VisibilityOptions = res.data || {
        organizations: [],
        departments: [],
      };
      setVisibilityOptions(options);
      if (!orgId) setOrgId(options.organizations?.[0]?.id || "");
      if (!deptId) setDeptId(options.departments?.[0]?.id || "");
    });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    if ((normalizedRole === "developer" || normalizedRole === "department_admin") && visibilityOptions.departments.length > 0) {
      const firstDept = visibilityOptions.departments[0];
      if (!deptId) setDeptId(firstDept.id);
      if (!orgId) setOrgId(firstDept.org_id);
      if (publicDeptIds.length === 0) setPublicDeptIds([firstDept.id]);
    }
  }, [open, normalizedRole, visibilityOptions, deptId, orgId, publicDeptIds]);

  useEffect(() => {
    if (!open) return;
    if (visibilityScope === "organization") {
      const firstOrg =
        visibilityOptions.organizations[0]?.id ||
        visibilityOptions.departments[0]?.org_id ||
        "";
      if (!orgId && firstOrg) setOrgId(firstOrg);
      return;
    }
    if (visibilityScope !== "department") return;
    const firstDept = departmentsForSelectedOrg[0] || visibilityOptions.departments[0];
    if (!firstDept) return;
    if (canMultiDept) {
      const hasSelectedDept = publicDeptIds.some((id) =>
        departmentsForSelectedOrg.some((dept) => dept.id === id),
      );
      if (!orgId) setOrgId(firstDept.org_id);
      if (!hasSelectedDept) setPublicDeptIds([firstDept.id]);
      return;
    }
    if (!deptId) setDeptId(firstDept.id);
    if (!orgId) setOrgId(firstDept.org_id);
  }, [
    open,
    visibilityScope,
    canMultiDept,
    orgId,
    deptId,
    publicDeptIds,
    departmentsForSelectedOrg,
    visibilityOptions.organizations,
    visibilityOptions.departments,
  ]);

  useEffect(() => {
    if (!open || visibilityScope !== "private" || !canMultiDept) return;
    const fallbackDeptId =
      deptId ||
      publicDeptIds[0] ||
      initialData?.dept_id ||
      initialData?.public_dept_ids?.[0] ||
      departmentsForSelectedOrg[0]?.id ||
      visibilityOptions.departments[0]?.id ||
      "";
    if (fallbackDeptId && deptId !== fallbackDeptId) {
      setDeptId(fallbackDeptId);
    }
    if (!orgId) {
      const fallbackOrgId =
        departmentsForSelectedOrg.find((dept) => dept.id === fallbackDeptId)?.org_id ||
        visibilityOptions.departments.find((dept) => dept.id === fallbackDeptId)?.org_id ||
        visibilityOptions.organizations[0]?.id ||
        "";
      if (fallbackOrgId) setOrgId(fallbackOrgId);
    }
  }, [
    open,
    visibilityScope,
    canMultiDept,
    deptId,
    publicDeptIds,
    orgId,
    initialData,
    departmentsForSelectedOrg,
    visibilityOptions.departments,
    visibilityOptions.organizations,
  ]);

  const handleTypeChange = (val: string) => {
    setType(val as McpTransportTab);
    setError(null);
    setTestResult(null);
    setTestPayloadKey(null);
  };

  useEffect(() => {
    if (!open || type === "JSON") return;
    const key = buildTestKey(buildTestPayload());
    if (testPayloadKey && key && key !== testPayloadKey) {
      setTestResult(null);
      setTestPayloadKey(null);
    }
  }, [
    open,
    type,
    stdioCommand,
    stdioArgs,
    stdioEnv,
    sseUrl,
    sseEnv,
    sseHeaders,
    testPayloadKey,
  ]);

  useEffect(() => {
    if (!open) return;
    if (visibilityScope === "private") return;

    const scrollContainer = formScrollRef.current;
    const tenancySection = tenancySectionRef.current;
    if (!scrollContainer || !tenancySection) return;

    requestAnimationFrame(() => {
      const containerRect = scrollContainer.getBoundingClientRect();
      const sectionRect = tenancySection.getBoundingClientRect();
      const nextTop =
        tenancySection.offsetTop - scrollContainer.offsetTop - 12;

      if (sectionRect.bottom > containerRect.bottom || sectionRect.top < containerRect.top) {
        scrollContainer.scrollTo({
          top: Math.max(nextTop, 0),
          behavior: "smooth",
        });
      }
    });
  }, [open, visibilityScope, canMultiDept]);

  return (
    <BaseModal open={open} setOpen={setOpen} size="small-update" onSubmit={submitForm}
      // WIDER THAN `small-update` GIVES, and widened HERE rather than in the
      // shared size map: that size is 480px and two other modals rely on it.
      // This form is the widest in the product — a client id, a secret, a
      // product picker and a tenancy block — and at 480 the product names in
      // that dropdown had nowhere to go.
      //
      // `cn` puts this className after the size classes, so tailwind-merge
      // lets it win without `!important`.
      className="!p-0 min-w-[580px] max-w-[580px]">
      <BaseModal.Trigger>{children}</BaseModal.Trigger>
      <BaseModal.Content className="flex flex-col justify-between overflow-hidden">
        <div className="flex h-full w-full flex-col overflow-hidden">
          <div className="flex flex-col gap-3 p-4 tracking-normal">
            <div className="flex items-center gap-2 text-sm font-medium">
              <ForwardedIconComponent name="Server" className="h-4 w-4 text-primary" aria-hidden="true" />
              {isEditMode ? "Edit MCP Server" : requestMode ? "Request MCP Server" : "Register MCP Server"}
            </div>
          </div>
          <div className="flex h-full w-full flex-col overflow-hidden">
            <div className="flex flex-col gap-4 border-y p-4">
              <div className="flex flex-col gap-2">
                <Label className="!text-mmd">Transport</Label>
                <Select value={type} onValueChange={handleTypeChange} disabled={isEditMode}>
                  <SelectTrigger data-testid="connection-type-select" className="w-full">
                    <SelectValue placeholder="Select transport..." />
                  </SelectTrigger>
                  <SelectContent>
                    {!isEditMode && (
                      <SelectItem value="CONTEXT">Helix Context Product</SelectItem>
                    )}
                    <SelectItem value="HTTP">HTTP (Streamable)</SelectItem>
                    <SelectItem value="SSE">SSE (legacy)</SelectItem>
                    <SelectItem value="STDIO">STDIO</SelectItem>
                    {!isEditMode && <SelectItem value="JSON">JSON</SelectItem>}
                  </SelectContent>
                </Select>
              </div>
              {error && (
                <ShadTooltip content={error}>
                  <div className={cn("truncate text-xs font-medium text-red-500")}>{error}</div>
                </ShadTooltip>
              )}
              {type !== "JSON" && type !== "CONTEXT" && activeNameInput.trim().length > 0 && !nameAvailability.isFetching && isNameTaken && (
                <div className="text-xs font-medium text-red-500">
                  {nameAvailability.reason ?? "Name is already taken."}
                </div>
              )}
              <div
                ref={formScrollRef}
                className="flex max-h-[380px] flex-col gap-4 overflow-y-auto"
                id="global-variable-modal-inputs"
              >
                <div className="flex flex-col gap-2">
                  <Label className="!text-mmd">Environment</Label>
                  <div className="flex gap-2">
                    {[
                      { value: "uat", label: "UAT" },
                      { value: "prod", label: "PROD" },
                      { value: "both", label: "UAT + PROD" },
                    ].map((env) => (
                      <button
                        key={env.value}
                        type="button"
                        onClick={() => setDeploymentEnvSelection(env.value as "uat" | "prod" | "both")}
                        className={`rounded-md border px-3 py-2 text-sm font-medium ${
                          deploymentEnvSelection === env.value
                            ? "border-[var(--button-primary)] bg-[var(--button-primary)] text-[var(--button-primary-foreground)]"
                            : "border-input bg-background hover:bg-muted"
                        }`}
                        disabled={busy}
                      >
                        {env.label}
                      </button>
                    ))}
                  </div>
                  <p className="text-xxs text-muted-foreground">
                    Selecting <strong>UAT + PROD</strong> submits a single approval for both environments.
                  </p>
                </div>

                {/* NO "AVAILABLE IN" PICKER.
                  * It asked which sub-product may consume the server — Agent
                  * Fabric, Context Helix, or both — and it is gone from the
                  * form at every transport, not only for Context Products.
                  *
                  * `buildProducts()` still decides the value: an edit keeps
                  * whatever the server already had, and a new registration
                  * lands on `agentfabric`, which is the product it is being
                  * registered from. Nothing is sent empty.
                  *
                  * THE CONSEQUENCE, SAID PLAINLY: a plain HTTP/SSE/STDIO
                  * server can no longer be published to Context Helix from
                  * this form. Helix Context Products are unaffected — they are
                  * Helix's own, and reach it without being named here. */}
                {type === "STDIO" && (
                  <div className="flex flex-col gap-4">
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">Name <span className="text-red-500">*</span></Label>
                      <Input value={stdioName} onChange={(e) => setStdioName(e.target.value)} placeholder="Server name" data-testid="stdio-name-input" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Description</Label>
                      <Input value={stdioDescription} onChange={(e) => setStdioDescription(e.target.value)} placeholder="Brief description" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">Command<span className="text-red-500">*</span></Label>
                      <Input value={stdioCommand} onChange={(e) => setStdioCommand(e.target.value)} placeholder="Command to run" data-testid="stdio-command-input" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Arguments</Label>
                      <InputListComponent value={stdioArgs} handleOnNewValue={({ value }) => setStdioArgs(value)} disabled={busy} placeholder="Add argument" listAddLabel="Add Argument" editNode={false} id="stdio-args" data-testid="stdio-args-input" />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Environment Variables</Label>
                      <IOKeyPairInput value={stdioEnv} onChange={setStdioEnv} duplicateKey={false} isList={true} isInputField={true} testId="stdio-env" />
                    </div>
                  </div>
                )}
                {isUrlType(type) && (
                  <div className="flex flex-col gap-4">
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">Name<span className="text-red-500">*</span></Label>
                      <Input value={sseName} onChange={(e) => setSseName(e.target.value)} placeholder="Server name" data-testid="sse-name-input" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Description</Label>
                      <Input value={sseDescription} onChange={(e) => setSseDescription(e.target.value)} placeholder="Brief description" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">Endpoint URL<span className="text-red-500">*</span></Label>
                      <Input value={sseUrl} onChange={(e) => setSseUrl(e.target.value)} placeholder="Server URL" data-testid="sse-url-input" disabled={busy} />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Headers</Label>
                      <IOKeyPairInput value={sseHeaders} onChange={setSseHeaders} duplicateKey={false} isList={true} isInputField={true} testId="sse-headers" />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Environment Variables</Label>
                      <IOKeyPairInput value={sseEnv} onChange={setSseEnv} duplicateKey={false} isList={true} isInputField={true} testId="sse-env" />
                    </div>
                  </div>
                )}
                <div ref={tenancySectionRef} className="flex flex-col gap-4 rounded-md border p-3">
                  <Label className="!text-mmd">Tenancy</Label>
                  <div className="flex flex-col gap-2">
                    <Label className="!text-mmd">Visibility Scope</Label>
                    <select
                      value={visibilityScope}
                      onChange={(e) => setVisibilityScope(e.target.value as "private" | "department" | "organization")}
                      className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                      disabled={busy}
                    >
                      <option value="private">private</option>
                      <option value="department">department</option>
                      <option value="organization">organization</option>
                    </select>
                  </div>
                  {visibilityScope === "organization" && (
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Organization</Label>
                      <select
                        value={orgId}
                        onChange={(event) => setOrgId(event.target.value)}
                        className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                        disabled={busy || normalizedRole === "developer" || normalizedRole === "department_admin"}
                      >
                        <option value="">Select organization</option>
                        {visibilityOptions.organizations.map((org) => (
                          <option key={org.id} value={org.id}>{org.name}</option>
                        ))}
                      </select>
                    </div>
                  )}
                  {visibilityScope === "department" && (
                    <>
                      {canMultiDept && (
                        <div className="flex flex-col gap-2">
                          <Label className="!text-mmd">Organization</Label>
                          <select
                            value={orgId}
                            onChange={(event) => {
                              setOrgId(event.target.value);
                              setPublicDeptIds([]);
                            }}
                            className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                            disabled={busy}
                          >
                            <option value="">Select organization</option>
                            {visibilityOptions.organizations.map((org) => (
                              <option key={org.id} value={org.id}>{org.name}</option>
                            ))}
                          </select>
                        </div>
                      )}
                      <div className="flex flex-col gap-2">
                        <Label className="!text-mmd">Department{canMultiDept ? "s" : ""}</Label>
                        {canMultiDept ? (
                          <DropdownMenu>
                            <DropdownMenuTrigger asChild>
                              <Button
                                type="button"
                                variant="outline"
                                className="w-full justify-between font-normal"
                              >
                                <span className="truncate text-left">{selectedDeptLabel}</span>
                                <ChevronDown className="ml-2 h-4 w-4" />
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="start" className="max-h-64 w-[340px] overflow-auto">
                              {departmentsForSelectedOrg.map((dept) => (
                                <DropdownMenuCheckboxItem
                                  key={dept.id}
                                  checked={publicDeptIds.includes(dept.id)}
                                  onSelect={(event) => event.preventDefault()}
                                  onCheckedChange={(checked) => {
                                    setPublicDeptIds((prev) =>
                                      checked
                                        ? Array.from(new Set([...prev, dept.id]))
                                        : prev.filter((id) => id !== dept.id),
                                    );
                                  }}
                                >
                                  {dept.name}
                                </DropdownMenuCheckboxItem>
                              ))}
                            </DropdownMenuContent>
                          </DropdownMenu>
                        ) : (
                          <select
                            value={deptId}
                            onChange={(event) => setDeptId(event.target.value)}
                            className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                            disabled={busy || normalizedRole === "developer" || normalizedRole === "department_admin"}
                          >
                            <option value="">Select department</option>
                            {departmentsForSelectedOrg.map((dept) => (
                              <option key={dept.id} value={dept.id}>{dept.name}</option>
                            ))}
                          </select>
                        )}
                      </div>
                    </>
                  )}
                </div>
                {type !== "JSON" && (
                  <div className="flex flex-col gap-2">
                    <Label className="!text-mmd">Risk Assessment</Label>
                    <RiskAssessmentPanel
                      analysis={riskAnalysis}
                      isLoading={analyzeRiskMutation.isPending && !riskAnalysis}
                      compact
                      emptyMessage={
                        type === "STDIO"
                          ? "Enter a command to see the risk assessment."
                          : "Enter a URL to see the risk assessment."
                      }
                    />
                  </div>
                )}
                {type === "CONTEXT" && (
                  <div className="flex flex-col gap-4">
                    <p className="text-mmd text-muted-foreground">
                      Register a governed Context Product. Paste the client id and
                      secret from the product's Share dialog in Helix — the gateway,
                      transport, endpoint, token URL and tool list are all resolved
                      from there. The tools are listed before anything is saved, so a
                      registration that appears here is one that connected.
                    </p>
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">
                        Client ID<span className="text-red-500">*</span>
                      </Label>
                      <Input
                        value={cpClientId}
                        onChange={(e) => {
                          setCpClientId(e.target.value);
                          setCpProducts(null);
                          setCpProductId("");
                        }}
                        placeholder="Service account client id"
                        disabled={busy}
                      />
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">
                        Client Secret<span className="text-red-500">*</span>
                      </Label>
                      <Input
                        type="password"
                        value={cpSecret}
                        onChange={(e) => {
                          setCpSecret(e.target.value);
                          setCpProducts(null);
                          setCpProductId("");
                        }}
                        placeholder="Shown once when the service account was created"
                        disabled={busy}
                      />
                      <span className="text-mxs text-muted-foreground">
                        Stored in the platform vault and never shown again. A fresh
                        token is minted per connection, so revoking the grant takes
                        effect without editing this entry.
                      </span>
                    </div>

                    {/* THE PRODUCT IS CHOSEN BY NAME, and it comes last because
                      * it is derived from the three fields above rather than
                      * typed. It used to be a free-text UUID: nobody has one
                      * memorised, nobody can check one by eye, and a mistyped
                      * id is indistinguishable from a missing grant -- both
                      * answer "404 for this product", which sends the reader to
                      * look at their grants when the fault was a character.
                      *
                      * The list is fetched with the consumer's own token, so it
                      * is exactly what these credentials can reach. Building it
                      * from an administrator's catalogue would offer products
                      * the credential holds no grant on: the same dead end,
                      * wearing a dropdown. */}
                    <div className="flex flex-col gap-2">
                      <Label className="flex items-start gap-1 !text-mmd">
                        Context Product<span className="text-red-500">*</span>
                      </Label>
                      {cpProducts === null ? (
                        <>
                          <Button
                            type="button"
                            variant="outline"
                            className="w-fit"
                            disabled={
                              !cpCredentialsReady ||
                              listContextProducts.isPending ||
                              busy
                            }
                            onClick={loadContextProducts}
                          >
                            {listContextProducts.isPending
                              ? "Checking credentials…"
                              : "Load products"}
                          </Button>
                          <span className="text-mxs text-muted-foreground">
                            {cpCredentialsReady
                              ? "Signs in with these credentials and lists what they may read."
                              : "Fill in the gateway and credentials above first."}
                          </span>
                        </>
                      ) : (
                        <>
                          {cpProducts.length === 1 ? (
                            /* ONE PRODUCT IS NOT A CHOICE. The stage and the
                             * version follow from the credential, so a select
                             * with a single option asks the operator to confirm
                             * something they cannot change -- and reads as if
                             * there were alternatives they should consider. */
                            <div className="flex w-full items-center justify-between gap-3 rounded-md border-2 border-[#D04A02] bg-[#D04A02]/[0.04] px-3 py-2">
                              <span className="truncate text-sm font-medium text-[#D04A02]">
                                {cpProducts[0].name}
                              </span>
                              <span className="shrink-0 text-mxs font-medium text-[#D04A02]">
                                {cpBindingLabel(cpProducts[0])}
                              </span>
                            </div>
                          ) : (
                            <Select
                              value={cpProductId}
                              onValueChange={setCpProductId}
                              disabled={busy}
                            >
                              <SelectTrigger>
                                <SelectValue placeholder="Select a context product…" />
                              </SelectTrigger>
                              <SelectContent>
                                {cpProducts.map((p) => (
                                  <SelectItem key={p.id} value={p.id}>
                                    {p.name} — {cpBindingLabel(p)}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          )}
                          <span className="text-mxs text-muted-foreground">
                            {cpProducts.length === 1
                              ? "The stage and version follow from this credential's grant."
                              : `${cpProducts.length} products this credential may read.`}
                          </span>
                        </>
                      )}
                      {cpLookupError && (
                        <span className="text-mxs text-red-500">{cpLookupError}</span>
                      )}
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">Server name</Label>
                      <Input
                        value={cpName}
                        onChange={(e) => {
                          setCpName(e.target.value);
                          setCpNameEdited(true);
                          setCpNameError(null);
                        }}
                        placeholder="Defaults to the product's own name"
                        disabled={busy}
                        className={cn(
                          cpNameConflict && "border-red-500 focus-visible:ring-red-500",
                        )}
                      />
                      {cpNameConflict && (
                        <span className="text-mxs font-medium text-red-500">
                          {cpNameConflict}
                        </span>
                      )}
                    </div>
                  </div>
                )}

                {type === "JSON" && (
                  <div className="flex flex-col gap-4">
                    <div className="flex flex-col gap-2">
                      <Label className="!text-mmd">MCP JSON Configuration</Label>
                      <p className="text-xs text-muted-foreground">
                        Paste a standard MCP JSON config. Supports <code className="text-xs">{`{ "mcpServers": { ... } }`}</code>, multiple server objects, or a single server object.
                      </p>
                      <Textarea value={jsonInput} onChange={(e) => setJsonInput(e.target.value)} placeholder={'{\n  "mcpServers": {\n    "server-name": {\n      "command": "npx",\n      "args": ["-y", "@modelcontextprotocol/server-everything"]\n    }\n  }\n}'} rows={10} className="font-mono text-xs" data-testid="json-config-input" disabled={busy} />
                    </div>
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
        <div className="flex flex-col gap-2 p-4">
          {testResult && (
            <div className={cn("flex items-center gap-2 rounded-md px-3 py-2 text-xs font-medium", testResult.success ? "bg-green-50 text-green-700 dark:bg-green-900/20 dark:text-green-400" : "bg-red-50 text-red-700 dark:bg-red-900/20 dark:text-red-400")}>
              <ForwardedIconComponent name={testResult.success ? "CheckCircle2" : "XCircle"} className="h-4 w-4 flex-shrink-0" />
              <span className={testResult.success ? "truncate" : "whitespace-pre-wrap break-words"}>{testResult.success ? `Connected - ${testResult.tools_count ?? 0} tool(s) found` : testResult.message}</span>
            </div>
          )}
          <div className="flex items-center justify-between">
            <div>
              {type !== "JSON" && !requestMode && (
                <Button variant="outline" size="sm" onClick={testConnection} disabled={busy || testMutation.isPending || testContextProduct.isPending} loading={testMutation.isPending || testContextProduct.isPending} data-testid="test-mcp-connection-button">
                  <ForwardedIconComponent name="Plug" className="mr-1.5 h-3.5 w-3.5" />
                  <span className="text-mmd font-normal">Test Connection</span>
                </Button>
              )}
            </div>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setOpen(false)}>
                <span className="text-mmd font-normal">Cancel</span>
              </Button>
              <Button
                size="sm"
                onClick={submitForm}
                data-testid="add-mcp-server-button"
                loading={busy}
                disabled={busy || isNameTaken || nameAvailability.isFetching}
              >
                <span className="text-mmd">
                  {isEditMode
                    ? busy ? "Saving…" : "Save"
                    : requestMode
                      ? busy ? "Submitting…" : "Submit Request"
                      : type === "JSON"
                        ? busy ? "Importing…" : "Import"
                        : busy ? "Registering…" : "Register"}
                </span>
              </Button>
            </div>
          </div>
        </div>
      </BaseModal.Content>
      <HighRiskConfirmDialog
        open={!!pendingRiskAction}
        highFindings={pendingRiskAction?.findings ?? []}
        actionLabel={
          pendingRiskAction?.kind === "test"
            ? "Test Connection"
            : isEditMode
              ? "Save"
              : requestMode
                ? "Submit Request"
                : type === "JSON"
                  ? "Import"
                  : "Register"
        }
        onCancel={() => setPendingRiskAction(null)}
        onConfirm={() => {
          const action = pendingRiskAction;
          setPendingRiskAction(null);
          if (action?.kind === "test") void testConnectionInner();
          else void submitFormInner();
        }}
      />
    </BaseModal>
  );
}
