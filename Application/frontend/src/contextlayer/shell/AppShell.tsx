import { useCallback, useEffect, useMemo, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'

import { ErrorBoundary } from '../components/ErrorBoundary'
import {
  ChevronDown,
  Bell,
  ChevronRight,
  LogOut,
  Menu,
  PanelLeftClose,
  Info,
  Search,
  ShieldAlert,
  Trash2,
  Monitor,
  Moon,
  Sun,
  X,
} from 'lucide-react'
import { AREA_GROUPS, AREAS, type Area } from './nav'
import { ASSETS } from '../../design/assets'
import { ProductBrand } from '../../design/ProductBrand'
import { cx } from '../components/ui'
import { api } from '../lib/api'
import { onPlatformCondition, type HelixError } from '../lib/http'
import { usePersisted, useResizable } from '../lib/panels'
import { PlatformState } from '../pages/states/PlatformStates'
import { CONSOLE_SIGNIN_URL, useMe, useSession } from '../lib/session'
import { currentLocation, signInUrlWithReturn } from '../../shared/return-to'
import { useAreas, useCapability } from '../lib/capabilities'
import { readTheme, writeTheme, type ThemePreference } from '../lib/theme'
import { useTranslation } from 'react-i18next'
import { resolvePreferredLocale, SUPPORTED_LOCALES } from '../../agentfabric/i18n'
import { CommandPalette } from './CommandPalette'
import { AutopilotPanel, AutopilotToggle } from './AutopilotPanel'

/**
 * The authenticated shell.
 *
 * A 56px bar that never scrolls away, carrying the four things that keep a
 * person oriented and accountable — scope breadcrumb, stage selector, command
 * palette, acting-binding chip — above a 252px rail holding the nine sections.
 *
 * **The stage selector is deliberately absent here.** Stages belong to a
 * product version, not to a Lake, so it renders inside Context Product context
 * only. A persistent global switcher would imply a "Draft Lake", which does not
 * exist — the Lake *is* Dev.
 */
export function AppShell() {
  const navigate = useNavigate()
  const me = useMe()
  const areaAccess = useAreas()
  const status = useSession((s) => s.status)
  const signOut = useSession((s) => s.signOut)
  const [paletteOpen, setPaletteOpen] = useState(false)
  // Rail layout is owned here so the desktop rail and the mobile drawer render
  // the same grouping rather than each persisting its own copy.
  const [railCollapsed, setRailCollapsed] = usePersisted('helix.rail.collapsed', false)
  const [shutGroups, setShutGroups] = usePersisted<string[]>('helix.rail.shut', [])
  const [navOpen, setNavOpen] = useState(false)
  // Docked, not modal: the Autopilot is a companion to whatever is on screen,
  // so the work stays visible beside it rather than behind it.
  const [autopilotOpen, setAutopilotOpen] = useState(false)
  // Width lives HERE rather than inside the panel, because the main column has
  // to reserve exactly as much room as the panel occupies. Two components
  // deriving that number independently is how they drift apart.
  const autopilot = useResizable({
    key: 'helix.autopilot.width',
    initial: 400,
    min: 320,
    max: 720,
    edge: 'left',
    label: 'Resize Autopilot',
  })

  // Guard the route, not the link: hiding a menu item is presentation, never
  // access control, so the shell itself refuses to render for an anonymous
  // session rather than trusting that no link was shown.
  useEffect(() => {
    if (status !== 'anonymous' && status !== 'expired') return
    // The console owns sign-in, so this leaves the application rather than
    // routing inside it. `replace` keeps the page they were thrown out of
    // from coming back under the Back button.
    //
    // The Helix page they asked for travels with them, so signing in returns
    // them to it. `currentLocation()` includes the hash, which for this
    // HashRouter IS the route -- without it every deep link collapses to the
    // Helix landing page.
    window.location.replace(signInUrlWithReturn(CONSOLE_SIGNIN_URL, currentLocation()))
  }, [status, navigate])

  // Platform-wide conditions — over quota, or a dependency down. Announced by
  // the HTTP layer and rendered here ONCE, rather than by each page that
  // happened to be the one to discover it.
  const [condition, setCondition] = useState<HelixError | null>(null)
  useEffect(() => onPlatformCondition(setCondition), [])
  // A route change is a deliberate act — clear the takeover so the person can
  // try somewhere else rather than being held on one screen.
  const { pathname } = useLocation()
  useEffect(() => setCondition(null), [pathname])

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // A section appears when the acting binding reaches it. `none` is ABSENT
  // rather than greyed — a Consumer's short nav and a Super Admin's nine are the
  // access model made visible, and existence never leaks. Before the matrix
  // arrives every section renders, so the rail does not flicker from empty.
  const visible = useMemo(() => {
    const known = Object.keys(areaAccess).length > 0
    if (!known) return AREAS
    return AREAS.filter((a) => (areaAccess as Record<string, string>)[a.key] !== 'none')
  }, [areaAccess])

  if (status === 'booting') return <ShellSkeleton />

  // THE COMMENT ABOVE THE EFFECT PROMISED THIS. THE CODE DID NOT DO IT.
  //
  // "the shell itself refuses to render for an anonymous session" -- but the
  // effect only STARTED a navigation and then fell through to the full render
  // below. A browser navigation is not instant, so the dashboard painted first,
  // and every panel on it fired its data effects on mount. Pressing Forward
  // onto a Helix page after signing out therefore showed Helix: the redirect
  // was in flight the whole time, but the application had already appeared.
  //
  // Returning null is what actually enforces it. Agent Fabric's guard already
  // does exactly this, and says why: rendering children here would flash the
  // authenticated UI with no session behind it, so every panel 401s.
  // SIGNED IN, BUT NOT ENTITLED HERE. Rendered, not redirected.
  //
  // Sending this person to sign-in is the loop: they are already signed in, so
  // they authenticate successfully and come straight back. Only an operator
  // adding them to an organisation changes anything, and the page says so.
  if (status === 'no_access') {
    return (
      // `PlatformState` routes on the error's own status: a 403 renders
      // <AccessDenied />, which already knows how to explain a refusal. No
      // second copy of that page, and no `kind` for the caller to get wrong.
      <PlatformState error={useSession.getState().error ?? undefined} />
    )
  }
  if (status === 'anonymous' || status === 'expired') return null

  return (
    <div className="flex min-h-screen bg-page text-ink-700 [overflow-x:clip]">
      <Rail
        areas={visible}
        collapsed={railCollapsed}
        setCollapsed={setRailCollapsed}
        shut={shutGroups}
        setShut={setShutGroups}
      />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar
          me={me}
          onOpenNav={() => setNavOpen(true)}
          onSearch={() => setPaletteOpen(true)}
          onSignOut={signOut}
          // FROM THE SERVER'S VERDICT, NOT FROM THE RAIL LIST.
          //
          // This read `visible.some(a => a.key === 'administration')`, which
          // was right only while Administration was a rail item. The moment it
          // moved to the account menu it left `AREAS`, so that lookup could
          // never match and the menu entry vanished for everybody -- the page
          // became unreachable from the UI entirely.
          //
          // `areaAccess` is the server's answer and still carries a verdict
          // for `administration`; removing the rail item never removed the
          // permission. Deriving visibility from the NAVIGATION rather than
          // from the CAPABILITY is the mistake, and it is only invisible while
          // the two happen to agree.
          //
          // The `!known` arm mirrors the rail: before the matrix arrives
          // everything renders, so the menu does not flicker an item away.
          canAdminister={
            Object.keys(areaAccess).length === 0 ||
            (areaAccess as Record<string, string>).administration !== 'none'
          }
          autopilotOpen={autopilotOpen}
          onToggleAutopilot={() => setAutopilotOpen((v) => !v)}
        />
        <main
          // A CSS variable rather than an inline `paddingRight`, so the reserve
          // stays inside the `lg:` breakpoint — below it the panel overlays
          // full-width and the main column must NOT be indented behind it.
          style={{ '--ap-w': `${autopilot.size + 20}px` } as React.CSSProperties}
          className={cx(
            // 1360px was leaving a grey band down both sides of a 1920 screen,
            // because the ground behind it is the paper grey. The mock caps at
            // 110rem and stands on white, so a wide monitor reads as one sheet
            // rather than as a column floating on a backdrop.
            'mx-auto w-full max-w-[110rem] flex-1 px-5 py-6 sm:px-7',
            !autopilot.dragging && 'transition-[padding]',
            autopilotOpen && 'lg:pr-[var(--ap-w)]',
          )}
        >
          {/* The condition replaces the page rather than sitting above it: a
              screen that cannot load its data is not improved by being shown
              half-rendered beneath a banner explaining why. */}
          {/* SIGNED IN, NOT YET IN AN ORGANISATION — checked before the routed
              page, and replacing it rather than the whole screen.

              The shell renders in full: rail, chrome, account menu. The product
              opening is what a person expects on first sign-in, and a bare
              takeover reads as "you cannot come in" when the truth is "you are
              in, and empty". What they must NOT get is every panel firing a
              request with no tenant behind it and painting the screen red, so
              one explanation stands in for the page. */}
          {condition ? (
            <PlatformState error={condition} onRetry={() => setCondition(null)} />
          ) : (
            // THE PAGES RENDER. They used to be replaced wholesale by one
            // apology, which is why the dashboard showed nothing at all.
            //
            // A person in no organisation now gets a session over an empty
            // tenant, so every query returns zero rows and each page draws its
            // OWN empty state -- the dashboard its zeros, the Copilot its "no
            // lakes yet". That is what AgentCore shows the same person, and it
            // is the truthful state: nothing here yet, not "you may not".
            //
            // The banner above them says WHY everything is zero, once, rather
            // than every page inventing its own explanation for the same fact.
            <>
              {me?.unbound && <NotInAnOrganisation />}
              {/*
                **One boundary, at the seam every page renders through.**

                React unmounts the WHOLE tree when a render throws and nothing
                catches it, and there was no boundary anywhere in this app — so
                a single undefined read on one panel replaced the entire
                console with a white page. No message, no nav, and
                indistinguishable from a hang, a logout, or a dead server.

                Here the shell survives: the sidebar and the top bar stay, so a
                person can navigate away from the page that broke instead of
                reloading and hoping. Behaviour is unchanged whenever nothing
                throws.

                Keyed on the path so moving to another page CLEARS the error.
                Without the key the boundary would hold its failed state after
                navigation and every subsequent page would look broken too.
              */}
              <ErrorBoundary key={pathname} label="This page">
                <Outlet />
              </ErrorBoundary>
            </>
          )}
        </main>
      </div>
      {navOpen && (
        <MobileNav
          areas={visible}
          shut={shutGroups}
          setShut={setShutGroups}
          onClose={() => setNavOpen(false)}
        />
      )}
      {paletteOpen && <CommandPalette onClose={() => setPaletteOpen(false)} />}
      {/* The Autopilot panel is NOT mounted while its toggle is hidden. Leaving
          it rendered left "Autopilot" in the accessibility tree and its resize
          separator in the tab order — a control nobody can open but a screen
          reader can still reach, which is worse than one that is absent.
          `AutopilotPanel` and `AutopilotToggle` stay on disk; restoring them is
          re-adding the toggle in `TopBar` and this element. */}
      {autopilotOpen && (
        <AutopilotPanel
          open={autopilotOpen}
          onClose={() => setAutopilotOpen(false)}
          width={autopilot.size}
          dragging={autopilot.dragging}
          separatorProps={autopilot.separatorProps}
        />
      )}
    </div>
  )
}

/** Match one rail destination, including query-driven sibling tabs. */
function railTargetIsActive(
  to: string,
  pathname: string,
  search: string,
  siblings: { to: string }[] = [],
) {
  const [targetPath, targetQuery = ''] = to.split('?')
  if (pathname !== targetPath) return false

  const currentParams = new URLSearchParams(search)
  const targetParams = new URLSearchParams(targetQuery)
  if ([...targetParams].some(([key, value]) => currentParams.get(key) !== value)) return false

  if (!targetQuery) {
    return !siblings.some((sibling) => {
      if (sibling.to === to) return false
      const [siblingPath, siblingQuery = ''] = sibling.to.split('?')
      if (siblingPath !== pathname || !siblingQuery) return false
      return [...new URLSearchParams(siblingQuery)].every(
        ([key, value]) => currentParams.get(key) === value,
      )
    })
  }

  return true
}

/** A destination promoted across visual groups without changing its owner. */
function RailPromotedLink({
  child,
  collapsed,
  onNavigate,
}: {
  child: NonNullable<Area['children']>[number]
  collapsed: boolean
  onNavigate?: () => void
}) {
  const { pathname, search } = useLocation()
  const Icon = child.icon
  const selected = railTargetIsActive(child.to, pathname, search)
  return (
    <NavLink
      to={child.to}
      end
      onClick={onNavigate}
      title={collapsed ? child.label : undefined}
      className={() =>
        cx(
          'nav-link group',
          selected && 'nav-link-active',
          collapsed && 'justify-center !gap-0 !px-0',
        )
      }
    >
      {Icon && (
        <Icon
          size={16.5}
          strokeWidth={2}
          className={'shrink-0 transition-transform duration-200 ease-swift group-hover:scale-110'}
        />
      )}
      {!collapsed && <span className={'truncate'}>{child.label}</span>}
      {collapsed && <span className={'sr-only'}>{child.label}</span>}
    </NavLink>
  )
}

// ---------------------------------------------------------------------------
/**
 * The navigation rail — collapsible, resizable, and it remembers.
 *
 * Three behaviours an enterprise shell is expected to have, and one decision
 * that shapes all of them:
 *
 * · **Collapse to icons.** On a 1366×768 laptop a 252px rail is 18% of the
 *   width, permanently. Collapsed it is 60px, and the section numbers keep
 *   working as labels because the ordering is part of the model rather than
 *   decoration.
 * · **Resize by dragging the edge**, 200–380px, with a real focusable
 *   separator so it is not mouse-only.
 * · **Collapsible groups**, following the taxonomy `nav.ts` already documents.
 *
 * The decision: **the active section's group cannot be collapsed shut.** A rail
 * that hides where you currently are is a rail that has lost its main job, so
 * the group containing the active route always renders open regardless of
 * stored state — and its disclosure control says so rather than silently
 * ignoring the click.
 */
const RAIL_COLLAPSED_W = 60

function Rail({
  areas,
  collapsed,
  setCollapsed,
  shut,
  setShut,
}: {
  areas: typeof AREAS
  collapsed: boolean
  setCollapsed: (f: (v: boolean) => boolean) => void
  shut: string[]
  setShut: (f: (v: string[]) => string[]) => void
}) {
  const rail = useResizable({
    key: 'helix.rail.width',
    initial: 252,
    min: 200,
    max: 380,
    edge: 'right',
    label: 'Resize navigation',
  })

  const width = collapsed ? RAIL_COLLAPSED_W : rail.size

  return (
    <aside
      data-rail=""
      style={{ width }}
      className={cx(
        'sticky top-0 z-40 hidden h-screen shrink-0 flex-col bg-paper lg:flex',
        // Animate the collapse, but never the drag — a transition on width
        // makes a resize feel like it is lagging the pointer.
        !rail.dragging && 'transition-[width] duration-200 ease-swift',
      )}
    >
      <div
        className={cx(
          'product-app-header relative flex h-[56px] shrink-0 items-center overflow-hidden',
          collapsed ? 'justify-center px-2' : 'gap-2.5 px-5',
        )}
      >
        <ProductBrand product="contexthelix" size="compact" collapsed={collapsed} />
      </div>

      <span
        aria-hidden
        className="pointer-events-none absolute bottom-0 right-0 top-[56px] w-px bg-ink-900/[0.07]"
      />

      <RailNav areas={areas} collapsed={collapsed} shut={shut} setShut={setShut} />

      <button
        type="button"
        onClick={() => setCollapsed((v) => !v)}
        title={collapsed ? 'Expand navigation' : 'Collapse navigation'}
        aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'}
        className={cx(
          'flex shrink-0 items-center gap-2 border-t border-ink-900/[0.06] py-2 text-[11px] font-medium text-ink-400 transition-colors hover:bg-ink-900/[0.03] hover:text-ink-700',
          collapsed ? 'justify-center px-2' : 'px-4',
        )}
      >
        <PanelLeftClose
          size={15}
          className={cx('shrink-0 transition-transform duration-200 ease-swift', collapsed && 'rotate-180')}
        />
        {!collapsed && <span>Collapse</span>}
      </button>

      {/* The drag handle. Collapsed there is nothing to resize, so it is absent
          rather than present-and-inert — a 60px rail dragged to 340px would
          simply be an expanded rail with the wrong state. */}
      {!collapsed && (
        <div
          {...rail.separatorProps}
          className={cx(
            'group absolute inset-y-0 right-0 z-10 w-[7px] translate-x-[3px] cursor-col-resize',
            'focus-visible:outline-none',
          )}
        >
          <span
            className={cx(
              'pointer-events-none absolute inset-y-0 left-1/2 w-[2px] -translate-x-1/2 transition-colors duration-150',
              rail.dragging
                ? 'bg-pwc-logo-bright'
                : 'bg-transparent group-hover:bg-pwc-logo-bright/50 group-focus-visible:bg-pwc-logo-bright',
            )}
          />
        </div>
      )}
    </aside>
  )
}

/**
 * The section list, shared by the desktop rail and the mobile drawer.
 *
 * One implementation rather than two, because a second copy is how a nav ends
 * up with a section on desktop that phone users cannot reach. Group open/shut
 * state is owned by the shell and passed in — two independently persisted
 * copies of the same preference would fight over the same storage key.
 */
function RailNav({
  areas,
  collapsed,
  shut,
  setShut,
  onNavigate,
}: {
  areas: typeof AREAS
  collapsed: boolean
  shut: string[]
  setShut: (f: (v: string[]) => string[]) => void
  onNavigate?: () => void
}) {
  const location = useLocation()

  // Only groups that actually have a reachable section. A Consumer whose
  // binding reaches nothing under `Configure` must not see an empty heading —
  // that leaks the existence of what they cannot reach.
  const groups = useMemo(
    () =>
      AREA_GROUPS.map((g) => ({
        ...g,
        items: areas.filter((a) => a.group === g.key && a.showInRail !== false),
        promoted: areas.flatMap((area) =>
          (area.children ?? [])
            .filter((child) => child.group === g.key)
            .map((child) => ({ ...child, owner: area.key })),
        ),
      })).filter((g) => g.items.length > 0 || g.promoted.length > 0),
    [areas],
  )
  const ungrouped = useMemo(
    () => areas.filter((a) => a.group === null && a.showInRail !== false),
    [areas],
  )

  // ONE NUMBERING ACROSS THE WHOLE RAIL, in render order: grouped items first
  // in group order, then the ungrouped tail. Built here rather than in the map
  // so the two loops cannot start counting from different places -- which is
  // the version of this bug that looks right until a role reaches both halves.
  const order = useMemo(() => {
    const m = new Map<string, number>()
    let i = 1
    for (const g of AREA_GROUPS) {
      for (const a of areas.filter((x) => x.group === g.key && x.showInRail !== false)) {
        m.set(a.key, i++)
      }
    }
    for (const a of areas.filter((x) => x.group === null && x.showInRail !== false)) {
      m.set(a.key, i++)
    }
    return m
  }, [areas])

  const activeGroup = useMemo(() => {
    for (const area of areas) {
      const child = area.children?.find((entry) => entry.to.split('?')[0] === location.pathname)
      if (child) return child.group ?? area.group
    }

    const hit = areas.find((a) => location.pathname.startsWith(a.to))
    return hit?.group ?? null
  }, [areas, location.pathname])

  return (
    <nav className="stagger flex flex-1 flex-col gap-0.5 overflow-y-auto overflow-x-hidden px-2.5 py-3">
      {groups.map((g) => {
        // The active group is pinned open — see the note on `Rail`.
        const pinned = g.key === activeGroup
        const open = pinned || !shut.includes(g.key)
        return (
          <div key={g.key} className="mb-0.5">
            {!collapsed ? (
              <button
                type="button"
                onClick={() =>
                  setShut((prev) =>
                    prev.includes(g.key) ? prev.filter((k) => k !== g.key) : [...prev, g.key],
                  )
                }
                disabled={pinned}
                aria-expanded={open}
                title={
                  pinned
                    ? 'This group holds the section you are in, so it stays open'
                    : open
                      ? `Collapse ${g.label}`
                      : `Expand ${g.label}`
                }
                className="group/h flex w-full items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[9.5px] font-bold uppercase tracking-[0.13em] text-ink-400 transition-colors hover:bg-ink-900/[0.03] hover:text-ink-600 disabled:cursor-default disabled:hover:bg-transparent"
              >
                <ChevronRight
                  size={11}
                  strokeWidth={2.5}
                  className={cx(
                    'shrink-0 transition-transform duration-200 ease-swift',
                    open && 'rotate-90',
                    pinned && 'opacity-35',
                  )}
                />
                <span className="truncate">{g.label}</span>
              </button>
            ) : (
              // Collapsed, a heading has nowhere to go — a hairline keeps the
              // grouping legible without pretending to be a label.
              <div className="mx-auto my-1.5 h-px w-6 bg-ink-900/[0.09]" />
            )}

            {(open || collapsed) &&
              g.promoted.map((child) => (
                <RailPromotedLink
                  key={child.owner + ':' + child.key}
                  child={child}
                  collapsed={collapsed}
                  onNavigate={onNavigate}
                />
              ))}

            {(open || collapsed) &&
              g.items.map((a) => (
                <RailLink
                  key={a.key}
                  area={a}
                  collapsed={collapsed}
                  position={order.get(a.key)}
                  onNavigate={onNavigate}
                />
              ))}
          </div>
        )
      })}

      {ungrouped.length > 0 && (
        <div className={cx('mt-1 border-t border-ink-900/[0.06]', collapsed ? 'pt-2' : 'pt-2.5')}>
          {ungrouped.map((a) => (
            <RailLink
              key={a.key}
              area={a}
              collapsed={collapsed}
              position={order.get(a.key)}
              onNavigate={onNavigate}
            />
          ))}
        </div>
      )}
    </nav>
  )
}

/**
 * The same navigation, below `lg`, as a dismissible drawer.
 *
 * Without this there is no way to change section on a phone or a narrow tablet
 * — the rail is `hidden lg:flex` and the top bar's only menu is the account
 * menu. Escape closes it, the backdrop closes it, and choosing a section closes
 * it, because a drawer that stays open over the page you just asked for is a
 * drawer you have to dismiss twice.
 */
function MobileNav({
  areas,
  shut,
  setShut,
  onClose,
}: {
  areas: typeof AREAS
  shut: string[]
  setShut: (f: (v: string[]) => string[]) => void
  onClose: () => void
}) {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    // The page behind a drawer must not scroll under it.
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = prev
    }
  }, [onClose])

  return (
    <div className="fixed inset-0 z-50 lg:hidden">
      <div
        className="absolute inset-0 bg-ink-900/25 backdrop-blur-[1px]"
        onClick={onClose}
        aria-hidden
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Navigation"
        className="absolute inset-y-0 left-0 flex w-[80%] max-w-[300px] animate-slide-in-left flex-col border-r border-ink-900/[0.08] bg-paper shadow-overlay"
      >
        <div className="relative flex h-[56px] shrink-0 items-center gap-2.5 overflow-hidden border-b border-ink-900/[0.06] px-5">
          <ProductBrand product="contexthelix" size="compact" />
          <button
            type="button"
            onClick={onClose}
            aria-label="Close navigation"
            className="btn btn-ghost ml-auto !p-1.5"
          >
            <X size={16} />
          </button>
        </div>

        <RailNav areas={areas} collapsed={false} shut={shut} setShut={setShut} onNavigate={onClose} />
      </div>
    </div>
  )
}

