import {
  ArrowUp,
  Check,
  ChevronDown,
  Loader2,
  RefreshCw,
  Sparkles,
  SquarePen,
  TriangleAlert,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  type CopilotMessage,
  type CopilotModel,
  useCopilotChat,
  useCopilotModels,
} from "@/controllers/API/queries/copilot/use-copilot-chat";
import useAgentStore from "@/stores/agentStore";
import { cn } from "@/utils/utils";

/* The chosen model outlives the panel, the agent and the tab: someone who
   picked GPT-4o on Monday should not be re-picking it on Tuesday. Per browser,
   not per server, because it is a preference and not a permission -- the
   backend re-checks the id against what the user may actually run. */
const MODEL_STORAGE_KEY = "agentfabric.copilot.model-id";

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
    /* Private windows and blocked site data are not an error worth surfacing. */
  }
};

/* THE MARK.
 *
 * A sparkle -- the convention every assistant surface now shares -- drawn from
 * the same lucide set as the rest of the builder rather than as a bespoke SVG.
 * The previous mark was a hand-rolled hex network whose gradients were baked-in
 * hexes, so it stayed dark-on-dark when the app was in light mode. This one
 * inherits `currentColor`, which is what lets a single component sit correctly
 * on the brand fill of the launcher and on the tinted chip in the header.
 */
const CopilotMark = ({ className }: { className?: string }): JSX.Element => (
  <Sparkles className={cn("h-4 w-4", className)} strokeWidth={2} />
);

const SUGGESTIONS = [
  "How do I add a model to this agent?",
  "Explain what this flow does",
  "Help me build a RAG pipeline",
  "How do I connect an MCP server?",
];

interface ChatTurn {
  role: "user" | "assistant";
  content: string;
  /** Set on an assistant turn that is an error, so it renders as one. */
  error?: boolean;
}

/* Assistant replies are Markdown; this themes them for a narrow bubble. */
const AssistantMarkdown = ({ content }: { content: string }): JSX.Element => (
  <Markdown
    remarkPlugins={[remarkGfm]}
    linkTarget="_blank"
    className={
      "text-sm leading-relaxed break-words " +
      "[&>*:first-child]:mt-0 [&>*:last-child]:mb-0 " +
      "[&_p]:my-1.5 " +
      "[&_h1]:mb-1 [&_h1]:mt-2 [&_h1]:text-sm [&_h1]:font-semibold " +
      "[&_h2]:mb-1 [&_h2]:mt-2 [&_h2]:text-sm [&_h2]:font-semibold " +
      "[&_h3]:mb-1 [&_h3]:mt-2 [&_h3]:text-[13px] [&_h3]:font-semibold " +
      "[&_ul]:my-1.5 [&_ul]:list-disc [&_ul]:pl-4 " +
      "[&_ol]:my-1.5 [&_ol]:list-decimal [&_ol]:pl-4 [&_li]:my-0.5 " +
      "[&_strong]:font-semibold " +
      "[&_a]:text-primary [&_a]:underline " +
      "[&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:py-0.5 [&_code]:text-[12px] " +
      "[&_pre]:my-2 [&_pre]:overflow-x-auto [&_pre]:rounded-md [&_pre]:bg-muted [&_pre]:p-2 " +
      "[&_table]:my-2 [&_table]:w-full [&_th]:border [&_th]:border-border [&_th]:px-2 [&_th]:py-1 " +
      "[&_td]:border [&_td]:border-border [&_td]:px-2 [&_td]:py-1"
    }
  >
    {content}
  </Markdown>
);

/**
 * Model picker for the copilot.
 *
 * Rendered inline rather than through the Radix `Select` portal on purpose:
 * the panel is a fixed overlay above a ReactFlow canvas, and an inline
 * dropdown cannot lose a z-index argument with either of them.
 */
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
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKey, true);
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
        title={
          selected
            ? `Copilot model: ${selected.display_name}`
            : "Choose a model"
        }
        className="-ml-1 flex max-w-[190px] items-center gap-1 rounded-md px-1 py-0.5 text-xxs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60"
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
          className="absolute left-0 top-full z-10 mt-1.5 max-h-64 w-[268px] overflow-auto rounded-lg border border-border bg-popover p-1 shadow-xl"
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

/**
 * Agent Copilot — a context-aware assistant overlay for the Agent Builder.
 *
 * Reads the current flow (nodes, edges, agent name) from the agent store and
 * relays the conversation to `/api/copilot/chat`. It only ever READS the flow;
 * it never mutates the canvas. The model it runs on is chosen by the user from
 * the LLMs onboarded on the platform and visible to them.
 */
