import {
  ArrowRight,
  ArrowUp,
  Check,
  ChevronDown,
  Loader2,
  RefreshCw,
  Sparkles,
  SquarePen,
  TriangleAlert,
  Workflow,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useGetTypes } from "@/controllers/API/queries/agents/use-get-types";
import {
  type ComposerComponent,
  type ComposerTurn,
  type GenerateFlowResult,
  useGenerateFlow,
} from "@/controllers/API/queries/composer/use-generate-flow";
import {
  type CopilotModel,
  useCopilotModels,
} from "@/controllers/API/queries/copilot/use-copilot-chat";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import useAddAgent from "@/hooks/agents/use-add-agent";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import { useFolderStore } from "@/stores/foldersStore";
import { useTypesStore } from "@/stores/typesStore";
import type { APIClassType } from "@/types/api";
import {
  type BuiltFlow,
  buildFlowFromSpec,
  componentOutputs,
  connectableInputs,
} from "@/utils/buildFlowFromSpec";
import { cn } from "@/utils/utils";

/* The model choice is shared with the Copilot on purpose — one preference, one
   place, and both run off the same allowed-model endpoint. */
const MODEL_STORAGE_KEY = "agentfabric.copilot.model-id";

/* THE TRANSCRIPT LIVES IN sessionStorage, NOT localStorage.
 *
 * This is session memory: a reload or an accidental navigation keeps the
 * conversation, and closing the tab ends it. A composed plan is a draft tied to
 * what someone is doing right now — carrying week-old drafts forward, keyed to
 * a browser rather than an account, would age badly and would not follow the
 * user to another machine anyway. Server-side threads are the answer if this
 * needs to outlive the tab; that is a schema change, not a storage swap. */
const HISTORY_STORAGE_KEY = "agentfabric.composer.session.v1";
/* Turns kept in the browser. The backend separately caps what it sends to the
   model, so this bound is only about not filling up session storage. */
const MAX_STORED_TURNS = 40;