/**
 * One rail entry, in both widths.
 *
 * Collapsed keeps the section NUMBER rather than only the icon. The numbering
 * encodes the rhythm of the work, so it is the one label that still carries
 * meaning at 60px — and eight icons with no text are otherwise a memory test.
 */
function RailLink({
  area,
  collapsed,
  position,
  onNavigate,
}: {
  area: Area
  collapsed: boolean
  /**
   * Where this item sits in the rail AS RENDERED, 1-based.
   *
   * `area.n` is its index in the full list of eight, so a binding that reaches
   * two of them produced a rail numbered "5" and "7". The number is a reading
   * aid — "the third one down" — not an identifier anybody quotes, and gaps in
   * a numbered list read as a broken menu rather than as a narrow role.
   */
  position?: number
  onNavigate?: () => void
}) {
  const { pathname, search } = useLocation()
  const nestedChildren = area.children?.filter((child) => child.group == null) ?? []
  const hasChildren = nestedChildren.length > 0
  const childActive = nestedChildren.some((child) =>
    railTargetIsActive(child.to, pathname, search, nestedChildren),
  )

  /* OPEN BY DEFAULT. A section that starts shut hides pages that already
     exist, and the whole reason these were promoted out of the hub was that
     six routes behind one word is a section people stop opening. Collapsing
     stays available — it is just no longer the state you arrive in.

     Still forced open when you are INSIDE it: having navigated to
     `/catalogue/models`, a rail that does not contain the page you are looking
     at makes the reader's first question "where am I". That matters after the
     reader has collapsed the section themselves, which is the one case the
     default no longer covers. */
  const inside = hasChildren && (
    pathname === area.to ||
    pathname.startsWith(area.to + '/') ||
    nestedChildren.some((c) => (c.to.split('?')[0]) === pathname)
  )
  const [open, setOpen] = useState(hasChildren)
  useEffect(() => {
    if (inside) setOpen(true)
  }, [inside, pathname, search])

  return (
    <>
      <div className="relative">
        <NavLink
          to={area.to}
          onClick={onNavigate}
          // Collapsed, the native tooltip is the only label — so it names the
          // section first and the question it answers second.
          title={collapsed ? `${area.label} — ${area.question}` : area.question}
          className={({ isActive }) =>
            cx('nav-link group', isActive && !childActive && 'nav-link-active',
               collapsed && 'justify-center !gap-0 !px-0',
               // Room for the chevron, so a long label does not run under it.
               hasChildren && !collapsed && 'pr-7')
          }
        >
          {/* POSITION IN WHAT IS SHOWN, not the area's index in the full list.
              `n` is described in nav.ts as render order, and rendering it
              directly meant a consumer -- who reaches two of the eight areas --
              saw a rail numbered "5" and "7". Gaps in a numbered list read as a
              broken menu, and the number is a reading aid, not an identifier
              anybody quotes. */}
          {!collapsed && <span className="nav-num">{position ?? area.n}</span>}
          <area.icon
            size={16.5}
            strokeWidth={2}
            className="shrink-0 transition-transform duration-200 ease-swift group-hover:scale-110"
          />
          {!collapsed && <span className="truncate">{area.label}</span>}
          {collapsed && <span className="sr-only">{area.label}</span>}
        </NavLink>

        {/* A SEPARATE TARGET FROM THE LABEL, on purpose.
            Making the whole row a disclosure would take the section's own
            landing page away — the Catalogue hub is a real page — and a header
            that cannot be opened is the thing people complain about in a rail
            like this. The chevron opens; the label still goes. */}
        {hasChildren && !collapsed && (
          <button
            type="button"
            aria-expanded={open}
            aria-label={open ? `Collapse ${area.label}` : `Expand ${area.label}`}
            onClick={(e) => {
              e.preventDefault()
              e.stopPropagation()
              setOpen((v) => !v)
            }}
            className="absolute right-1 top-1/2 flex h-6 w-6 -translate-y-1/2 items-center justify-center rounded-md text-ink-400 transition-colors hover:bg-ink-900/[0.06] hover:text-ink-800"
          >
            <ChevronRight
              size={13}
              className={cx('transition-transform duration-200 ease-swift', open && 'rotate-90')}
            />
          </button>
        )}
      </div>

      {hasChildren && open && !collapsed && (
        <div className="relative ml-[26px] mt-0.5 space-y-px pl-3">
          {/* One hairline down the group, so six children read as belonging to
              the section above rather than as six more sections. */}
          <span className="absolute inset-y-0 left-0 w-px bg-ink-900/[0.09]" />
          {nestedChildren.map((c) => (
            <NavLink
              key={c.key}
              to={c.to}
              onClick={onNavigate}
              end
              className={() =>
                cx(
                  'nav-child-link flex min-h-9 items-center truncate rounded-lg px-3 py-2 text-[13.5px] font-medium transition-colors',
                  railTargetIsActive(c.to, pathname, search, nestedChildren)
                    ? 'nav-child-link-active bg-ink-900/[0.055] font-semibold text-ink-900'
                    : 'text-ink-600 hover:bg-ink-900/[0.035] hover:text-ink-900',
                )
              }
            >
              {c.label}
            </NavLink>
          ))}
        </div>
      )}
    </>
  )
}

