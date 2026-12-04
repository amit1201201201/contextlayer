import { useEffect } from 'react'
import { HashRouter, Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './shell/AppShell'
import { AdminLayout } from './shell/AdminLayout'
import { CONSOLE_SIGNIN_URL } from './lib/session'
import { Landing } from './pages/public/Landing'
import {
  AccessDenied,
  Degraded,
  NotFound,
  QuotaExceeded,
} from './pages/states/PlatformStates'
import { Dashboard } from './pages/areas/Dashboard'
import { FinOps } from './pages/areas/FinOps'
import { MyWork } from './pages/areas/MyWork'
import { Operations } from './pages/areas/Operations'
import { Governance } from './pages/areas/Governance'
import { Administration } from './pages/areas/Administration'
import { Copilot } from './pages/areas/Copilot'
import { LakePortfolio } from './pages/lake/LakePortfolio'
import { LakeCockpit } from './pages/lake/LakeCockpit'
import { TabOverview } from './pages/lake/TabOverview'
import { TabCompose } from './pages/lake/TabCompose'
import TabOntology from './pages/lake/TabOntology'
import TabRules from './pages/lake/TabRules'
import TabKnowledge from './pages/lake/TabKnowledge'
import TabFabric from './pages/lake/TabFabric'
import { TabGraph } from './pages/lake/TabGraph'
import { TabAtlas } from './pages/lake/TabAtlas'
import { TabPulse } from './pages/lake/TabPulse'
import { TabRelease } from './pages/lake/TabRelease'
import { TabPlayground } from './pages/lake/TabPlayground'
import { TabSettings } from './pages/lake/TabSettings'
import { TabProducts } from './pages/lake/TabProducts'
import { TabGovern } from './pages/lake/TabGovern'
import { ProductCockpit } from './pages/product/ProductCockpit'
import { ProductOverview } from './pages/product/ProductOverview'
import { ProductOntology } from './pages/product/ProductOntology'
import { ProductGraphBuild } from './pages/product/ProductGraphBuild'
import { ProductMethods } from './pages/product/ProductMethods'
import { ProductMetrics } from './pages/product/ProductMetrics'
import { ProductContext } from './pages/product/ProductContext'
import { ProductAtlas } from './pages/product/ProductAtlas'
import { ProductGraph } from './pages/product/ProductGraph'
import { ProductPulse } from './pages/product/ProductPulse'
import { ProductRelease } from './pages/product/ProductRelease'
import { ProductPlaygroundTab } from './pages/product/ProductPlaygroundTab'
import { ProductSettings } from './pages/product/ProductSettings'
import { Connections } from './pages/catalogue/Connections'
import { ConnectionWizard } from './pages/catalogue/ConnectionWizard'
import { ConnectionDetail } from './pages/catalogue/ConnectionDetail'
import { Models } from './pages/catalogue/Models'
import { CatalogueHub } from './pages/catalogue/CatalogueHub'
import { McpServers } from './pages/catalogue/McpServers'
import { ReferenceTools } from './pages/catalogue/ReferenceTools'
import { Skills } from './pages/catalogue/Skills'
import { TypeRegistry } from './pages/catalogue/TypeRegistry'
import { Exchange } from './pages/catalogue/Exchange'
import ConceptProfile from './pages/atlas/ConceptProfile'
import { useSession } from './lib/session'

/**
 * Routing mirrors the navigation model: a public face, then the authenticated
 * shell holding the **nine** sections, and inside Lakes the object-first
 * cockpit whose tabs are lenses on one lake rather than separate destinations.
 *
 * Every detail view is a route with a URL — dialogs are for confirmations only.
 * An engineer must be able to send a colleague a link to a failing run at 3am.
 */
/**
 * `/helix/#/signin` no longer exists. Send the caller to the one that does.
 *
 * A component rather than `<Navigate>` because the destination is outside this
 * router: `/#/signin` is the console's entry point, not a Helix route. Runs in
 * an effect so React is never asked to navigate during render.
 */
function ToConsoleSignIn() {
  useEffect(() => {
    window.location.replace(CONSOLE_SIGNIN_URL)
  }, [])
  return null
}

export function App() {
  const bootstrap = useSession((s) => s.bootstrap)

  // Resolve the acting identity once, before any guarded route renders.
  useEffect(() => {
    void bootstrap()
  }, [bootstrap])

  return (
    <HashRouter>
      <Routes>
        {/* Public */}
        <Route path="/" element={<Landing />} />
        {/* /signin IS GONE. Helix does not authenticate anybody -- identity is
            the control plane's, and the form that used to live here could
            collect a password but had nowhere to send it.

            Kept as a redirect rather than deleted outright so that an old
            bookmark or a stale link lands on the real sign-in instead of the
            catch-all below, which would have sent it to the marketing page
            and left the person wondering where the login went. */}
        <Route path="/signin" element={<ToConsoleSignIn />} />

        {/* Authenticated shell */}
        {/* ADMINISTRATION SITS OUTSIDE THE SHELL, like AgentFabric's Admin
            Page. It is reached from the account menu rather than the rail, so
            it gets the whole width and its own way back instead of rendering
            inside navigation it is not part of.

            Still inside the router's authenticated area: `AdminLayout` runs the
            same session guard the shell does, because a page being outside the
            rail is a layout decision and never an authorisation one. */}
        <Route path="/administration" element={<AdminLayout />}>
          <Route index element={<Administration />} />
        </Route>
        <Route element={<AppShell />}>
          <Route path="dashboard" element={<Dashboard />} />
          <Route path="work" element={<MyWork />} />

          <Route path="lakes" element={<LakePortfolio />} />
          <Route path="lakes/:lakeId" element={<LakeCockpit />}>
            {/* Products is the landing tab; Overview is hidden for now.
                `TabOverview` is still imported and still mounts if this line
                goes back to `<TabOverview />` — nothing about it was deleted. */}
            <Route index element={<Navigate to="products" replace />} />
            <Route path="compose" element={<TabCompose />} />
            <Route path="ontology" element={<TabOntology />} />
            <Route path="rules" element={<TabRules />} />
            <Route path="knowledge" element={<TabKnowledge />} />
            {/* Graph is a face on the Atlas now. The route redirects rather
                than 404s: a bookmark and a ledger deep link both still land. */}
            <Route path="graph" element={<Navigate to="../atlas" replace />} />
            <Route path="fabric" element={<TabFabric />} />
            {/* The old address still resolves. Lineage is a lens inside the
                Fabric now, and a bookmark or a ledger deep link must not 404
                because a tab was reorganised. */}
            <Route path="lineage" element={<Navigate to="../fabric" replace />} />
            <Route path="atlas" element={<TabAtlas />} />
            <Route path="products" element={<TabProducts />} />
            <Route path="release" element={<TabRelease />} />
            <Route path="pulse" element={<TabPulse />} />
            <Route path="playground" element={<TabPlayground />} />
            <Route path="govern" element={<TabGovern />} />
            <Route path="settings" element={<TabSettings />} />
            {/* The concept's permanent address. A splat, because concept paths
                contain slashes — `rules/allergy-conflict-prescribing-check` is
                one path, not a route hierarchy. */}
            <Route path="concepts/*" element={<ConceptProfile />} />
          </Route>

          {/* The Context Product cockpit — a peer of the lake cockpit, not a
              tab inside it. A product is the thing that gets built, versioned
              and served, so it gets its own URL, its own object header and its
              own tab set. `/products/:id` is deliberately NOT nested under the
              lake path: a product is reachable directly from Operations, from
              a grant, from a ledger entry and from a shared link, and none of
              those callers should have to know the lake's id to construct it. */}
          <Route path="products/:productId" element={<ProductCockpit />}>
            {/* OPENS ON DATA FABRIC, because that is where the build starts.
                The Overview tab is hidden (`SHOW_OVERVIEW_TAB` in the
                cockpit), and landing on a route whose tab is not in the strip
                shows a page with nothing highlighted — the reader's first
                question becomes "where am I". The Overview component is still
                mounted below at `overview`, so nothing that links to it
                breaks; restore the tab and this redirect is the one line to
                take back out. */}
            <Route index element={<Navigate to="fabric" replace />} />
            <Route path="overview" element={<ProductOverview />} />
            {/* The same Compose component the lake mounts. One pipeline, two
                scopes — it reads `productId` from the outlet and writes that
                product's own layer instead of the shared one. */}
            <Route path="compose" element={<TabCompose />} />
            {/* Same story for both of these: the backend has taken product_id
                since the overlay landed, and the frontend never had a door to
                pass it from. TabRules is mounted verbatim — it reads lakeId and
                productId from the outlet, and the product cockpit provides
                both. */}
            <Route path="methods" element={<ProductMethods />} />
            {/* Additive. Every route above and below is untouched: this is one
                more surface, not a replacement for any of them, so a product
                using another method loses nothing by its existence. */}
            <Route path="graph-build" element={<ProductGraphBuild />} />
            <Route path="ontology" element={<ProductOntology />} />
            <Route path="context" element={<ProductContext />} />
            {/* The two tabs this replaced. Redirected rather than deleted: a
                bookmarked /rules that 404s reads as the product having broken,
                and the content those screens showed is in the Atlas. */}
            <Route path="rules" element={<Navigate to="../atlas" replace />} />
            <Route path="metrics" element={<Navigate to="../atlas" replace />} />
            <Route path="atlas" element={<ProductAtlas />} />
            <Route path="graph" element={<Navigate to="../atlas" replace />} />
            {/* Mounted verbatim from the lake. Each reads `lakeId` and
                `productId` from the outlet context, and the product cockpit
                supplies both — so the product sees its OWN layer rather than
                the lake's, without a second implementation to drift. */}
            <Route path="fabric" element={<TabFabric />} />
            <Route path="lineage" element={<Navigate to="../fabric" replace />} />
            {/* PRODUCT PULSE, not the lake's. The lake tab shows the change
                stream under its sources; this one carries the schedule that
                refreshes THIS product and the approval that lets the refreshed
                bundle serve. Mounting the lake tab here showed an operator a
                feed where a control belonged. */}
            <Route path="pulse" element={<ProductPulse />} />
            <Route path="govern" element={<TabGovern />} />
            <Route path="interchange" element={<TabKnowledge />} />
            <Route path="release" element={<ProductRelease />} />
            <Route path="playground" element={<ProductPlaygroundTab />} />
            <Route path="settings" element={<ProductSettings />} />
            {/* Product-scoped concept pages resolve through the overlay: a
                forked concept shows this product's own version. */}
            <Route path="concepts/*" element={<ConceptProfile />} />
          </Route>

          <Route path="operations" element={<Operations />} />
          {/* Merged by product decision: one section, two views inside it.
              The ledger and the traces stay distinct DATA — a governance number
              still never comes from a sampled span. */}
          <Route path="observability" element={<Navigate to="/finops" replace />} />
          <Route path="observability/governance" element={<Governance />} />
          <Route path="governance" element={<Navigate to="/observability/governance" replace />} />
          {/* The Catalogue is a HUB with shelves, not one tabbed table. It
              previously linked nowhere, which left the connector catalogue and
              the model catalogue reachable only by typing their URLs — the
              product's whole approved supply chain, invisible. */}
          {/* The ledger keeps its own route — FinOps replaced it in the rail,
              not in the router: an auditor with a bookmark still lands on it. */}
          <Route path="finops" element={<FinOps />} />
          <Route path="catalogue" element={<CatalogueHub />} />
          <Route path="catalogue/connections" element={<Connections />} />
          {/* `new` is declared BEFORE `:connectionId` so it is never captured
              as an id. React Router ranks static segments above dynamic ones
              regardless of order, but the order says the intent out loud. */}
          <Route path="catalogue/connections/new" element={<ConnectionWizard />} />
          <Route path="catalogue/connections/:connectionId" element={<ConnectionDetail />} />
          <Route path="catalogue/models" element={<Models />} />
          {/* The estate of robots: who reads a product, and how to stop them. */}
          {/* THE CONSUMERS PAGE IS GONE, and the address still answers.
              Sharing a product now happens on the product's own row in
              Operations — the same service account, the same grant, the same
              maker/checker rule, reached from where the product is. A
              bookmark or an old link lands where the work moved to rather
              than on a 404 that reads as "outside your scope". */}
          <Route path="catalogue/consumers" element={<Navigate to="/operations" replace />} />
          <Route path="catalogue/mcp" element={<McpServers />} />
          <Route path="catalogue/tools" element={<ReferenceTools />} />
          <Route path="catalogue/skills" element={<Skills />} />
          <Route path="catalogue/types" element={<TypeRegistry />} />
          <Route path="catalogue/exchange" element={<Exchange />} />
          <Route path="copilot" element={<Copilot />} />

          {/* The four states a page can be in that are not "here is your data".
              Routed as well as rendered inline, so a redirect can land on one
              and so they can be linked to from an email or a ticket. */}
          <Route path="denied" element={<AccessDenied />} />
          <Route path="quota" element={<QuotaExceeded />} />
          <Route path="degraded" element={<Degraded />} />

          {/* A mistyped address is answered, not swallowed. This used to be
              `<Navigate to="/" />` at the top level, which dropped anyone with a
              stale or slightly wrong deep link onto the marketing page having
              destroyed the one piece of evidence — the URL — that would have
              explained it.

              It lives INSIDE the shell so the page keeps its navigation: the
              most useful thing to offer somebody who has landed nowhere is the
              way back. The shell is pathless, so this still matches every
              unmatched address, and an unauthenticated visitor is bounced to
              sign-in by the shell's own guard before it renders. */}
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </HashRouter>
  )
}
