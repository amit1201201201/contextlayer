/**
 * The accumulating state behind the Relationships canvas — expand/collapse
 * in place rather than re-root-on-click. Pure and React-free so the BFS
 * that derives "what's visible" from "what's been expanded" can be
 * reasoned about independent of rendering. See
 * docs/superpowers/specs/2026-08-17-relationship-canvas-expand-collapse-design.md
 */

export const PAGE_SIZE = 12

export type Direction = 'up' | 'down'

export interface DirectedIndex {
  /** Nodes with a declared FK pointing AT this id — "referenced by". */
  parentsOf: Map<string, string[]>
  /** Nodes this id's own FK points AT — "references". */
  childrenOf: Map<string, string[]>
}

/**
 * `up` = `parentsOf`, `down` = `childrenOf`, matching the direction a
 * link's own `from`/`to` already encodes: `{from, to}` means `from`
 * references `to`, so `to`'s parents include `from`, and `from`'s
 * children include `to`.
 */
export function buildDirectedIndex(
  links: Array<{ from: string; to: string }>,
  nameOf: (id: string) => string,
): DirectedIndex {
  const parentsOf = new Map<string, string[]>()
  const childrenOf = new Map<string, string[]>()
  const push = (m: Map<string, string[]>, k: string, v: string) => {
    if (!m.has(k)) m.set(k, [])
    m.get(k)!.push(v)
  }
  links.forEach((l) => {
    push(childrenOf, l.from, l.to)
    push(parentsOf, l.to, l.from)
  })
  // Sorted once, here — expandNode/computeVisible slice these arrays
  // directly and must slice the same order on every call, or paging in
  // "12 more" would page in a different 12 depending on when it's asked.
  const byName = (a: string, b: string) => nameOf(a).localeCompare(nameOf(b)) || a.localeCompare(b)
  parentsOf.forEach((v) => v.sort(byName))
  childrenOf.forEach((v) => v.sort(byName))
  return { parentsOf, childrenOf }
}

export interface CanvasState {
  /** Node ids whose neighbours are currently "opened". */
  expanded: Set<string>
  /** How many neighbours are revealed, per direction, per opened node. */
  pageSize: Map<string, { up: number; down: number }>
}

export function initCanvasState(root: string): CanvasState {
  return {
    expanded: new Set([root]),
    pageSize: new Map([[root, { up: PAGE_SIZE, down: PAGE_SIZE }]]),
  }
}

export function expandNode(
  state: CanvasState,
  id: string,
  direction: Direction,
  index: DirectedIndex,
): CanvasState {
  const total = (direction === 'up' ? index.parentsOf.get(id) : index.childrenOf.get(id))?.length ?? 0
  const prev = state.pageSize.get(id) ?? { up: 0, down: 0 }
  const bumped = Math.min(total, prev[direction] + PAGE_SIZE)
  const pageSize = new Map(state.pageSize)
  pageSize.set(id, { ...prev, [direction]: bumped })
  const expanded = new Set(state.expanded)
  expanded.add(id)
  return { expanded, pageSize }
}

/**
 * No subtree bookkeeping — removing `id` from `expanded` and letting the
 * next `computeVisible` re-derive reachability from `root` is what makes
 * everything only reachable through `id` disappear, recursively, for free.
 */
export function collapseNode(state: CanvasState, id: string): CanvasState {
  const expanded = new Set(state.expanded)
  expanded.delete(id)
  return { expanded, pageSize: state.pageSize }
}

export interface Ghost {
  of: string
  dir: Direction
  count: number
}

export interface Reveal {
  of: string
  dir: Direction
}

export interface VisibleResult {
  visited: Set<string>
  ghosts: Ghost[]
  /** id -> who/which direction first revealed it. Absent for `root`. */
  revealedVia: Map<string, Reveal>
}

export function computeVisible(state: CanvasState, root: string, index: DirectedIndex): VisibleResult {
  const visited = new Set<string>([root])
  const revealedVia = new Map<string, Reveal>()
  const queue: string[] = [root]

  while (queue.length) {
    const id = queue.shift()!
    if (!state.expanded.has(id)) continue
    const ps = state.pageSize.get(id) ?? { up: 0, down: 0 }
    ;(['up', 'down'] as const).forEach((dir) => {
      const all = (dir === 'up' ? index.parentsOf.get(id) : index.childrenOf.get(id)) ?? []
      all.slice(0, ps[dir]).forEach((n) => {
        if (!visited.has(n)) {
          visited.add(n)
          revealedVia.set(n, { of: id, dir })
          queue.push(n)
        }
      })
    })
  }

  // Ghosts are derived in a SECOND pass, over the final `visited` set —
  // not inline during the BFS above. A node revealed late by one branch
  // must never leave an earlier branch's ghost still counting it as
  // hidden: `pageSize` already limited what the BFS added to `visited`,
  // so "hidden" is simply "a declared neighbour that isn't visited yet",
  // for every visible node in either direction. This one rule covers both
  // an expanded hub with more neighbours still paged out AND a leaf that
  // was pulled in as someone else's neighbour but never itself opened —
  // no branching on `expanded` required.
  const ghosts: Ghost[] = []
  visited.forEach((id) => {
    ;(['up', 'down'] as const).forEach((dir) => {
      const all = (dir === 'up' ? index.parentsOf.get(id) : index.childrenOf.get(id)) ?? []
      const hidden = all.filter((n) => !visited.has(n))
      if (hidden.length) ghosts.push({ of: id, dir, count: hidden.length })
    })
  })

  return { visited, ghosts, revealedVia }
}