// ---------------------------------------------------------------------------
/** The three theme states, in AgentFabric's order. */
/**
 * The content-area notice for somebody signed in and not yet placed.
 *
 * Deliberately not an error and not a takeover. The rail beside it shows what
 * a consumer can reach, the account menu works, and this says the one thing
 * that is actually missing -- an organisation, which only an administrator can
 * give. Signing in again is the first thing anybody tries and the one thing
 * that cannot help, so it says that too.
 */
function NotInAnOrganisation() {
  return (
    <div className="mb-5 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-ink-900/[0.09] bg-paper-50 px-3.5 py-2.5 text-[12.5px]">
      <span className="font-semibold text-ink-800">
        You are not in an organisation yet.
      </span>
      <span className="text-ink-600">
        Everything reads zero because Context Helix scopes lakes, products and
        concepts to an organisation — an administrator adds you to one.
      </span>
    </div>
  )
}


const THEME_OPTIONS: { value: ThemePreference; Icon: typeof Sun; label: string }[] = [
  { value: 'light', Icon: Sun, label: 'Light' },
  { value: 'dark', Icon: Moon, label: 'Dark' },
  { value: 'system', Icon: Monitor, label: 'Match system' },
]

/**
 * Every locale the bundle ships, named IN ITS OWN LANGUAGE.
 *
 * `Intl.DisplayNames` is given the locale as its own display locale, so French
 * reads "français" rather than "French" — somebody looking for their language
 * is looking for the word they would write, not our word for it. Built once at
 * module level: it is 58 constructions and does not change between renders.
 */