export default function AgentCopilot(): JSX.Element {
  const [open, setOpen] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [messages, setMessages] = useState<ChatTurn[]>([]);
  const [modelId, setModelId] = useState<string>(() => readStoredModelId());
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const nodes = useAgentStore((s) => s.nodes);
  const edges = useAgentStore((s) => s.edges);
  const currentAgent = useAgentStore((s) => s.currentAgent);

  const copilotChat = useCopilotChat();
  // Only fetched once the panel is opened — the builder should not pay for a
  // request nobody asked for.
  const {
    data: models = [],
    isLoading: modelsLoading,
    isError: modelsFailed,
    refetch: refetchModels,
  } = useCopilotModels(open);

  /* Reconcile the stored choice with what the user may actually run today.
     A model can be deactivated, unshared or deleted between sessions, so a
     remembered id that is no longer in the list falls back to the first. */
  useEffect(() => {
    if (!models.length) return;
    if (models.some((m) => m.id === modelId)) return;
    setModelId(models[0].id);
  }, [models, modelId]);

  const selectModel = useCallback((id: string) => {
    setModelId(id);
    writeStoredModelId(id);
  }, []);

  /* A compact, human-readable summary of the canvas for the LLM. */
  const buildFlowContext = useCallback(() => {
    const nameById = new Map<string, string>();
    const nodeSummaries = (nodes ?? []).map((n: any) => {
      const display =
        n?.data?.node?.display_name || n?.data?.type || n?.id || "node";
      nameById.set(n.id, display);
      return { id: n.id, name: display, type: n?.data?.type ?? "" };
    });
    const edgeSummaries = (edges ?? []).map((e: any) => {
      const src = nameById.get(e.source) ?? e.source;
      const tgt = nameById.get(e.target) ?? e.target;
      return `${src} -> ${tgt}`;
    });
    return {
      agent_name: currentAgent?.name ?? "",
      description: currentAgent?.description ?? "",
      nodes: nodeSummaries,
      edges: edgeSummaries,
    };
  }, [nodes, edges, currentAgent]);

  const handleSend = useCallback(
    async (text?: string) => {
      const content = (text ?? prompt).trim();
      if (!content || copilotChat.isPending || !modelId) return;

      const nextMessages: ChatTurn[] = [...messages, { role: "user", content }];
      setMessages(nextMessages);
      setPrompt("");

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const result = await copilotChat.mutateAsync({
          messages: nextMessages.map(({ role, content: c }) => ({
            role,
            content: c,
          })) as CopilotMessage[],
          model_id: modelId,
          flow: buildFlowContext(),
          signal: controller.signal,
        });
        setMessages((prev) => [
          ...prev,
          { role: "assistant", content: result.reply },
        ]);
      } catch (e: any) {
        // An abort is the user moving on, not a failure to report.
        if (controller.signal.aborted) return;
        const detail = e?.response?.data?.detail;
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            error: true,
            content:
              typeof detail === "string" && detail
                ? detail
                : "Sorry, I couldn't reach the copilot service. Please try again.",
          },
        ]);
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [prompt, messages, modelId, copilotChat, buildFlowContext],
  );

  const closePanel = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setOpen(false);
  }, []);

  const startNewChat = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setMessages([]);
    setPrompt("");
    inputRef.current?.focus();
  }, []);

  // Drop any in-flight request if the builder unmounts under us.
  useEffect(() => () => abortRef.current?.abort(), []);

  // Keep the latest message in view.
  useEffect(() => {
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, copilotChat.isPending]);

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  const hasConversation = messages.length > 0;
  const noModels = !modelsLoading && !modelsFailed && models.length === 0;
  const canSend = Boolean(modelId) && !copilotChat.isPending;

  const modelNotice = useMemo(() => {
    if (modelsLoading) {
      return (
        <div className="flex items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xxs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading the models available to you…
        </div>
      );
    }
    if (modelsFailed) {
      return (
        <div className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-xxs text-foreground">
          <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
          <span className="flex-1">
            Couldn&apos;t load the model list.
            <button
              type="button"
              onClick={() => refetchModels()}
              className="ml-1 inline-flex items-center gap-1 font-medium text-primary underline"
            >
              <RefreshCw className="h-3 w-3" />
              Retry
            </button>
          </span>
        </div>
      );
    }
    if (noModels) {
      return (
        <div className="flex items-start gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xxs text-muted-foreground">
          <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            No LLM is available to you yet. Onboard one in the Model Catalogue —
            or ask an admin to share one — and it will show up here.
          </span>
        </div>
      );
    }
    return null;
  }, [modelsLoading, modelsFailed, noModels, refetchModels]);

  return (
    <>
      {/* ─── Launcher ─── */}
      {!open && (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="Open Agent Copilot"
          className="fixed bottom-24 right-6 z-40 flex h-14 w-14 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-lg ring-1 ring-primary/30 transition-all duration-200 hover:scale-105 hover:bg-primary-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
        >
          <CopilotMark className="h-6 w-6" />
        </button>
      )}

      {/* ─── Panel ─── */}
      {open && (
        <div className="fixed bottom-24 right-6 z-50 flex h-[560px] max-h-[calc(100vh-140px)] w-[400px] max-w-[calc(100vw-32px)] flex-col overflow-hidden rounded-2xl border border-border bg-card shadow-2xl">
          {/* Header */}
          <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border bg-primary/5 px-4 py-3">
            <div className="flex min-w-0 items-center gap-2.5">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary ring-1 ring-primary/25">
                <CopilotMark className="h-[18px] w-[18px]" />
              </span>
              <div className="min-w-0">
                <p className="text-sm font-semibold text-foreground">
                  Agent Copilot
                </p>
                <ModelPicker
                  models={models}
                  selectedId={modelId}
                  onSelect={selectModel}
                  disabled={modelsLoading || models.length === 0}
                />
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-0.5">
              {hasConversation && (
                <button
                  type="button"
                  onClick={startNewChat}
                  aria-label="New chat"
                  title="New chat"
                  className="flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <SquarePen className="h-4 w-4" />
                </button>
              )}
              <button
                type="button"
                onClick={closePanel}
                aria-label="Close copilot"
                className="flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          {/* Body */}
          <div
            ref={scrollRef}
            className="flex flex-1 flex-col gap-4 overflow-auto p-4"
          >
            <div className="flex items-start gap-2.5">
              <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
                <CopilotMark className="h-4 w-4" />
              </span>
              <div className="rounded-2xl rounded-tl-sm border border-border bg-background px-3.5 py-2.5 text-sm text-foreground">
                Hi! I&apos;m your Agent Copilot. I can help you design, connect
                and debug this agent. What would you like to build?
              </div>
            </div>

            {modelNotice}

            {!hasConversation && !noModels && (
              <div className="flex flex-col gap-2">
                <p className="text-xxs font-semibold uppercase tracking-wider text-muted-foreground">
                  Try asking
                </p>
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    disabled={!canSend}
                    onClick={() => handleSend(s)}
                    className="rounded-xl border border-border bg-background px-3.5 py-2.5 text-left text-sm text-foreground transition-all hover:border-primary/50 hover:bg-primary/5 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    {s}
                  </button>
                ))}
              </div>
            )}

            {messages.map((m, i) =>
              m.role === "user" ? (
                <div key={i} className="flex justify-end">
                  <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-tr-sm bg-primary px-3.5 py-2.5 text-sm text-primary-foreground">
                    {m.content}
                  </div>
                </div>
              ) : (
                <div key={i} className="flex items-start gap-2.5">
                  <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
                    <CopilotMark className="h-4 w-4" />
                  </span>
                  <div
                    className={cn(
                      "max-w-[85%] rounded-2xl rounded-tl-sm border px-3.5 py-2.5 text-sm",
                      m.error
                        ? "border-destructive/40 bg-destructive/5 text-foreground"
                        : "border-border bg-background text-foreground",
                    )}
                  >
                    {m.error ? (
                      m.content
                    ) : (
                      <AssistantMarkdown content={m.content} />
                    )}
                  </div>
                </div>
              ),
            )}

            {copilotChat.isPending && (
              <div className="flex items-start gap-2.5">
                <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
                  <CopilotMark className="h-4 w-4" />
                </span>
                <div className="flex items-center gap-2 rounded-2xl rounded-tl-sm border border-border bg-background px-3.5 py-2.5 text-sm text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Thinking…
                </div>
              </div>
            )}
          </div>

          {/* Input */}
          <div className="shrink-0 border-t border-border p-3">
            <div className="flex items-end gap-2 rounded-xl border border-border bg-background p-2 transition-shadow focus-within:border-primary/60">
              <textarea
                ref={inputRef}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    handleSend();
                  }
                }}
                disabled={copilotChat.isPending || noModels}
                rows={1}
                placeholder={
                  noModels ? "No model available" : "Ask the copilot…"
                }
                className="max-h-28 min-h-[36px] flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
              />
              <button
                type="button"
                onClick={() => handleSend()}
                disabled={!prompt.trim() || !canSend}
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground transition-all hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-40"
                aria-label="Send"
              >
                {copilotChat.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ArrowUp className="h-4 w-4" />
                )}
              </button>
            </div>
            <p className="mt-1.5 text-center text-xxs text-muted-foreground">
              Copilot is aware of your current flow. Press Enter to send.
            </p>
          </div>
        </div>
      )}
    </>
  );
}