const readStoredModelId = (): string => {
  try {
    return window.localStorage.getItem(MODEL_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
};

const writeStoredModelId = (id: string): void => {
  try {
    window.localStorage.setItem(MODEL_STORAGE_KEY, id);
  } catch {
    /* Private windows and blocked site data are not worth an error. */
  }
};

/**
 * One entry in the Composer conversation.
 *
 * The materialised graph is deliberately NOT part of this: a built flow carries
 * every component definition in full and would be megabytes in session storage.
 * Only the small `spec` is kept, and the graph is rebuilt from it on render —
 * which has the useful side effect that a restored plan is re-validated against
 * the component registry as it stands now, rather than trusting a snapshot.
 */
interface Turn {
  id: string;
  role: "user" | "assistant";
  /** User: the prompt. Assistant: a one-line summary. */
  text: string;
  spec?: GenerateFlowResult;
  error?: string;
}

const newId = () =>
  `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

const readStoredTurns = (): Turn[] => {
  try {
    const raw = window.sessionStorage.getItem(HISTORY_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // Anything malformed is dropped rather than trusted — this is data that
    // survived a reload, so it gets the same scepticism as anything else read
    // back from storage.
    return parsed.filter(
      (t: any) =>
        t &&
        typeof t.id === "string" &&
        (t.role === "user" || t.role === "assistant") &&
        typeof t.text === "string",
    );
  } catch {
    return [];
  }
};

const writeStoredTurns = (turns: Turn[]): void => {
  try {
    window.sessionStorage.setItem(
      HISTORY_STORAGE_KEY,
      JSON.stringify(turns.slice(-MAX_STORED_TURNS)),
    );
  } catch {
    /* Quota or a private window. The conversation still works in memory. */
  }
};

/**
 * Render a plan as the assistant turn the model will read next time.
 *
 * Prose ("I built you a RAG agent") gives the model nothing to amend. The graph
 * does: with the refs, types and wiring in front of it, "now add a guardrail"
 * becomes an edit to a structure rather than a fresh guess.
 */
const specToHistoryContent = (spec: GenerateFlowResult): string => {
  const nodes = spec.nodes.map((n) => `${n.ref}=${n.type}`).join(", ");
  const edges = spec.edges
    .map((e) => `${e.from_ref}.${e.from_output}->${e.to_ref}.${e.to_input}`)
    .join(", ");
  return [
    `Proposed flow "${spec.agent_name}".`,
    `nodes: ${nodes || "(none)"}`,
    `edges: ${edges || "(none)"}`,
  ].join("\n");
};

/**
 * Categories the Composer is allowed to build from.
 *
 * Not the whole registry: the palette carries hundreds of provider-specific
 * components, and pasting all of them into the prompt costs tokens AND
 * accuracy — a model given 600 near-duplicate choices picks worse than one
 * given 80 good ones. These are the categories the builder's own sidebar leads
 * with, which is the same set a person would reach for.
 */
const BUILDABLE_CATEGORIES = new Set([
  "input_output",
  "agents",
  "mcp",
  "context_product",
  "models",
  "knowledge_bases",
  "vectorstores",
  "processing",
  "logic",
  "triggers",
  "tools",
  "Guardrails",
  "HumanInTheLoop",
  "GraphRAG",
  "OCR",
  "embeddings",
  "memories",
]);

const EXAMPLES = [
  "A chat agent that answers questions from my Pinecone knowledge base",
  "An agent that queries my SQL database and charts the results",
  "A support agent that needs human approval before sending a reply",
  "A supervisor agent that delegates research to two worker agents",
];

/** Inline model picker — same rationale as the Copilot's: no portal, no z-index fight. */
const ModelPicker = ({
  models,
  selectedId,
  onSelect,
  disabled,
}: {
  models: CopilotModel[];
  selectedId: string;
  onSelect: (id: string) => void;
  disabled?: boolean;
}): JSX.Element => {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const selected = models.find((m) => m.id === selectedId);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className="flex max-w-[240px] items-center gap-1.5 rounded-md border border-border px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60"
      >
        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
        <span className="truncate">
          {selected?.display_name ?? "Choose a model"}
        </span>
        <ChevronDown className="h-3 w-3 shrink-0" />
      </button>
      {open && (
        <div
          role="listbox"
          className="absolute bottom-full left-0 z-20 mb-1.5 max-h-64 w-[280px] overflow-auto rounded-lg border border-border bg-popover p-1 shadow-xl"
        >
          {models.map((m) => {
            const isSelected = m.id === selectedId;
            return (
              <button
                key={m.id}
                type="button"
                role="option"
                aria-selected={isSelected}
                onClick={() => {
                  onSelect(m.id);
                  setOpen(false);
                }}
                className={cn(
                  "flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-accent",
                  isSelected && "bg-accent",
                )}
              >
                <Check
                  className={cn(
                    "mt-0.5 h-3.5 w-3.5 shrink-0 text-primary",
                    !isSelected && "opacity-0",
                  )}
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-foreground">
                    {m.display_name}
                  </span>
                  <span className="block truncate text-xxs text-muted-foreground">
                    {[m.provider, m.model_name].filter(Boolean).join(" · ")}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};

/** One proposed flow, with what it contains and what had to be adjusted. */
const PlanCard = ({
  spec,
  built,
  onCreate,
  creating,
  isLatest,
}: {
  spec: GenerateFlowResult;
  built: BuiltFlow;
  onCreate: () => void;
  creating: boolean;
  isLatest: boolean;
}): JSX.Element => {
  const nodes = built.nodes.map((n: any) => ({
    id: n.id,
    label: n.data?.node?.display_name || n.data?.type || n.id,
  }));
  const labelById = new Map(nodes.map((n) => [n.id, n.label]));
  const edges = built.edges.map((e: any) => ({
    id: e.id,
    from: labelById.get(e.source) ?? e.source,
    to: labelById.get(e.target) ?? e.target,
  }));
  const warnings = [...spec.warnings, ...built.dropped];

  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card">
      <div className="border-b border-border bg-primary/5 px-4 py-3">
        <p className="truncate text-sm font-semibold text-foreground">
          {spec.agent_name}
        </p>
        {spec.description && (
          <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">
            {spec.description}
          </p>
        )}
      </div>

      <div className="px-4 py-3">
        <p className="text-xxs font-semibold uppercase tracking-wider text-muted-foreground">
          {nodes.length} component{nodes.length === 1 ? "" : "s"}
        </p>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {nodes.map((n) => (
            <span
              key={n.id}
              className="rounded-md border border-border bg-background px-2 py-1 text-xs text-foreground"
            >
              {n.label}
            </span>
          ))}
        </div>

        <p className="mt-4 text-xxs font-semibold uppercase tracking-wider text-muted-foreground">
          {edges.length} connection{edges.length === 1 ? "" : "s"}
        </p>
        {edges.length ? (
          <ul className="mt-2 space-y-1">
            {edges.map((e) => (
              <li
                key={e.id}
                className="flex items-center gap-1.5 text-xs text-muted-foreground"
              >
                <span className="text-foreground">{e.from}</span>
                <ArrowRight className="h-3 w-3 shrink-0 text-primary" />
                <span className="text-foreground">{e.to}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-xs text-muted-foreground">
            None — you&apos;ll wire these up on the canvas.
          </p>
        )}

        {spec.reasoning && (
          <p className="mt-4 border-l-2 border-border pl-3 text-xs italic text-muted-foreground">
            {spec.reasoning}
          </p>
        )}

        {warnings.length > 0 && (
          <div className="mt-4 rounded-lg border border-border bg-muted/40 px-3 py-2">
            <p className="flex items-center gap-1.5 text-xxs font-semibold uppercase tracking-wider text-muted-foreground">
              <TriangleAlert className="h-3.5 w-3.5" />
              Adjusted while building
            </p>
            <ul className="mt-1.5 space-y-1">
              {warnings.map((w, i) => (
                <li key={i} className="text-xs text-muted-foreground">
                  {w}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-3">
        <span className="text-xxs text-muted-foreground">
          {isLatest
            ? "Ask for a change, or create it."
            : "An earlier version of this flow."}
        </span>
        <button
          type="button"
          onClick={onCreate}
          disabled={creating || built.nodes.length === 0}
          className="flex shrink-0 items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-50"
        >
          {creating ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Check className="h-4 w-4" />
          )}
          Create agent
        </button>
      </div>
    </div>
  );
};

export default function ComposerPage(): JSX.Element {
  const [prompt, setPrompt] = useState("");
  const [modelId, setModelId] = useState<string>(() => readStoredModelId());
  const [turns, setTurns] = useState<Turn[]>(() => readStoredTurns());
  const [creatingId, setCreatingId] = useState<string | null>(null);

  const inputRef = useRef<HTMLTextAreaElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const navigate = useCustomNavigate();
  const addAgent = useAddAgent();
  const generateFlow = useGenerateFlow();
  const userData = useAuthStore((s) => s.userData);
  const setErrorData = useAlertStore((s) => s.setErrorData);
  const setSuccessData = useAlertStore((s) => s.setSuccessData);
  const myCollectionId = useFolderStore((s) => s.myCollectionId);

  const types = useTypesStore((s) => s.types);
  const templates = useTypesStore((s) => s.templates);
  // The Composer is reachable without passing through the builder, so the
  // component registry may not be loaded yet. Same guard the builder uses.
  useGetTypes({ enabled: Object.keys(types ?? {}).length <= 0 });

  const {
    data: models = [],
    isLoading: modelsLoading,
    isError: modelsFailed,
    refetch: refetchModels,
  } = useCopilotModels(true);

  useEffect(() => {
    if (!models.length) return;
    if (models.some((m) => m.id === modelId)) return;
    setModelId(models[0].id);
  }, [models, modelId]);

  const selectModel = useCallback((id: string) => {
    setModelId(id);
    writeStoredModelId(id);
  }, []);

  useEffect(() => writeStoredTurns(turns), [turns]);
  useEffect(() => () => abortRef.current?.abort(), []);

  /** The catalogue handed to the model, derived from this deployment's registry. */
  const catalog = useMemo<ComposerComponent[]>(() => {
    const out: ComposerComponent[] = [];
    for (const [type, component] of Object.entries(
      (templates ?? {}) as Record<string, APIClassType>,
    )) {
      const category = (types ?? {})[type];
      if (!category || !BUILDABLE_CATEGORIES.has(category)) continue;
      const outputs = componentOutputs(component);
      const inputs = connectableInputs(component);
      // A component with no output and no connectable input cannot take part in
      // a graph, so offering it only invites an edge that gets dropped.
      if (!outputs.length && !inputs.length) continue;
      out.push({
        type,
        display_name: component.display_name ?? type,
        description: component.description ?? "",
        category,
        outputs,
        inputs,
      });
    }
    return out.sort((a, b) => a.type.localeCompare(b.type));
  }, [templates, types]);

  /**
   * Materialise every stored plan against the CURRENT registry.
   *
   * Rebuilding rather than storing means a plan restored after a reload is
   * re-validated: if a component was removed from the deployment in between,
   * the card says so instead of offering a flow that can no longer be built.
   */
  const builtByTurn = useMemo(() => {
    const map = new Map<string, BuiltFlow>();
    if (!Object.keys(templates ?? {}).length) return map;
    for (const t of turns) {
      if (t.role !== "assistant" || !t.spec) continue;
      try {
        map.set(t.id, buildFlowFromSpec(t.spec.nodes, t.spec.edges, templates));
      } catch {
        /* A plan that cannot be materialised simply shows no card. */
      }
    }
    return map;
  }, [turns, templates]);

  const typesReady = Object.keys(templates ?? {}).length > 0;
  const noModels = !modelsLoading && !modelsFailed && models.length === 0;
  const canGenerate =
    Boolean(prompt.trim()) &&
    Boolean(modelId) &&
    typesReady &&
    catalog.length > 0 &&
    !generateFlow.isPending &&
    !creatingId;

  const handleGenerate = useCallback(
    async (text?: string) => {
      const content = (text ?? prompt).trim();
      if (!content || generateFlow.isPending || !modelId || !catalog.length)
        return;

      // Snapshot the transcript BEFORE appending this prompt — the backend
      // receives the prior turns plus the new prompt separately.
      const history: ComposerTurn[] = turns
        .map((t): ComposerTurn | null => {
          if (t.role === "user") return { role: "user", content: t.text };
          if (t.spec)
            return { role: "assistant", content: specToHistoryContent(t.spec) };
          return null;
        })
        .filter((t): t is ComposerTurn => t !== null);

      const userTurn: Turn = { id: newId(), role: "user", text: content };
      setTurns((prev) => [...prev, userTurn]);
      setPrompt("");

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const spec = await generateFlow.mutateAsync({
          prompt: content,
          model_id: modelId,
          components: catalog,
          history,
          signal: controller.signal,
        });
        setTurns((prev) => [
          ...prev,
          {
            id: newId(),
            role: "assistant",
            text: spec.agent_name,
            spec,
          },
        ]);
      } catch (e: any) {
        if (controller.signal.aborted) return;
        const detail = e?.response?.data?.detail;
        const message =
          typeof detail === "string" && detail
            ? detail
            : (e?.message ?? "Please try again.");
        // Recorded in the transcript rather than only as a toast, so the failed
        // attempt stays next to the prompt that caused it.
        setTurns((prev) => [
          ...prev,
          { id: newId(), role: "assistant", text: "", error: message },
        ]);
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [prompt, modelId, catalog, turns, generateFlow],
  );

  const handleCreate = useCallback(
    async (turn: Turn) => {
      const built = builtByTurn.get(turn.id);
      if (!turn.spec || !built || creatingId) return;
      setCreatingId(turn.id);
      try {
        const agent: any = {
          name: turn.spec.agent_name || "Generated Agent",
          description: turn.spec.description || "",
          data: {
            nodes: built.nodes,
            edges: built.edges,
            viewport: { x: 0, y: 0, zoom: 1 },
          },
        };
        const id = await addAgent({ agent });
        if (id) {
          setSuccessData({
            title: `Created "${agent.name}" — opening builder…`,
          });
          navigate(`/agent/${id}/folder/${myCollectionId ?? ""}`);
        }
      } catch (e: any) {
        // useAddAgent raises a sentinel when the user has no project yet; it has
        // already redirected them to create one, so a toast on top is noise.
        if (e?.message === "__PROJECT_CREATION_REQUIRED__") return;
        setErrorData({
          title: "Could not create the agent",
          list: [
            e?.response?.data?.detail ?? e?.message ?? "Please try again.",
          ],
        });
      } finally {
        setCreatingId(null);
      }
    },
    [
      builtByTurn,
      creatingId,
      addAgent,
      navigate,
      myCollectionId,
      setSuccessData,
      setErrorData,
    ],
  );

  const startNewSession = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setTurns([]);
    setPrompt("");
    inputRef.current?.focus();
  }, []);

  // Auto-grow the prompt box.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [prompt]);

  // Keep the newest turn in view.
  useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [turns, generateFlow.isPending]);

  /**
   * A name to greet, not an identifier to echo.
   *
   * `username` is an email on this deployment, so greeting with it verbatim
   * produced "Hey Testing123@gmail.com". Take the part before the "@", split
   * the usual separators, and title-case: "jane.doe@corp.com" -> "Jane Doe".
   * `display_name` is preferred when the backend supplies one; it is not on
   * the frontend `Users` type yet, hence the cast rather than a type change.
   */
  const displayName = useMemo(() => {
    const raw = String(
      (userData as any)?.display_name || userData?.username || "",
    ).trim();
    if (!raw) return "there";
    const local = raw.includes("@") ? raw.split("@")[0] : raw;
    const words = local
      .split(/[._\-\s]+/)
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1));
    return words.length ? words.join(" ") : "there";
  }, [userData]);

  const hasConversation = turns.length > 0;
  const lastAssistantId = [...turns]
    .reverse()
    .find((t) => t.role === "assistant" && t.spec)?.id;

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-background">
      {hasConversation && (
        <div className="flex shrink-0 items-center justify-between border-b border-border px-6 py-2.5">
          <span className="flex items-center gap-2 text-sm font-medium text-foreground">
            <Sparkles className="h-4 w-4 text-primary" />
            Build with AI
          </span>
          <button
            type="button"
            onClick={startNewSession}
            className="flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <SquarePen className="h-3.5 w-3.5" />
            New chat
          </button>
        </div>
      )}

      <div ref={scrollRef} className="flex-1 overflow-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col px-6 py-8">
          {!hasConversation && (
            <>
              <div className="flex flex-col items-center text-center">
                <span className="flex h-16 w-16 items-center justify-center rounded-2xl bg-primary/10 text-primary ring-1 ring-primary/25">
                  <Sparkles className="h-8 w-8" />
                </span>
                <h1 className="mt-5 text-2xl font-semibold tracking-tight text-foreground md:text-3xl">
                  Hey {displayName}, what should we build?
                </h1>
                <p className="mt-2 max-w-xl text-sm text-muted-foreground">
                  Describe the agent in plain English. I&apos;ll design the flow
                  from the components in this builder, show you the plan before
                  anything is created — and you can keep refining it.
                </p>
              </div>

              <div className="mt-8 grid w-full grid-cols-1 gap-2.5 sm:grid-cols-2">
                {EXAMPLES.map((ex) => (
                  <button
                    key={ex}
                    type="button"
                    disabled={!typesReady || !modelId}
                    onClick={() => handleGenerate(ex)}
                    className="group rounded-xl border border-border bg-card px-4 py-3 text-left text-sm text-foreground transition-all hover:-translate-y-0.5 hover:border-primary/50 hover:shadow-md disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:translate-y-0 disabled:hover:shadow-none"
                  >
                    <span className="flex items-start gap-2">
                      <Workflow className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
                      <span className="flex-1">{ex}</span>
                      <ArrowRight className="mt-0.5 h-4 w-4 shrink-0 opacity-0 transition-all group-hover:translate-x-1 group-hover:opacity-100" />
                    </span>
                  </button>
                ))}
              </div>
            </>
          )}

          {/* ── Transcript ── */}
          <div className="flex flex-col gap-4">
            {turns.map((turn) => {
              if (turn.role === "user") {
                return (
                  <div key={turn.id} className="flex justify-end">
                    <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-tr-sm bg-primary px-3.5 py-2.5 text-sm text-primary-foreground">
                      {turn.text}
                    </div>
                  </div>
                );
              }
              if (turn.error) {
                return (
                  <div
                    key={turn.id}
                    className="flex items-start gap-2 rounded-xl border border-destructive/40 bg-destructive/5 px-3.5 py-2.5 text-sm text-foreground"
                  >
                    <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
                    <span>{turn.error}</span>
                  </div>
                );
              }
              const built = builtByTurn.get(turn.id);
              if (!turn.spec || !built) return null;
              return (
                <PlanCard
                  key={turn.id}
                  spec={turn.spec}
                  built={built}
                  creating={creatingId === turn.id}
                  isLatest={turn.id === lastAssistantId}
                  onCreate={() => handleCreate(turn)}
                />
              );
            })}

            {generateFlow.isPending && (
              <div className="flex items-center gap-2.5 rounded-xl border border-border bg-card px-4 py-4 text-sm text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin text-primary" />
                Designing your flow…
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ── Composer input ── */}
      <div className="shrink-0 border-t border-border bg-background px-6 pb-5 pt-3">
        <div className="mx-auto w-full max-w-3xl">
          {!typesReady && (
            <p className="mb-2 flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              Loading the component library…
            </p>
          )}
          {noModels && (
            <p className="mb-2 flex items-start gap-2 text-xs text-muted-foreground">
              <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              No LLM is available to you yet. Onboard one in the Model Catalogue
              to generate flows.
            </p>
          )}
          {modelsFailed && (
            <p className="mb-2 flex items-center gap-2 text-xs text-muted-foreground">
              <TriangleAlert className="h-3.5 w-3.5 shrink-0 text-destructive" />
              Couldn&apos;t load the model list.
              <button
                type="button"
                onClick={() => refetchModels()}
                className="inline-flex items-center gap-1 font-medium text-primary underline"
              >
                <RefreshCw className="h-3 w-3" />
                Retry
              </button>
            </p>
          )}

          <div className="flex items-end gap-2 rounded-2xl border border-border bg-card px-3 py-2 transition-shadow focus-within:border-primary/60 focus-within:shadow-md">
            <textarea
              ref={inputRef}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleGenerate();
                }
              }}
              disabled={generateFlow.isPending || Boolean(creatingId)}
              rows={1}
              placeholder={
                hasConversation
                  ? "Ask for a change — e.g. add a guardrail…"
                  : "Describe the agent you want to build…"
              }
              className="max-h-44 min-h-[32px] flex-1 resize-none overflow-y-auto bg-transparent px-1 py-1.5 text-sm text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
            />
            <button
              type="button"
              onClick={() => handleGenerate()}
              disabled={!canGenerate}
              aria-label="Generate flow"
              className="mb-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground transition-colors hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-40"
            >
              {generateFlow.isPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ArrowUp className="h-4 w-4" />
              )}
            </button>
          </div>

          <div className="mt-2 flex items-center justify-between gap-3">
            <ModelPicker
              models={models}
              selectedId={modelId}
              onSelect={selectModel}
              disabled={modelsLoading || models.length === 0}
            />
            <span className="text-xxs text-muted-foreground">
              {catalog.length > 0
                ? `${catalog.length} components available`
                : "Loading components…"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