const LANGUAGE_OPTIONS = SUPPORTED_LOCALES.map((locale) => {
  const base = locale.split('-')[0]
  let label = locale
  try {
    const name = new Intl.DisplayNames([locale], { type: 'language' }).of(base)
    label = name ? `${name} (${locale})` : locale
  } catch {
    // A locale the runtime does not know is still selectable — falling back to
    // the tag is better than dropping it from the list.
  }
  return { value: locale, label }
})

/**
 * The bell's own state: what this person has been told, and putting it away.
 *
 * REPLACES a hook that counted the two approval QUEUES. That was the honest
 * v1 while Helix had nowhere to record an event, and it could only ever
 * answer "something is waiting for your decision" — never "your lake was
 * created", "your product was approved", "it is live in Prod". Those are the
 * things people asked to see, and they are now rows in `helix_notifications`
 * (migration 0071) rather than a count inferred from two other screens.
 *
 * POLLED, NOT PUSHED. There is no socket in this product and opening one for a
 * bell would be a transport to maintain for a dropdown. Sixty seconds is well
 * inside how long anybody waits before checking, and the panel refetches when
 * it is opened, so the number somebody acts on is never the stale one.
 */
function useNotifications() {
  const [items, setItems] = useState<any[]>([])
  const [unread, setUnread] = useState(0)

  const load = useCallback(async () => {
    try {
      const d: any = await api.notifications()
      setItems(d?.notifications ?? [])
      setUnread(d?.unread ?? 0)
    } catch {
      // A bell is not worth taking the shell down for, and an unlit bell is
      // the honest reading of a failed count: nothing is KNOWN to be waiting.
      setItems([])
      setUnread(0)
    }
  }, [])

  useEffect(() => {
    void load()
    const t = setInterval(() => void load(), 60_000)
    return () => clearInterval(t)
  }, [load])

  return {
    items,
    unread,
    reload: load,
    dismiss: async (id: string) => {
      // OPTIMISTIC, then reconciled. The row leaves the panel on click rather
      // than after a round trip — a dismissal that visibly hesitates gets
      // clicked twice.
      setItems((prev) => prev.filter((n) => n.id !== id))
      setUnread((n) => Math.max(0, n - 1))
      try {
        await api.dismissNotification(id)
      } finally {
        void load()
      }
    },
    dismissAll: async () => {
      setItems([])
      setUnread(0)
      try {
        await api.dismissAllNotifications()
      } finally {
        void load()
      }
    },
  }
}

