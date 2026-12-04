import { useEffect, useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import {
  ChevronLeft, ChevronsUpDown, Bell, LayoutGrid, ShieldCheck, Package,
  Tag, Clock, HelpCircle, LogOut, Sun, Moon, Monitor, UserCog,
  Trash2, X, Info,
} from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import { cx } from '../../components/ui'
import { apiGet } from '../../lib/http'
import { useSession } from '../../lib/session'
import {
  disableConsoleTheme,
  enableConsoleTheme,
  useTheme,
  type ThemePreference,
} from '../../lib/theme'

/**
 * The operator console shell.
 *
 * Deliberately the same SHAPE as AgentCore's admin surface -- collapsible
 * sidebar, thin header, avatar menu -- because that is the screen an operator
 * already knows, and two admin surfaces that look different are two things to
 * learn rather than one.
 *
 * It uses the `c-*` palette from index.css, which is AgentCore's token set
 * ported verbatim. The public landing and sign-in keep the PwC light branding
 * they were built with; the switch happens at sign-in, which is a boundary the
 * user already perceives.
 */

const NAV = [
  { to: '/console', end: true, label: 'Dashboard', icon: LayoutGrid },
  // NO ORGANISATIONS ENTRY. Its Organisations and Departments tabs are on User
  // Management now, so the rail offered two ways to the same answer. The ROUTE
  // is deliberately left mounted: Role bindings and Identities live only there,
  // and taking the link away is reversible while deleting the page is not.
  { to: '/console/users', label: 'User Management', icon: UserCog },
  { to: '/console/access-control', label: 'Access Control', icon: ShieldCheck },
  { to: '/console/packages', label: 'Packages', icon: Package },
  { to: '/console/releases', label: 'Release Management', icon: Tag },
  { to: '/console/settings', label: 'Platform Configurations', icon: Clock },
  { to: '/console/help', label: 'Help & Support', icon: HelpCircle },
]

const THEMES: { key: ThemePreference; icon: typeof Sun; label: string }[] = [
  { key: 'light', icon: Sun, label: 'Light' },
  { key: 'dark', icon: Moon, label: 'Dark' },
  { key: 'system', icon: Monitor, label: 'System' },
]

export function ConsoleLayout() {
  const [collapsed, setCollapsed] = useState(false)
  const email = useSession((s) => s.email)
  const role = useSession((s) => s.role)

  // The AgentCore release the console is looking at. Fetched once per mount
  // rather than kept in the session: a release is cut from this very console,
  // so a cached value would show the previous version to the person who just
  // published the new one. It is the only call in here that is not
  // operator-gated -- every signed-in user sees this line.
  const [release, setRelease] = useState('')
  const [notices, setNotices] = useState<{ text: string; to?: string }[]>([])
  const [dismissed, setDismissed] = useState<string[]>([])
  const [trayOpen, setTrayOpen] = useState(false)
  useEffect(() => {
    apiGet<{ version: string }>('/releases/current-version', { app: 'agentcore' })
      .then((r) => setRelease(r.version))
      .catch(() => setRelease(''))
  }, [])

  // WHAT THE BELL IS FOR. It had no handler and a red dot that never went
  // out, which is a standing claim of unread items that do not exist -- the
  // fastest way to teach someone to ignore a warning light.
  //
  // These are derived from the SAME /overview the dashboard reads, so the two
  // cannot disagree, and every one of them is a thing that is quiet when it
  // should not be. An empty list is the normal state and shows no dot.
  useEffect(() => {
    apiGet<{
      organisations: { not_active: number }
      people: { total: number; with_account: number }
      by_app: Record<string, {
        services: number
        last_reported: string | null
        current_version: string | null
      }>
    }>('', undefined, { base: '/platform/v1/overview' })
      .then((o) => {
        const found: { text: string; to?: string }[] = []
        for (const app of ['agentcore', 'helix'] as const) {
          const x = o.by_app[app]
          if (!x) continue
          if (x.services === 0) {
            found.push({
              text: `No ${app} service has ever reported its packages.`,
              to: '/console/packages',
            })
          } else if (x.last_reported) {
            const hours =
              (Date.now() - new Date(x.last_reported).getTime()) / 3_600_000
            if (hours > 24) {
              found.push({
                text: `${app} last reported packages ${Math.floor(hours / 24)}d ago.`,
                to: '/console/packages',
              })
            }
          }
          if (!x.current_version) {
            found.push({
              text: `${app} has never shipped a release.`,
              to: '/console/releases',
            })
          }
        }
        if (o.organisations.not_active > 0) {
          found.push({
            text: `${o.organisations.not_active} organisation(s) are not active.`,
            to: '/console/admin',
          })
        }
        const noAccount = o.people.total - o.people.with_account
        if (noAccount > 0) {
          found.push({
            text: `${noAccount} people have signed up but hold no product account.`,
            to: '/console/users',
          })
        }
        setNotices(found)
      })
      // A non-operator gets 403 here. That is not a fault to report in a
      // notification tray, so the bell simply stays quiet.
      .catch(() => setNotices([]))
  }, [])
  const signOut = useSession((s) => s.signOut)
  const preference = useTheme((s) => s.preference)
  const resolved = useTheme((s) => s.resolved)
  const setTheme = useTheme((s) => s.setTheme)
  const navigate = useNavigate()

  // The console owns the dark class; the public pages stay PwC light.
  useEffect(() => {
    enableConsoleTheme()
    return disableConsoleTheme
  }, [])

  const visibleNotices = notices.filter((n) => !dismissed.includes(n.text))

  const initials = (email ?? 'op').slice(0, 2).toUpperCase()

  return (
    <div className="flex min-h-screen bg-c-bg text-c-fg">
      <aside
        className={cx(
          'relative shrink-0 border-r border-c-border transition-[width] duration-200',
          collapsed ? 'w-[68px]' : 'w-[248px]',
        )}
      >
        {/* THE SAME MARK THE LANDING PAGE USES. The console previously carried
            a "MiCore" wordmark inherited from AgentCore's admin surface, which
            named a product this console is not — it serves Agent Fabric and
            Context Helix together, and that is what AgentHelix means.

            The PwC mark is an IMAGE, not redrawn: pages/public/LandingChrome
            records that a hand-drawn approximation of the swoosh was tried and
            never aligned.

            `pwcWordmark` is the same asset the landing, sign-in and sign-up
            pages use, so the console reads as the same product rather than a
            near-miss of it. NOT `pwcLogoDark` — that asset is byte-identical to
            `pwcLogo` (md5 a2a525ad…), so selecting between them on theme was
            dead code dressed as a dark-mode affordance.

            The wordmark is dark-on-transparent and would be all but invisible
            on the dark sidebar, so dark mode inverts it to white. Inverting is
            the lesser evil against redrawing: it changes the swoosh's colour
            but not its shape. A real light-on-dark asset should replace this
            when the brand pack provides one. */}
        <div className="flex h-[56px] items-center gap-3 px-4">
          <img
            src={ASSETS.pwcWordmark.src}
            alt={ASSETS.pwcWordmark.alt}
            className={cx(
              'h-[24px] w-auto shrink-0 object-contain',
              resolved === 'dark' && 'brightness-0 invert',
            )}
          />
          {!collapsed && (
            <span className="flex flex-col border-l border-c-border pl-3 leading-none">
              <span className="font-serif text-[15px] font-bold tracking-tight text-c-fg">
                AgentHelix
              </span>
              <span className="mt-[3px] text-[8.5px] font-semibold uppercase tracking-[0.16em] text-c-brand">
                Context &amp; Agent Fabric
              </span>
            </span>
          )}
        </div>

        {/* The collapse handle sits ON the border, as in the source. */}
        <button
          onClick={() => setCollapsed((c) => !c)}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          className="absolute -right-3 top-[76px] z-10 grid h-6 w-6 place-items-center rounded-full border border-c-border bg-c-card text-c-muted-fg shadow-sm hover:text-c-fg"
        >
          <ChevronLeft
            size={14}
            className={cx('transition-transform', collapsed && 'rotate-180')}
          />
        </button>

        <nav className="mt-2 space-y-1 px-3">
          {NAV.map(({ to, end, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              title={collapsed ? label : undefined}
              className={({ isActive }) =>
                cx(
                  'flex items-center gap-3 rounded-md px-3 py-2 text-[13px] transition-colors',
                  isActive
                    ? 'bg-c-accent font-medium text-c-accent-fg'
                    : 'text-c-muted-fg hover:bg-c-muted hover:text-c-fg',
                )
              }
            >
              <Icon size={16} className="shrink-0" />
              {!collapsed && <span className="truncate">{label}</span>}
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[56px] items-center justify-end gap-3 border-b border-c-border px-6">
          {/* AGENTCORE'S TRAY, not a menu. Its notifications open as a
              right-hand panel with a title, per-row dismiss and a clear-all --
              an operator who knows that screen should not have to learn a
              second shape for the same idea.

              Dismissal is LOCAL and deliberately not persisted: these are
              derived facts, not messages. Clearing "helix has never shipped a
              release" does not make it untrue, so it comes back on reload --
              which is honest, and better than a read-flag that hides a
              standing condition for ever. */}
          <div className="relative">
            <button
              onClick={() => setTrayOpen((o) => !o)}
              aria-label={
                visibleNotices.length
                  ? `Notifications (${visibleNotices.length})`
                  : 'Notifications, none'
              }
              className="relative rounded text-c-muted-fg outline-none hover:text-c-fg focus-visible:ring-2 focus-visible:ring-c-ring"
            >
              <Bell size={17} />
              {visibleNotices.length > 0 && (
                <span className="absolute -right-0.5 -top-0.5 h-1.5 w-1.5 rounded-full bg-c-brand" />
              )}
            </button>

            {trayOpen && (
              <>
                {/* Click-away. A tray that only closes by its X is a tray
                    people leave open over the thing they wanted to read. */}
                <div
                  className="fixed inset-0 z-40"
                  onClick={() => setTrayOpen(false)}
                />
                <div className="absolute right-0 top-[34px] z-50 w-[380px] rounded-lg border border-c-border bg-c-popover text-c-popover-fg shadow-xl">
                  <div className="flex items-center justify-between border-b border-c-border px-4 py-3">
                    <p className="text-[14px] font-semibold">Notifications</p>
                    <div className="flex items-center gap-1">
                      <button
                        onClick={() => setDismissed(notices.map((n) => n.text))}
                        aria-label="Clear all"
                        disabled={visibleNotices.length === 0}
                        className="rounded p-1 text-c-muted-fg hover:bg-c-muted hover:text-c-fg disabled:opacity-40"
                      >
                        <Trash2 size={15} />
                      </button>
                      <button
                        onClick={() => setTrayOpen(false)}
                        aria-label="Close"
                        className="rounded p-1 text-c-muted-fg hover:bg-c-muted hover:text-c-fg"
                      >
                        <X size={15} />
                      </button>
                    </div>
                  </div>

                  <div className="max-h-[60vh] overflow-y-auto p-2">
                    {visibleNotices.length === 0 ? (
                      <p className="px-2 py-6 text-center text-[12.5px] text-c-muted-fg">
                        Nothing to report.
                      </p>
                    ) : (
                      visibleNotices.map((n) => (
                        <div
                          key={n.text}
                          className="mb-2 flex items-start gap-2.5 rounded-md bg-c-muted/50 px-3 py-2.5 last:mb-0"
                        >
                          <Info size={15} className="mt-px shrink-0 text-c-brand" />
                          <button
                            onClick={() => {
                              if (n.to) navigate(n.to)
                              setTrayOpen(false)
                            }}
                            className="flex-1 text-left text-[12.5px] leading-relaxed hover:underline"
                          >
                            {n.text}
                          </button>
                          <button
                            onClick={() => setDismissed((d) => [...d, n.text])}
                            aria-label="Dismiss"
                            className="shrink-0 rounded p-0.5 text-c-muted-fg hover:text-c-fg"
                          >
                            <X size={13} />
                          </button>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </>
            )}
          </div>

          <DropdownMenu.Root>
            <DropdownMenu.Trigger className="flex items-center gap-1.5 rounded-full border border-c-border px-1 py-1 text-c-fg outline-none focus-visible:ring-2 focus-visible:ring-c-ring">
              <span className="grid h-7 w-7 place-items-center rounded-full bg-c-muted text-[11px] font-semibold">
                {initials}
              </span>
              <ChevronsUpDown size={13} className="text-c-muted-fg" />
            </DropdownMenu.Trigger>

            <DropdownMenu.Portal>
              <DropdownMenu.Content
                align="end"
                sideOffset={8}
                className="z-50 w-[320px] rounded-lg border border-c-border bg-c-popover p-1 text-c-popover-fg shadow-lg"
              >
                <div className="flex items-start gap-3 px-3 py-3">
                  <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-c-muted text-[12px] font-semibold">
                    {initials}
                  </span>
                  <div className="min-w-0">
                    <p className="truncate text-[13px] font-semibold">
                      {role === 'root' ? 'root' : (email ?? 'operator')}
                    </p>
                    <p className="truncate text-[11.5px] text-c-muted-fg">{email}</p>
                    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 text-[11.5px]">
                      <dt className="text-c-muted-fg">Role</dt>
                      <dd className="font-medium">{role === 'root' ? 'Root' : role ?? '—'}</dd>
                      <dt className="text-c-muted-fg">Release</dt>
                      <dd className="font-medium">{release ? `v${release}` : 'unreleased'}</dd>
                    </dl>
                  </div>
                </div>

                <DropdownMenu.Separator className="my-1 h-px bg-c-border" />

                <DropdownMenu.Item
                  onSelect={() => navigate('/console/access-control')}
                  className="cursor-pointer rounded px-3 py-2 text-[13px] outline-none data-[highlighted]:bg-c-accent"
                >
                  Access Control
                </DropdownMenu.Item>

                <DropdownMenu.Separator className="my-1 h-px bg-c-border" />

                <div className="flex items-center justify-between px-3 py-2">
                  <span className="text-[13px]">Theme</span>
                  <div className="flex items-center gap-1">
                    {THEMES.map(({ key, icon: Icon, label }) => (
                      <button
                        key={key}
                        onClick={() => setTheme(key)}
                        aria-label={label}
                        aria-pressed={preference === key}
                        className={cx(
                          'grid h-7 w-7 place-items-center rounded-md transition-colors',
                          preference === key
                            ? 'bg-c-brand text-white'
                            : 'text-c-muted-fg hover:bg-c-muted hover:text-c-fg',
                        )}
                      >
                        <Icon size={14} />
                      </button>
                    ))}
                  </div>
                </div>

                <DropdownMenu.Separator className="my-1 h-px bg-c-border" />

                <DropdownMenu.Item
                  onSelect={() => {
                    // `replace`, so the console the user just left is not one
                    // Back press away. The bfcache guard installed in main.tsx
                    // covers the case where the browser restores it anyway.
                    void signOut().finally(() => navigate('/signin', { replace: true }))
                  }}
                  className="flex cursor-pointer items-center justify-between rounded px-3 py-2 text-[13px] outline-none data-[highlighted]:bg-c-accent"
                >
                  Logout <LogOut size={14} />
                </DropdownMenu.Item>
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>
        </header>

        {/* `console-ui` is the hook for design/console-restyle.css. Every
            console page renders through this one element, so the restyle
            reaches all of them -- including pages added later -- without
            each having to opt in. */}
        <main className="console-ui min-w-0 flex-1 px-6 py-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}

/** Page heading, so every console page starts the same way. */
export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string
  subtitle?: string
  actions?: React.ReactNode
}) {
  return (
    <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 className="text-[22px] font-semibold tracking-tight">{title}</h1>
        {subtitle && (
          <p className="mt-1 max-w-[80ch] text-[13px] text-c-muted-fg">{subtitle}</p>
        )}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  )
}
