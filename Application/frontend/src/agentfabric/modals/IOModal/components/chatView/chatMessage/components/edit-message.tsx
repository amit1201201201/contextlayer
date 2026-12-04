import Markdown from "react-markdown";
import rehypeMathjax from "rehype-mathjax";
import remarkGfm from "remark-gfm";
import { EMPTY_OUTPUT_SEND_MESSAGE } from "@/constants/constants";
import { preprocessChatMessage } from "@/utils/markdownUtils";
import { cn } from "@/utils/utils";
import CodeTabsComponent from "../../../../../../components/core/codeTabsComponent";

type MarkdownFieldProps = {
  chat: any;
  isEmpty: boolean;
  chatMessage: string;
  editedFlag: React.ReactNode;
  isAudioMessage?: boolean;
};

export const MarkdownField = ({
  chat,
  isEmpty,
  chatMessage,
  editedFlag,
  isAudioMessage,
}: MarkdownFieldProps) => {
  // Process the chat message to handle <think> tags and clean up tables
  const processedChatMessage = preprocessChatMessage(chatMessage);

  return (
    <div className="w-full items-baseline gap-2">
      <Markdown
        remarkPlugins={[remarkGfm as any]}
        linkTarget="_blank"
        /*
          rehypeRaw IS GONE, AND transformImageUri IS BACK TO THE DEFAULT.
          --------------------------------------------------------------
          The children of this component are the ASSISTANT'S reply, which is
          untrusted input: a model repeats what it is given, and it is given
          tool results, retrieved documents and connected mailboxes.

          rehype-raw promotes raw HTML embedded in markdown into real elements.
          react-markdown only URL-sanitises `a[href]` and `img[src]`, and there
          is no rehype-sanitize in this project, so a reply containing
          `<iframe srcdoc="...">` executed script on this origin -- no user
          action beyond reading the message.

          Without the plugin, HTML in a reply renders as visible text, which is
          the honest outcome for output nobody vouched for. Markdown itself is
          unaffected: headings, lists, tables and code still render, because
          remark parses those before any of this.

          `transformImageUri={(uri) => uri}` replaced react-markdown's built-in
          URI sanitiser with the identity function, re-permitting `javascript:`
          in image sources. Removing the prop restores the default.
        */
        rehypePlugins={[rehypeMathjax as any]}
        className={cn(
          "markdown prose flex w-full max-w-full flex-col items-baseline text-sm font-normal word-break-break-word dark:prose-invert",
          // BODY COPY TAKES THE INK TOKEN, NOT THE BRAND ONE.
          // `--primary` is #D04A02, PwC tangerine — the accent reserved for
          // what a reader should act on. Every agent reply in MarkdownField — the renderer BOTH the Playground and Orchestration Chat use
          // was painted with it, so an entire answer read as one long
          // highlight and nothing inside it could be emphasised further.
          // `--foreground` is #1F1F1F, the design system's ink — "not pure
          // black" by deliberate choice in shared-tokens.css.
          isEmpty ? "text-muted-foreground" : "text-foreground",
        )}
        components={{
          img({ node, src, alt, ...props }) {
            return (
              <img
                src={src}
                alt={alt || "visualization"}
                style={{
                  display: "block",
                  maxWidth: "100%",
                  width: "auto",
                  height: "auto",
                  borderRadius: "8px",
                  boxShadow: "0 2px 8px rgba(0,0,0,0.1)",
                  margin: "12px 0",
                }}
                {...props}
              />
            );
          },
          p({ node, ...props }) {
            // Check if the paragraph contains an img - if so, render as div to avoid invalid nesting
            const hasImg = node?.children?.some(
              (child: any) => child.tagName === "img"
            );
            if (hasImg) {
              return (
                <div className="w-full max-w-full my-1.5 last:mb-0 first:mt-0">
                  {props.children}
                </div>
              );
            }
            return (
              <p className="w-fit max-w-full my-1.5 last:mb-0 first:mt-0">
                {props.children}
              </p>
            );
          },
          ol({ node, ...props }) {
            return <ol className="max-w-full">{props.children}</ol>;
          },
          ul({ node, ...props }) {
            return <ul className="max-w-full mb-2">{props.children}</ul>;
          },
          pre({ node, ...props }) {
            return <>{props.children}</>;
          },
          hr({ node, ...props }) {
            return <hr className="w-full mt-3 mb-5 border-border" {...props} />;
          },
          h3({ node, ...props }) {
            return <h3 className={cn("mt-4", props.className)} {...props} />;
          },
          table: ({ node, ...props }) => {
            return (
              <div className="max-w-full overflow-hidden rounded-md border bg-muted">
                <div className="max-h-[600px] w-full overflow-auto p-4">
                  <table className="!my-0 w-full">{props.children}</table>
                </div>
              </div>
            );
          },
          code: ({ node, inline, className, children, ...props }) => {
            let content = children as string;
            if (
              Array.isArray(children) &&
              children.length === 1 &&
              typeof children[0] === "string"
            ) {
              content = children[0] as string;
            }
            if (typeof content === "string") {
              if (content.length) {
                if (content[0] === "▍") {
                  return <span className="form-modal-markdown-span"></span>;
                }

                // Specifically handle <think> tags that were wrapped in backticks
                if (content === "<think>" || content === "</think>") {
                  return <span>{content}</span>;
                }
              }

              const match = /language-(\w+)/.exec(className || "");

              return !inline ? (
                <CodeTabsComponent
                  language={(match && match[1]) || ""}
                  code={String(content).replace(/\n$/, "")}
                />
              ) : (
                <code className={className} {...props}>
                  {content}
                </code>
              );
            }
          },
        }}
      >
        {isEmpty && !chat.stream_url
          ? EMPTY_OUTPUT_SEND_MESSAGE
          : processedChatMessage}
      </Markdown>
      {editedFlag}
    </div>
  );
};