/** How long ago, in the shortest form that is still true. */
function ago(iso: string | null): string {
  if (!iso) return ''
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

/**
 * The dropdown, in AgentCore's shape: a titled panel, one tinted line per
 * event, an X per row and a bin for the lot.
 *
 * SIX, THEN "N MORE". A dropdown that grows to fifty rows covers the page it
 * is anchored to. Six is what AgentCore shows and it is about a screenful;
 * the rest are already fetched, so expanding costs nothing and reveals
 * everything rather than paging.
 */
function NotificationPanel({
  items,
  onDismiss,
  onDismissAll,
  onClose,
  onOpenLink,
}: {
  items: any[]
  onDismiss: (id: string) => void
  onDismissAll: () => void
  onClose: () => void
  onOpenLink: (to: string) => void
}) {
  const [all, setAll] = useState(false)
  const shown = all ? items : items.slice(0, 6)
  const more = items.length - shown.length

  return (
    <div
      role="dialog"
      aria-label="Notifications"
      className="absolute right-0 top-[calc(100%+8px)] z-50 w-[420px] max-w-[92vw] rounded-xl border border-ink-900/[0.10] bg-paper shadow-[0_12px_32px_rgba(20,23,28,0.16)]"
    >
      <div className="flex items-center gap-2 px-4 pb-2 pt-3.5">
        <span className="font-display text-[15px] font-bold text-ink-900">Notifications</span>
        <div className="ml-auto flex items-center gap-1">
          <button
            type="button"
            title="Clear all"
            aria-label="Clear all notifications"
            disabled={items.length === 0}
            onClick={onDismissAll}
            className="btn btn-ghost !h-7 !w-7 !p-0 disabled:opacity-30"
          >
            <Trash2 size={15} />
          </button>
          <button
            type="button"
            title="Close"
            aria-label="Close notifications"
            onClick={onClose}
            className="btn btn-ghost !h-7 !w-7 !p-0"
          >
            <X size={15} />
          </button>
        </div>
      </div>

      {items.length === 0 ? (
        // SAYING SO, rather than an empty box. A panel that opens onto nothing
        // is indistinguishable from one that failed to load.
        <p className="px-4 pb-4 pt-1 text-[12.5px] text-ink-400">
          Nothing new. You are up to date.
        </p>
      ) : (
        <div className="max-h-[420px] overflow-y-auto px-2.5 pb-2.5">
          {shown.map((n) => (
            <div
              key={n.id}
              className="mb-1.5 flex items-start gap-2 rounded-lg bg-brand-50/70 px-3 py-2.5"
            >
              <Info size={15} className="mt-px shrink-0 text-brand-600" />
              {/* A LINK ONLY WHEN THERE IS SOMEWHERE TO GO. `link` is
                  nullable on purpose — something happened and there may be no
                  useful destination — and an underlined span that does nothing
                  when clicked is the defect this whole change started as. */}
              {n.link ? (
                <button
                  type="button"
                  onClick={() => onOpenLink(n.link)}
                  className="min-w-0 flex-1 text-left text-[12.5px] font-semibold leading-snug text-brand-700 underline decoration-brand-700/30 underline-offset-2 hover:decoration-brand-700"
                >
                  {n.title}
                </button>
              ) : (
                <span className="min-w-0 flex-1 text-[12.5px] font-semibold leading-snug text-ink-800">
                  {n.title}
                </span>
              )}
              <span className="shrink-0 pt-px text-[10.5px] text-ink-400">
                {ago(n.created_at)}
              </span>
              <button
                type="button"
                title="Dismiss"
                aria-label={`Dismiss: ${n.title}`}
                onClick={() => onDismiss(n.id)}
                className="btn btn-ghost !h-6 !w-6 shrink-0 !p-0"
              >
                <X size={13} />
              </button>
            </div>
          ))}

          {more > 0 && (
            <button
              type="button"
              onClick={() => setAll(true)}
              className="flex w-full items-center gap-1 px-1.5 py-1.5 text-left text-[12px] text-ink-500 hover:text-ink-900"
            >
              <ChevronRight size={13} /> {more} more notification{more === 1 ? '' : 's'}
            </button>
          )}
        </div>
      )}
    </div>
  )
}

function TopBar({
  me,
  onOpenNav,
  onSearch,
  onSignOut,
  canAdminister,
  autopilotOpen,
  onToggleAutopilot,
}: {
  me: any
  onOpenNav: () => void
  onSearch: () => void
  onSignOut: () => void
  /** Derived from the server's area verdict, never from a role name here. */
  canAdminister: boolean
  autopilotOpen: boolean
  onToggleAutopilot: () => void
}) {
  const navigate = useNavigate()
  const { t, i18n } = useTranslation()
  const [theme, setTheme] = useState<ThemePreference>(() => readTheme())
  const [language, setLanguage] = useState(() => resolvePreferredLocale(i18n.resolvedLanguage))
  const [menu, setMenu] = useState(false)
  const notif = useNotifications()
  const [bell, setBell] = useState(false)

  useEffect(() => {
    if (!menu) return
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenu(false)
    }
    window.addEventListener('keydown', closeOnEscape)
    return () => window.removeEventListener('keydown', closeOnEscape)
  }, [menu])

  return (
    <header
      data-topbar=""
      className="product-app-header sticky top-0 z-30 h-[56px] shrink-0"
    >
      <div className="flex h-full items-center gap-3 px-5">
        {/* Below `lg` the rail is hidden, so this is the ONLY way to change
            section. It sits first in the bar for the same reason it does in
            every app that has one — it is the control people reach for when
            they are lost. */}
        <button
          type="button"
          onClick={onOpenNav}
          aria-label="Open navigation"
          className="btn btn-ghost -ml-1.5 !p-1.5 lg:hidden"
        >
          <Menu size={18} />
        </button>
        <img src={ASSETS.pwcWordmark.src} alt="PwC" className="h-5 w-auto lg:hidden" />

        {/* The scope breadcrumb (org › pwc › section) was removed by product
            decision: the page title already names the section, and the scope
            path stays available in the account menu where it reads as the
            identifier it is. */}

        {/* ONE BAR, TWO PRODUCTS. The Search field and the Autopilot toggle
            used to sit here; Agent Fabric has neither, and two consoles that
            agree on identity but disagree on what sits beside it still read as
            two products to somebody moving between them.

            The Ctrl+K palette stays mounted and bound — `onSearch` is still
            wired to it from the keyboard. Taking the button away is what was
            asked for; taking the shortcut away would remove a working path for
            no reason. */}
        <div className="ml-auto flex items-center gap-2">
          {/* THE BELL, WITH SOMETHING BEHIND IT. It had no handler and a
              hardcoded dot, so it always claimed something was waiting and
              never showed what — you learn to ignore the one signal the bar
              carries. The panel is AgentCore's: a titled dropdown, one line
              per event, an X to put one away and a bin to clear them all. */}
          <div className="relative">
            <button
              type="button"
              aria-label={
                notif.unread > 0
                  ? `Notifications — ${notif.unread} unread`
                  : 'Notifications — nothing new'
              }
              aria-expanded={bell}
              onClick={() => {
                // Refetch on OPEN. Polling every sixty seconds is enough to
                // keep the dot honest and not enough to trust the list
                // somebody is about to act on.
                if (!bell) void notif.reload()
                setBell((v) => !v)
              }}
              className="btn btn-ghost relative !h-[34px] !w-[34px] !p-0"
            >
              <Bell size={17} />
              {notif.unread > 0 && (
                <span className="absolute right-[7px] top-[7px] h-1.5 w-1.5 bg-[color:var(--o)]" />
              )}
            </button>

            {bell && (
              <>
                {/* CLICK-AWAY AS A SIBLING, not a document listener: a
                    listener added on open fires on the very click that opened
                    it unless it is deferred, which is a race rather than a
                    rule. */}
                <div className="fixed inset-0 z-40" onClick={() => setBell(false)} />
                <NotificationPanel
                  items={notif.items}
                  onDismiss={notif.dismiss}
                  onDismissAll={notif.dismissAll}
                  onClose={() => setBell(false)}
                  onOpenLink={(to) => {
                    setBell(false)
                    navigate(to)
                  }}
                />
              </>
            )}
          </div>
          <span className="mx-0.5 h-6 w-px bg-ink-900/[0.10]" aria-hidden />

          {/* The acting-binding chip: every action is stamped with the exact
              role that authorised it, so it is never ambiguous which one did. */}
          <div className="relative">
            {/* A ROUND AVATAR IN A ROUNDED CHIP.
                The square-on-square version read as a form control rather than
                an identity: a hard-cornered orange tile inside a hard-cornered
                box, the same shape language as the Search button beside it. An
                avatar is the one element on this bar that stands for a PERSON,
                and every enterprise console signals that the same way -- it is
                the circle that makes it read as "you" rather than "a field".
                The ring separates it from the gradient without a border, which
                at 28px would have eaten a pixel of the initials. */}
            <button
              type={'button'}
              onClick={() => setMenu((v) => !v)}
              aria-haspopup={'menu'}
              aria-expanded={menu}
              className="flex items-center gap-2.5 rounded-full border border-ink-900/[0.12] bg-paper py-1 pl-1 pr-3 transition-colors hover:border-ink-900/25 hover:bg-ink-900/[0.02]"
            >
              <span
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[10px] font-bold tracking-[0.02em] text-white ring-1 ring-inset ring-white/25"
                style={{ background: 'linear-gradient(135deg,#D04A02,#EB8C00)' }}
              >
                {initialsOf(me)}
              </span>
              <span className="hidden text-left leading-tight sm:block">
                <span className="block text-[12px] font-semibold text-ink-900">
                  {nameOf(me)}
                </span>
                <span className="block text-[10px] font-medium text-brand-600">
                  {titleCaseRole(me?.role)}
                </span>
              </span>
              <ChevronDown size={13} className="text-ink-400" />
            </button>

            {menu && (
              <>
                <div className="fixed inset-0 z-40" onClick={() => setMenu(false)} />
                <div
                  role="menu"
                  className="absolute right-0 z-50 mt-2 w-[300px] overflow-hidden rounded-lg border border-ink-900/[0.12] bg-paper shadow-overlay"
                >
                  {/* Identity, then the facts about it, then the places you
                      can go -- the same shape the AgentFabric account menu
                      uses, so one person moving between the two products reads
                      the same card twice.

                      Theme and Preferred Language sit at the bottom, in
                      AgentFabric's order, so the muscle memory carries over. */}
                  <div className="px-4 py-3">
                    <div className="flex items-center gap-3">
                      {/* The same avatar the chip shows, so opening the menu
                          does not change the shape of your own identity. */}
                      <span
                        className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-brand-500 text-[10px] font-semibold tracking-[0.02em] text-white"
                      >
                        {initialsOf(me)}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-[14px] font-semibold leading-4 text-ink-900">
                          {nameOf(me)}
                        </div>
                        {me?.email && (
                          <div className="truncate pt-0.5 text-[11px] text-ink-500" title={me.email}>
                            {me.email}
                          </div>
                        )}
                      </div>
                    </div>
                    <div className="mt-2 grid grid-cols-[84px_1fr] items-center gap-x-2 gap-y-0.5 pl-11 text-[11px]">
                      <span className="text-ink-500">Organization</span>
                      <span className="truncate text-ink-900">{me?.org_name ?? '—'}</span>
                      {/* WORKSPACE, between the organisation and the role, so
                          the card reads outermost-scope inwards — the order
                          AgentCore's menu already uses for Organization →
                          Department → Role.

                          RENDERED ONLY WHEN ONE RESOLVES, and no role list is
                          consulted to decide that. `platform_roles` puts
                          Creator, Reviewer and Workspace Admin at a workspace
                          and Super Admin at the org, and only a workspace
                          scope has a unit row — so the server answering null
                          IS the statement "this person is not in a workspace".
                          Testing role keys here would be a second copy of that
                          rule, free to drift from the table that owns it. */}
                      {me?.workspace_name ? (
                        <>
                          <span className="text-ink-500">Workspace</span>
                          <span className="truncate text-ink-900" title={me.workspace_name}>
                            {me.workspace_name}
                          </span>
                        </>
                      ) : null}
                      <span className="text-ink-500">Role</span>
                      <span className="truncate text-ink-900">{titleCaseRole(me?.role)}</span>
                      {/* NO SCOPE ROW. `org.pwc.finance` is an ltree path —
                          the identifier a binding resolves against — and it
                          was the one line in a person's own profile card that
                          named a data structure rather than a fact about them.
                          The organisation and the role above it say who they
                          are and what they may do; the path adds a third
                          spelling of the first. */}
                      <span className="text-ink-500">Release</span>
                      <span className="truncate text-ink-900">{__APP_VERSION__}</span>
                    </div>
                  </div>
                  {/* ADMIN PAGE -- AgentFabric's menu has had this since it
                      shipped, and Helix's did not, so the only way to reach
                      the page was to notice it in the rail.

                      GATED BY THE DERIVED AREA, not by a role name. The rail
                      decides what to show from `areaAccess`, which the server
                      computes from the actions the person actually holds; a
                      second check written as `role === 'super_admin'` here
                      would be a copy of the permission model that drifts the
                      first time a role's actions change. This is the D3 defect
                      -- areas declared rather than derived -- and it is not
                      worth reintroducing for one menu item.

                      A Workspace Admin holds `role.grant` at their workspace,
                      so they see this too, exactly as a Department Admin sees
                      AgentFabric's. */}
                  {canAdminister && (
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setMenu(false)
                        navigate('/administration')
                      }}
                      className="flex w-full items-center px-4 py-3 text-left text-[14px] text-ink-700 transition-colors hover:bg-ink-900/[0.04] focus-visible:bg-ink-900/[0.04] focus-visible:outline-none"
                    >
                      Admin Page
                    </button>
                  )}
                  {/* THEME -- three states, not a switch. "System" is the
                      default and a real choice: a laptop that flips at sunset
                      should take the product with it. Light and Dark stamp
                      `data-theme` on <html>; System stamps nothing and lets
                      the media query decide.

                      The whole palette is re-themed at the TOKEN layer, so
                      these three buttons restyle ~2,900 class uses without a
                      single component knowing a theme exists. */}
                  <div className="flex items-center justify-between border-t border-ink-900/[0.08] px-4 py-[6.5px] text-[14px] text-ink-700">
                    <span>{t('Theme')}</span>
                    <div className="flex items-center gap-0.5 rounded-full bg-ink-900/[0.05] p-0.5">
                      {THEME_OPTIONS.map(({ value, Icon, label }) => (
                        <button
                          key={value}
                          type="button"
                          aria-label={label}
                          aria-pressed={theme === value}
                          title={label}
                          onClick={() => {
                            setTheme(value)
                            writeTheme(value)
                          }}
                          className={cx(
                            'flex h-7 w-7 items-center justify-center rounded-full transition-colors',
                            theme === value
                              ? 'bg-brand-500 text-white'
                              : 'text-ink-500 hover:bg-ink-900/[0.06]',
                          )}
                        >
                          <Icon size={13} />
                        </button>
                      ))}
                    </div>
                  </div>

                  {/* PREFERRED LANGUAGE. The same i18n instance AgentFabric
                      uses and the same `locale` key, so the choice follows the
                      person between the two products rather than being set
                      twice.

                      HONEST NOTE FOR WHOEVER READS THIS NEXT: 55 of the 58
                      non-English bundles in `agentfabric/i18n/locales` are
                      empty stubs (6 bytes: `{}`). Only en-US, hi-IN and ja-JP
                      carry strings. Picking anything else therefore changes
                      the stored preference and the document language but
                      leaves the copy in English -- and that is equally true of
                      AgentFabric's own picker today. The control is wired
                      correctly; the translations are the missing half. */}
                  <div className="flex items-center justify-between gap-3 border-t border-ink-900/[0.08] px-4 py-[6.5px] text-[14px] text-ink-700">
                    <span className="shrink-0">{t('Preferred Language')}</span>
                    <select
                      value={language}
                      onChange={(e) => {
                        const next = e.target.value
                        setLanguage(next)
                        void i18n.changeLanguage(next)
                        try {
                          localStorage.setItem('locale', next)
                        } catch {
                          /* a preference we cannot store is still applied now */
                        }
                      }}
                      className="min-w-0 flex-1 rounded-md border border-ink-900/[0.12] bg-paper px-2 py-1 text-[12px] text-ink-800"
                    >
                      {LANGUAGE_OPTIONS.map((o) => (
                        <option key={o.value} value={o.value}>
                          {o.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenu(false)
                      void onSignOut()
                    }}
                    className="group flex w-full items-center justify-between border-t border-ink-900/[0.08] px-4 py-3 text-left text-[14px] text-ink-700 transition-colors hover:bg-ink-900/[0.04] focus-visible:bg-ink-900/[0.04] focus-visible:outline-none"
                  >
                    <span>Sign out</span>
                    <LogOut
                      size={18}
                      aria-hidden
                      className="mr-3 opacity-0 transition-all duration-300 group-hover:translate-x-3 group-hover:opacity-100 group-focus-visible:translate-x-3 group-focus-visible:opacity-100"
                    />
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    </header>
  )
}

function initialsOf(me: any): string {
  const src = me?.display_name ?? me?.email ?? ''
  return (
    String(src)
      .split(/[\s_.@]/)
      .filter(Boolean)
      .map((w: string) => w[0])
      .join('')
      .slice(0, 2)
      .toUpperCase() || '··'
  )
}

/** The name to print. Matches AgentFabric: an email shows as its local part.
 *
 * The directory frequently holds the address in `display_name` too, so without
 * this the card reads `myadityas181@gmail.com` twice, once under the other. */
function nameOf(me: any): string {
  const src = String(me?.display_name ?? me?.email ?? '').trim()
  if (!src) return 'Signing in…'
  return src.includes('@') ? src.split('@')[0] : src
}

/** `super_admin` -> `Super Admin`, the spelling AgentFabric's menu uses. */
function titleCaseRole(role: string | null | undefined): string {
  const src = String(role ?? '').trim()
  if (!src) return '—'
  return src.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
}

// ---------------------------------------------------------------------------
function ShellSkeleton() {
  return (
    <div className="flex min-h-screen bg-page">
      <div className="hidden w-[252px] shrink-0 border-r border-ink-900/[0.07] bg-paper lg:block">
        <div className="h-[56px] border-b border-ink-900/[0.06]" />
        <div className="space-y-2 p-3">
          {Array.from({ length: 9 }).map((_, i) => (
            <div key={i} className="skeleton h-8 w-full" />
          ))}
        </div>
      </div>
      <div className="flex-1">
        <div className="h-[56px] border-b border-ink-900/[0.07] bg-paper" />
        <div className="mx-auto max-w-[1360px] space-y-3 p-7">
          <div className="skeleton h-24 w-full" />
          <div className="skeleton h-64 w-full" />
        </div>
      </div>
    </div>
  )
}

/** Rendered when a route resolves but the binding does not permit it. */
export function AccessDenied({
  action,
  requiredBinding,
  scope,
}: {
  action?: string
  requiredBinding?: string
  scope?: string
}) {
  return (
    <div className="mx-auto max-w-2xl py-16">
      <div className="border border-warn/30 bg-warn/[0.05] p-8">
        <div className="flex items-center gap-3">
          <ShieldAlert size={20} className="text-warn" />
          <h1 className="heading-page">Access denied</h1>
        </div>
        <p className="mt-3 text-[13.5px] leading-relaxed text-ink-600">
          Your acting binding does not permit this. Nothing about the object itself is implied by
          this message — a valid-but-foreign identifier returns the same shape, so existence never
          leaks.
        </p>
        <dl className="mt-5 space-y-2 border-t border-warn/20 pt-4 font-mono text-[12px]">
          {action && (
            <div className="flex gap-3">
              <dt className="w-32 shrink-0 text-ink-400">action</dt>
              <dd className="text-ink-800">{action}</dd>
            </div>
          )}
          {requiredBinding && (
            <div className="flex gap-3">
              <dt className="w-32 shrink-0 text-ink-400">requires</dt>
              <dd className="font-semibold text-ink-900">{requiredBinding}</dd>
            </div>
          )}
          {scope && (
            <div className="flex gap-3">
              <dt className="w-32 shrink-0 text-ink-400">at scope</dt>
              <dd className="text-ink-800">{scope}</dd>
            </div>
          )}
        </dl>
      </div>
    </div>
  )
}
