/**
 * The component stack of the most recent render crash.
 *
 * WHY THIS EXISTS AT ALL. `react-error-boundary` hands the fallback component
 * only `error` and `resetErrorBoundary`. The component stack — the one part of
 * a React render error that names YOUR code — arrives separately, in the
 * boundary's `onError`, and is thrown away unless something catches it.
 *
 * That matters because a Radix or React invariant throws inside the vendor
 * chunk, so `error.stack` is entirely `chunk-GSKIDCVT.js` frames: renderWithHooks,
 * beginWork, workLoopSync. Perfectly accurate and completely useless for
 * finding the file. The component stack says `at CategoryDisclosure (...)`.
 *
 * A module-level slot rather than context or state: it is written once, during
 * an error, and read once, by the fallback that renders immediately after. A
 * provider would be more machinery for a value with exactly one writer and one
 * reader, and state would need to exist above the boundary that is currently
 * failing.
 */

let lastComponentStack: string | null = null;

export function setLastComponentStack(stack: string | null | undefined): void {
  lastComponentStack = stack ?? null;
}

export function getLastComponentStack(): string | null {
  return lastComponentStack;
}
