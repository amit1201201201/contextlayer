import { XCircle } from "lucide-react";
import type { crashComponentPropsType } from "../../../types/components";
import { Button } from "../../ui/button";
import { Card, CardContent, CardFooter, CardHeader } from "../../ui/card";
import { getLastComponentStack } from "./lastCrash";

/**
 * The crash screen — and the error it is crashing about.
 *
 * IT USED TO SAY NOTHING AND RECORD NOTHING. This component already received
 * `error` and never rendered it, and the boundary in `AppWrapperPage` had no
 * `onError`, so a crash produced one sentence — "Sorry, we found an unexpected
 * error!" — and a Refresh button. Whatever actually threw was discarded.
 *
 * That is the worst possible moment to withhold information. Nobody can report
 * a bug they cannot see, and the person most able to fix it is usually the one
 * looking at the screen. Reproducing it later means guessing which of hundreds
 * of routes and thousands of components threw.
 *
 * IN DEVELOPMENT the message and stack are shown here, so the answer is on
 * screen without opening DevTools. IN PRODUCTION they are not — a stack trace
 * names internal paths and module structure, which is not something to hand to
 * whoever happens to be looking. There it is logged to the console instead,
 * where a support call can ask for it deliberately.
 */
export default function CrashErrorComponent({
  error,
  resetErrorBoundary,
}: crashComponentPropsType): JSX.Element {
  const isDev = Boolean(import.meta.env?.DEV);
  const message = error?.message ?? "No message was attached to the error.";
  // THE FRAME THAT NAMES YOUR CODE. A React or Radix invariant throws
  // inside the vendor chunk, so `error.stack` is all renderWithHooks and
  // beginWork. This is the one that says which component did it.
  const componentStack = getLastComponentStack();

  return (
    <div className="z-50 flex h-screen w-screen items-center justify-center bg-foreground bg-opacity-50">
      <div className="flex h-screen w-screen flex-col bg-background text-start shadow-lg">
        <div className="m-auto grid w-1/2 justify-center gap-5 text-center">
          <Card className="p-8">
            <CardHeader>
              <div className="m-auto">
                <XCircle strokeWidth={1.5} className="h-16 w-16" />
              </div>
              <div>
                <p className="mb-4 text-xl text-foreground">
                  Sorry, we found an unexpected error!
                </p>
              </div>
            </CardHeader>

            {/* THE MESSAGE ALWAYS, THE STACKS ONLY IN DEVELOPMENT.
                Two fixes met here and both had a point. This component always
                RECEIVED `error` and rendered none of it, so every crash in the
                product looked identical -- one sentence, one button, nothing to
                act on, and diagnosing a sidebar crash meant standing up a
                headless browser to reproduce something the boundary already
                held. That argues for showing it.

                But a raw stack is not for an end user, and a minified one tells
                them nothing anyway. So the MESSAGE is always on the page, and
                the component stack and stack trace -- which are the parts that
                actually name the failing component -- stay behind `isDev`.

                `break-words` matters on all of them: a minified stack is one
                very long token, and without it the card grows wider than the
                screen and the message scrolls out of reach. */}
            <CardContent className="text-start">
              <p className="mb-2 break-words font-mono text-sm text-destructive">
                {message ?? error?.message ?? "No error message was reported."}
              </p>

              {isDev && componentStack && (
                <details open>
                  <summary className="cursor-pointer text-xs text-muted-foreground">
                    Component stack (start here)
                  </summary>
                  <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-3 text-left text-[11px] leading-relaxed">
                    {componentStack.trim()}
                  </pre>
                </details>
              )}

              {isDev && error?.stack && (
                <details>
                  <summary className="cursor-pointer text-xs text-muted-foreground">
                    Stack trace
                  </summary>
                  <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-3 text-left text-[11px] leading-relaxed">
                    {error.stack}
                  </pre>
                </details>
              )}

              {isDev && (
                <p className="mt-3 text-xs text-muted-foreground">
                  Stacks are shown because this is a development build.
                </p>
              )}
            </CardContent>

            <CardFooter>
              <div className="m-auto mt-4 flex justify-center gap-2">
                {/* RESET BEFORE RELOAD. `resetErrorBoundary` re-renders the
                    subtree, which recovers from a transient failure without
                    losing everything else on the page. Reloading was the only
                    option offered, and it throws away all in-memory state to
                    recover from what is often one bad render. */}
                <Button variant="outline" onClick={() => resetErrorBoundary(undefined)}>
                  Try again
                </Button>
                <Button onClick={() => window.location.reload()}>
                  Refresh App
                </Button>
              </div>
            </CardFooter>
          </Card>
        </div>
      </div>
    </div>
  );
}
