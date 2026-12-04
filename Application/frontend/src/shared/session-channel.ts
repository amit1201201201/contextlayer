/**
 * Sign out in one tab, sign out in all of them — F16.
 *
 * Two tabs are one session: the cookies are per-origin, so signing out in one
 * has already ended the other's session at the server. Only the SCREEN
 * disagreed. The second tab kept rendering an authenticated shell — menus,
 * data, the lot — until something happened to make it call the API, and only
 * then did it discover it had been signed out. On a dashboard that polls, that
 * is quick; on a page left open, it is indefinite.
 *
 * That is a shared-machine problem before it is a security one. The person who
 * signed out believes they have; the next person at that desk sees a populated
 * screen and reasonably concludes otherwise.
 *
 * ONE CHANNEL FOR ALL THREE APPS, on purpose. The console, Helix and
 * AgentFabric are three entry points on ONE origin sharing ONE cookie jar, so
 * a sign-out in any of them ends the session in all of them. A per-app channel
 * would broadcast that fact only to the app that already knew it.
 *
 * BroadcastChannel does not deliver a message to the context that posted it,
 * so a sender never hears its own sign-out. What it does NOT prevent is the
 * echo: B receives, B clears, B broadcasts, A clears again. `receiving` below
 * is what stops that, and it is why `broadcastSignOut` must be the only
 * publisher.
 */

const CHANNEL = 'platform.session'
const SIGNED_OUT = 'signed_out'

type Listener = () => void

let channel: BroadcastChannel | null = null
let receiving = false
const listeners = new Set<Listener>()

function open(): BroadcastChannel | null {
  if (typeof BroadcastChannel === 'undefined') return null
  if (channel) return channel
  try {
    channel = new BroadcastChannel(CHANNEL)
    channel.onmessage = (event) => {
      if (event?.data?.type !== SIGNED_OUT) return
      // Guard the echo: a listener will call its store's clear(), and that
      // clear() calls broadcastSignOut() — which must not re-publish here.
      receiving = true
      try {
        listeners.forEach((fn) => {
          try {
            fn()
          } catch {
            // One store throwing must not stop the others being told.
          }
        })
      } finally {
        receiving = false
      }
    }
  } catch {
    // Some embedded webviews expose the constructor and refuse to construct.
    channel = null
  }
  return channel
}

/** Tell the other tabs. Safe to call from inside a store's own clear(). */
export function broadcastSignOut(): void {
  if (receiving) return
  try {
    open()?.postMessage({ type: SIGNED_OUT })
  } catch {
    // Never let telling the other tabs break signing out of this one.
  }
}

/** Run `fn` when another tab signs out. Returns an unsubscribe. */
export function onSignedOutElsewhere(fn: Listener): () => void {
  open()
  listeners.add(fn)
  return () => listeners.delete(fn)
}
