import PwcLogo from "@/assets/pwc-logo.svg?react";
import type { LoadingComponentProps } from "../../../types/components";

/**
 * The loading indicator for the whole of AgentFabric.
 *
 * Every loading state routes through here -- LoadingPage, CustomLoader, the
 * route guards and AppInitPage all render this component rather than a spinner
 * of their own -- so the brand only has to be correct in one place.
 *
 * `remSize` is accepted and ignored, as it was before: callers pass 30 or 50
 * and the loader is a fixed size regardless. Honouring it would resize the mark
 * per call site, which is the opposite of what a brand mark wants.
 */
export default function LoadingComponent(_: LoadingComponentProps): JSX.Element {
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-3"
    >
      <PwcLogo
        width={96}
        height={73}
        aria-hidden="true"
        className="animate-pulse"
      />
      {/* role="status" with no text announces nothing. Visible only to
          screen readers, so the mark still stands alone. */}
      <span className="sr-only">Loading…</span>
    </div>
  );
}
