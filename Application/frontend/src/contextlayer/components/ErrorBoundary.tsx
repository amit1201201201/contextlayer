import { Component, type ErrorInfo, type ReactNode } from 'react'
import { CircleAlert, RotateCcw } from 'lucide-react'

/**
 * Contain a render crash to the part of the screen that crashed.
 *
 * **React unmounts the WHOLE tree when a render throws and nothing catches it.**
 * There was no boundary anywhere in this app, so a single bad frame — one
 * undefined read inside one panel — replaced the entire page with white. The
 * user sees the app disappear, there is nothing on screen to report, and the
 * cause is a console message they were never asked to look at.
 *
 * That failure mode is indistinguishable from a hang, a logout, or a dead
 * server, which is why it is worth catching even when the underlying bug is
 * rare: the difference between "this panel broke, here is why" and a white
 * page is the difference between a bug report and a shrug.
 *
 * Deliberately NOT a retry loop. A boundary that re-renders the same broken
 * subtree on a timer spins forever; `reset` is a person deciding to try again,
 * usually after the data behind it changed.
 */
export class ErrorBoundary extends Component<
  { children: ReactNode; label?: string; onReset?: () => void },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // The component stack is what names the culprit, and it is not on the
    // Error. Logged rather than shown: a stack on screen helps nobody read it.
    console.error(`[${this.props.label ?? 'panel'}] render failed`, error, info.componentStack)
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    return (
      <div className="grid place-items-center rounded-2xl border border-danger/25 bg-danger/[0.04] p-8">
        <div className="max-w-[52ch] text-center">
          <CircleAlert size={18} className="mx-auto text-danger" />
          <div className="mt-2 text-[13px] font-semibold text-ink-800">
            {this.props.label ?? 'This panel'} could not be drawn.
          </div>
          <p className="mt-1.5 text-[12px] leading-relaxed text-ink-600">
            The rest of the page is unaffected. This is a bug — the message below
            is what to report.
          </p>
          <p className="mt-2 break-words rounded-lg bg-ink-900/[0.04] px-3 py-2 text-left font-mono text-[11px] text-ink-700">
            {error.message || String(error)}
          </p>
          <button
            type="button"
            className="btn btn-light mt-3 !py-1 !text-[11.5px]"
            onClick={() => {
              this.setState({ error: null })
              this.props.onReset?.()
            }}
          >
            <RotateCcw size={12} /> Try again
          </button>
        </div>
      </div>
    )
  }
}
