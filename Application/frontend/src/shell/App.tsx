import { HashRouter, Navigate, Route, Routes } from 'react-router-dom'
import { RequireSession } from './components/RequireSession'
import { Landing } from './pages/public/Landing'
import { SignIn } from './pages/public/SignIn'
import { SignUp } from './pages/public/SignUp'
import { ConsoleLayout } from './pages/console/Layout'
import { Admin } from './pages/console/Console'
import { AccessControl } from './pages/console/AccessControl'
import { Settings } from './pages/console/Settings'
import { Packages } from './pages/console/Packages'
import { ReleaseManagement } from './pages/console/ReleaseManagement'
import { Users } from './pages/console/Users'
import { Help } from './pages/console/Help'
import { Dashboard } from './pages/console/Dashboard'
import { NotBuilt } from './components/ui'

/**
 * The platform shell — the front door, and only the front door.
 *
 * Upstream this file mounted an authenticated `AppShell` and roughly fifty
 * routes (lakes, products, catalogue, governance, observability...). None of
 * them are here, deliberately: this app is a landing page, a sign-in screen,
 * and a redirect into whichever product you picked. Everything behind the
 * login is served by AgentCore on its own origin.
 *
 * HashRouter is kept from the source. It means URLs look like `#/signin` and
 * no server-side history fallback is needed, which is one less thing to get
 * wrong when this is eventually served as static files behind nginx.
 */
export function App() {
  return (
    <HashRouter>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/signin" element={<SignIn />} />
        <Route path="/signup" element={<SignUp />} />
        {/* Operator only. The guard inside the console is convenience; the
            control plane's require_operator is the actual authorisation --
            anyone can edit a store in devtools, nobody can forge a signature. */}
        <Route
          path="/console"
          element={
            <RequireSession>
              <ConsoleLayout />
            </RequireSession>
          }
        >
          <Route index element={<Dashboard />} />
          <Route path="admin" element={<Admin />} />
          <Route path="access-control" element={<AccessControl />} />
          <Route path="settings" element={<Settings />} />
          <Route path="packages" element={<Packages />} />
          <Route path="releases" element={<ReleaseManagement />} />
          <Route path="users" element={<Users />} />
          <Route path="help" element={<Help />} />
          {/* Anything else UNDER /console stays under /console. Without this
              the top-level "*" below catches it and redirects to the public
              landing page, so clicking "Help & Support" -- a nav item with no
              route yet -- threw the operator out of the console entirely. */}
          <Route
            path="*"
            element={
              <NotBuilt
                what="This console page"
                detail="It is in the plan but not built yet. Every other item in the sidebar works."
              />
            }
          />
        </Route>
        {/* Anything else is the front door. There is nothing else to be. */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </HashRouter>
  )
}
