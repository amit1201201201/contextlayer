import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowRight,
  BarChart3,
  Boxes,
  ChevronRight,
  Cpu,
  Database,
  GitBranch,
  History,
  Layers,
  Lock,
  Plug,
  Share2,
  ShieldCheck,
  Sparkles,
  Users,
  Workflow,
} from 'lucide-react'
import { ASSETS } from '../../../design/assets'
import heroOffice from '../../../design/assets/pwc-full/hero-office.jpg'
import { TrustScenarios } from '../../../design/TrustScenarios'
import { ValueFlow } from '../../../design/ValueFlow'
import { useReveal } from '../../lib/reveal'
import { applyTheme, readTheme } from '../../lib/theme'
import { CONSOLE_SIGNIN_URL } from '../../lib/session'
import { LandingLocaleProvider, NAV_LABELS, useLandingLocale } from '../../../design/landingLocale'
import { HelixBackdrop, LandingNav, scrollToSection } from './LandingChrome'

/**
 * **PwC AgentHelix** — the Core Platform landing page.
 *
 * This page is about the *platform*, not Context Helix alone. AgentHelix is one
 * platform with two engines — Context Helix, which compiles governed meaning,
 * and Agent Fabric, which orchestrates agents over it — and the page is
 * organised around that claim, because it is what distinguishes the product
 * from a catalogue on one side and an agent framework on the other.
 *
 * **Nothing here reads live data.** It is a home page: no KPI strip pulled from
 * the database, no counts, no health. A marketing surface that queries the
 * warehouse fails the moment the warehouse does, and the person it fails for is
 * a prospect rather than an operator. Every figure on this page is a property
 * of the architecture — true whether or not anything is running.
 *
 * Kept in step with `src/shell/pages/public/Landing.tsx` — the two entry points
 * share this page's content and structure so they never disagree with each
 * other. Only the sign-in mechanism differs: this router hands off to the
 * console origin via a plain `<a>`, rather than an in-app `<Link>`.
 */

function useNav() {
  const { locale } = useLandingLocale()
  const t = NAV_LABELS[locale]
  return [
    { label: t.platform, href: '#platform' },
    { label: t.helix, href: '#helix' },
    { label: t.agents, href: '#agents' },
    { label: t.trust, href: '#trust' },
    { label: t.architecture, href: '#architecture' },
  ]
}

// The eight-capability strip that once rendered here as icon cards became a
// peach tab band (`src/design/DomainExplorer.tsx`), and is now off the page
// altogether: eight labels over a photograph is eight things to read before the
// first sentence of the argument. `FlowSection` carries the hero instead. The
// icon set (`./CapabilityIcons`) is no longer used by this page.

const HELIX_FEATURES = [
  {
    icon: <Sparkles size={19} />,
    title: 'Context Composer & Autopilot',
    body: 'Brief the platform in plain language. Autopilot reads the discovered schema first, then returns a reviewable composition plan — including what it will not do — before a single concept is written.',
  },
  {
    icon: <Share2 size={19} />,
    title: 'Knowledge graph & ontologies',
    body: 'Meaning compiles into a typed graph with seven edge families and a governed type registry — not undifferentiated vector chunks. Both business time and record time are carried, so history is a question with an answer.',
  },
  {
    icon: <Users size={19} />,
    title: 'Context Atlas & stewardship',
    body: 'Domain stewards verify, correct and certify. Every AI-authored concept arrives unverified, and editing a certified one resets it. Nothing reaches a production agent unchecked.',
  },
  {
    icon: <GitBranch size={19} />,
    title: 'Dev → Test → Prod gates',
    body: 'Meaning is versioned like software. A candidate is frozen, evaluated against a golden suite, and approved by somebody who did not author it before anything is served.',
  },
]

const AGENT_FEATURES = [
  {
    icon: <Workflow size={19} />,
    title: 'Low-code canvas',
    body: 'Drag-and-drop agent nodes, graph flows and tool bindings. A visual builder for branching agentic logic, under the same governance as everything else on the platform.',
  },
  {
    icon: <Plug size={19} />,
    title: 'MCP tool binding',
    body: 'Attach Context Helix products, databases and external APIs over the standard Model Context Protocol. One policy door, whichever transport an agent arrives on.',
  },
  {
    icon: <ShieldCheck size={19} />,
    title: 'Human-in-the-loop',
    body: 'Pause execution at high-risk steps for explicit approval. The approval is a governed act with a named human on it, not a callback somebody can disable.',
  },
  {
    icon: <Cpu size={19} />,
    title: 'IDE-native',
    body: 'Install into VS Code, Cursor, Claude Code or the web client. An agent gets the same governed context a person would, under its own grant.',
  },
]

const CATALOGUE = [
  { icon: <Database size={17} />, title: 'Connections', body: 'Warehouses, databases and document folders — read in place, never copied.' },
  { icon: <Cpu size={17} />, title: 'Models', body: 'Which models are allowed, under whose key, bound to which job.' },
  { icon: <Plug size={17} />, title: 'MCP servers', body: 'The hardened endpoints agents connect to, and the config they need.' },
  { icon: <Boxes size={17} />, title: 'Reference tools', body: 'Effective-dated FX, calendar and tax data behind deterministic arithmetic.' },
  { icon: <Layers size={17} />, title: 'Type registry', body: 'The node and edge types the organisation sanctions — a registry, not an enum.' },
  { icon: <Share2 size={17} />, title: 'Internal exchange', body: 'Finished products other teams published, with their trust signals.' },
]

// The four trust guarantees now render through `src/design/TrustScenarios.tsx`
// — the reference's selectable scenario-bar pattern — so their copy lives
// there, beside the enforcement detail each bar reveals.

const UNITS = [
  { name: 'Context Core', body: 'Graph, ontology, retrieval, attestation and the compile pipeline.' },
  { name: 'Agent Runtime', body: 'Orchestration, tool binding, guardrails and the approval nodes.' },
  { name: 'Gateway', body: 'The public door — ask, primitives, MCP and the policy enforcement point.' },
  { name: 'Workers', body: 'Derivation, embedding, freshness sweeps and quality snapshots.' },
  { name: 'Sandbox', body: 'The attester. No platform credentials, no egress, no model.' },
  { name: 'Studio', body: 'The console both engines are operated from.' },
]

export function Landing() {
  return (
    <LandingLocaleProvider>
      <LandingBody />
    </LandingLocaleProvider>
  )
}

function LandingBody() {
  useReveal()
  const NAV = useNav()

  /* The front door stays PwC light whatever the OS prefers — this entry
     imports theme.css (the signed-in app's dark palette), and under a dark
     system the landing rendered half-dark: dark utility bar, muddy hero fade.
     Stamp light while mounted; restore the reader's preference on the way in. */
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', 'light')
    return () => applyTheme(readTheme())
  }, [])

  return (
    <div className="landing-page min-h-screen bg-white font-sans text-ink-800 [overflow-x:clip]">
      <LandingScrollIndicator />
      <LandingNav links={NAV} />
      <Hero />
      {/* THE ARGUMENT, IMMEDIATELY AFTER THE CLAIM. This slot held a tab
          band of eight labels over a photograph — eight things to read
          before the first sentence of the case. The flow diagram IS the
          case: every system of record you already run, read in place, and
          six governed planes on the other side. */}
      <FlowSection />
      <Engines />
      <HelixEngine />
      <AgentEngine />
      <CatalogueBand />
      <Trust />
      <Architecture />
      <CallToAction />
      <Footer />
    </div>
  )
}

/**
 * A real, draggable scroll thumb — the native one is hidden on this page
 * (`html:has(.landing-page)` in pwc.css) so the overlay can reach the
 * physical edge of the window. It used to be `pointer-events-none` with a
 * `mix-blend-difference` white fill: nothing to grab, and a colour that
 * reads differently over every section it crosses (crisp on the dark
 * bands, muddy grey on white) rather than one deliberate colour.
 *
 * It was then a solid brand orange, which fixed the legibility problem
 * but traded it for a worse one: every other scrollbar in the platform is
 * `pwc.css`'s neutral `rgba(20, 23, 28, …)` thumb at 0.14 / 0.26 opacity,
 * so the one page with a custom scrollbar also looked like the one page
 * with a DIFFERENT scrollbar. Same neutral, same weight class now (0.18 /
 * 0.32 / 0.48 -- close enough to read as the same treatment, not a
 * separately-tuned one). It does NOT lean on extra opacity to survive the
 * dark CTA band; the fixed white ring (`shadow-[0_0_0_1px_…]`) already on
 * the thumb is what carries legibility there, so the fill stays honest to
 * the platform's actual weight instead of being darkened for one section.
 *
 * Kept in step with the shell's copy.
 */
function LandingScrollIndicator() {
  const [thumb, setThumb] = useState({ top: 4, height: 44, visible: false })
  const [dragging, setDragging] = useState(false)
  const trackRef = useRef({ top: 4, height: 44, maxScroll: 0, trackHeight: 0 })

  const recompute = useCallback(() => {
    const viewport = window.innerHeight
    const pageHeight = document.documentElement.scrollHeight
    const maxScroll = pageHeight - viewport
    const trackHeight = Math.max(0, viewport - 8)
    const height = Math.max(44, trackHeight * (viewport / pageHeight))
    const top = 4 + (maxScroll > 0 ? (trackHeight - height) * (window.scrollY / maxScroll) : 0)
    trackRef.current = { top, height, maxScroll, trackHeight }
    setThumb({ top, height, visible: maxScroll > 0 })
  }, [])

  useEffect(() => {
    recompute()
    window.addEventListener('scroll', recompute, { passive: true })
    window.addEventListener('resize', recompute)
    const observer = new ResizeObserver(recompute)
    observer.observe(document.body)
    return () => {
      window.removeEventListener('scroll', recompute)
      window.removeEventListener('resize', recompute)
      observer.disconnect()
    }
  }, [recompute])

  const onPointerDown = (e: React.PointerEvent) => {
    e.preventDefault()
    setDragging(true)
    const startY = e.clientY
    const { top: startTop, height, maxScroll, trackHeight } = trackRef.current
    const range = Math.max(1, trackHeight - height)

    const onMove = (ev: PointerEvent) => {
      const deltaTrack = ev.clientY - startY
      const nextTop = Math.min(4 + range, Math.max(4, startTop + deltaTrack))
      window.scrollTo({ top: ((nextTop - 4) / range) * maxScroll })
    }
    const onUp = () => {
      setDragging(false)
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }

  if (!thumb.visible) return null

  return (
    <span
      role="scrollbar"
      aria-orientation="vertical"
      aria-label="Scroll page"
      onPointerDown={onPointerDown}
      className={`fixed right-[3px] z-[100] w-[9px] cursor-grab touch-none rounded-full bg-[rgba(20,23,28,0.18)] shadow-[0_0_0_1px_rgba(255,255,255,0.5)] transition-colors hover:bg-[rgba(20,23,28,0.32)] active:cursor-grabbing ${
        dragging ? 'bg-[rgba(20,23,28,0.48)]' : ''
      }`}
      style={{ top: thumb.top, height: thumb.height }}
    />
  )
}

// ---------------------------------------------------------------------------
/** The breadcrumb bar under the nav — pwc.com places one on every editorial
 *  page, and it is half of what makes the header read as pwc.com rather than
 *  as a generic SaaS navbar. Static: this is the landing page's position in
 *  the estate, not a router trail. */
// ---------------------------------------------------------------------------
// THE FLOATING SECTION DOCK IS GONE. It offered the same five destinations
// as the nav sitting `sticky top-0` above it, and appeared the moment you
// scrolled past the hero — the same moment the sticky nav is already on
// screen. Two navigation surfaces pointing at the same five places, both
// visible at once, is clutter with a shadow under it, not an affordance. A
// floating dock earns its keep when the primary nav is NOT always on screen;
// here it never reached a destination the nav above it didn't already give.
// Kept in step with the shell's copy.
// ---------------------------------------------------------------------------
/** What the fabric does, in six phrases — the strip above the flow diagram. */
const CAPABILITIES = [
  { icon: <Layers size={26} strokeWidth={1.6} />, title: 'Connect Everywhere',
    body: 'Read data where it lives across clouds, apps and databases.' },
  { icon: <ShieldCheck size={26} strokeWidth={1.6} />, title: 'Verify & Govern',
    body: 'Apply policy, data quality and lineage for trusted, audit-ready context.' },
  { icon: <Share2 size={26} strokeWidth={1.6} />, title: 'Orchestrate Agents',
    body: 'Coordinate multi-agent workflows with memory, tools and approvals.' },
  { icon: <BarChart3 size={26} strokeWidth={1.6} />, title: 'Deliver Outcomes',
    body: 'Surface insights and actions in the flow of work with guardrails.' },
  { icon: <Lock size={26} strokeWidth={1.6} />, title: 'Secure by Design',
    body: 'Built-in controls for privacy, access and regulatory compliance.' },
  { icon: <History size={26} strokeWidth={1.6} />, title: 'Evolve Continuously',
    body: 'Observability, feedback loops and versioning that compound value.' },
]

// ---------------------------------------------------------------------------
/** The value-flow band — the platform's own "where value moves" diagram. */
function FlowSection() {
  return (
    /* NO TOP BORDER. The hero closes on a raised white card; a rule immediately
       under it would draw a second horizontal line a few pixels below the
       card's own shadow and read as a printing artefact. The surface change
       from #FBFAF9 to white is the seam. */
    <section id="flow" className="bg-white py-12 sm:py-16">
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        {/* THE CLAIM AND THE SIX THINGS IT MEANS, on one line. The headline had
            the band to itself and the diagram carried the whole argument; a
            reader who does not read a Sankey got nothing. These six say what
            the platform does in six phrases, and the diagram below shows it. */}
        <div className="grid gap-8 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)] lg:gap-10">
          <div className="reveal">
            <h2 className="font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[32px]">
              From scattered systems to governed motion.
            </h2>
            <span className="brand-rule mt-5" />
            <p className="mt-5 text-[13.5px] leading-relaxed text-ink-600">
              Every system of record you already run flows into six governed planes — compiled,
              verified and served with provenance. Read in place on the left; one fabric on the
              right.
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
            {CAPABILITIES.map((c, i) => (
              <div
                key={c.title}
                className="reveal group rounded-xl border border-ink-900/[0.08] bg-white p-4 shadow-card-flat transition-all duration-300 ease-swift hover:-translate-y-0.5 hover:border-ink-900/[0.14] hover:shadow-card-light"
                style={{ transitionDelay: `${i * 55}ms` }}
              >
                <span className="block text-pwc-logo-bright">{c.icon}</span>
                <p className="mt-3.5 min-h-[2.2em] text-[12.5px] font-bold leading-tight text-ink-900">
                  {c.title}
                </p>
                <p className="mt-1.5 text-[11.5px] leading-relaxed text-ink-500">{c.body}</p>
              </div>
            ))}
          </div>
        </div>

        <div className="mt-12">
          <ValueFlow />
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
/** The three proofs under the buttons — brand icon, label, one line. */
const HERO_PROOFS = [
  { Icon: ShieldCheck, title: 'Governed by design', body: 'Built-in trust, privacy and compliance' },
  { Icon: Share2, title: 'Context you can trust', body: 'Verified, connected and enterprise-ready' },
  { Icon: Sparkles, title: 'Agents that act', body: 'Autonomous workflows that deliver outcomes' },
]

function Hero() {
  return (
    /* A SPLIT COMPOSITION, not a full-bleed image with the headline set on it.
       The previous hero laid the photograph edge to edge and then spent two
       stacked gradients winning legibility back: a white scrim for contrast and
       a separate peach wash for warmth. Two washes over one photograph is what
       made the whole band read muddy — the peach never fully cleared before the
       parallelograms began, so brand orange was tinted by a layer meant for the
       text 40% away from it.

       Here the reading side is a genuine surface and the image is a genuine
       image. Nothing is laid over the photograph except the feather that joins
       it to that surface, so the orange stays at full strength: this is the one
       thing the mark cannot do without. */
    <section
      id="hero"
      /* #F0F0EF, not #FBFAF9. The reading side was a warm off-white against a
         photograph whose own light is neutral grey — sampled, its left edge
         averages #E7E7E7 — so the join read as two different papers rather than
         one surface. This is a near-neutral grey a couple of steps lighter than
         the photograph, which is what lets the image sit IN the band instead of
         on top of it. Any closer and body copy loses contrast. */
      className="relative isolate w-full overflow-hidden bg-[#F0F0EF] pb-12 pt-14 sm:pt-16 lg:pb-14 lg:pt-[4.5rem]"
    >
      {/* THE GLOW, and the reason it is behind the image rather than under the
          copy. A warm bloom sitting under text is the peach wash again by
          another name. Placed off the right edge it does the enterprise job
          instead — it lifts the photograph off a flat background and gives the
          band a light source, while the reading column stays a clean near-white
          that type can be trusted on. */}
      <div
        aria-hidden
        className="pointer-events-none absolute -right-[12%] -top-[18%] -z-10 h-[820px] w-[820px] rounded-full opacity-[0.55] blur-[110px]"
        style={{
          background:
            'radial-gradient(closest-side, rgba(255,81,0,0.28), rgba(255,138,60,0.12) 55%, transparent 78%)',
        }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute -left-[10%] top-[38%] -z-10 h-[520px] w-[520px] rounded-full opacity-40 blur-[120px]"
        style={{
          background:
            'radial-gradient(closest-side, rgba(208,74,2,0.10), transparent 72%)',
        }}
      />

      {/* The image column is now the WIDER of the two and the gutter between
          them is halved. At 1fr/1.02fr with a 3rem gap, the copy measure was
          already capped at 31rem by its own max-width, so the extra space in
          the left column became an empty grey field between the sentence and
          the photograph — dead centre of the composition, which is the last
          place to put nothing. */}
      <div className="mx-auto grid w-full max-w-[1440px] grid-cols-1 items-center gap-y-12 px-6 sm:px-8 lg:grid-cols-[minmax(0,0.86fr)_minmax(0,1.32fr)] lg:gap-x-6 lg:px-10">
        {/* ---------------------------------------------------------------- */}
        <div className="max-w-[620px]">
          {/* ONE FACE FOR THE WHOLE BLOCK — ITC Charter from the headline
              through the last line of the paragraph, rather than Charter for
              the title and Helvetica for everything under it.

              WEIGHT IS THE CATCH, and it is a missing asset rather than a
              choice: `fonts.css` loads ITC Charter at 400 ONLY. Asking for 600
              or 700 does not reach a bold cut — the browser synthesises one by
              smearing the 400 outlines, which at 68px looks blurred rather than
              bold. So the display line stays at its true weight and earns its
              presence from size, and only the short lead-in inside the
              paragraph is emphasised, where faux-bold at 16px is invisible.
              Shipping `pwc-itc-charter-700.woff2` is what would make a real
              bold display line possible. */}
          <h1 className="reveal font-serif text-[46px] font-normal leading-[1.02] tracking-[-0.021em] text-pwc-ink sm:text-[58px] lg:text-[68px]">
            {/* SPLIT AT THE JOIN, the way the product's own logo is drawn:
                `Agent` in ink, `Helix` in the brand orange. One word, two
                colours — so the wordmark reads as a lockup rather than as two
                words with a colour applied to one of them.

                `pwc-logo-bright` (#FF5100) is the same orange the Launch
                Studio button uses, not a second orange sampled by eye. The
                page already has one brand colour; a wordmark in a near-miss of
                it is the kind of thing nobody can name and everybody notices.

                `aria-label` on the heading keeps it ONE word to a screen
                reader. Split into two spans it would otherwise be announced as
                "Agent" then "Helix", which is not the product's name. */}
            <span className="display-reveal">
              <span aria-label="AgentHelix">
                <span aria-hidden="true">Agent</span>
                <span aria-hidden="true" className="text-pwc-logo-bright">Helix</span>
              </span>
            </span>
          </h1>
          {/* WEIGHT BY COLOUR AND SIZE, because it cannot come from the face.
              Charter ships here at 400 only, and `font-medium` would change
              nothing: with no 500 cut available the browser reuses 400 rather
              than synthesising, which browsers only do from 600 up — and there
              the synthesis smears. So the two levers that do work: ink-500
              (105,112,121) to ink-700 (56,63,72), which is most of the
              perceived weight, and a step up in size. */}
          <p className="reveal mt-3 font-serif text-[22px] font-normal leading-snug text-ink-700 sm:text-[25px]">
            The Context &amp; Agent Fabric
          </p>

          {/* No left keyline. The rule was there to give three lines of grey an
              edge of their own under a display face; at this size and measure
              the paragraph holds its own, and the keyline read as a pull-quote
              bar on a page that has no quotes. */}
          <p className="reveal mt-7 max-w-[31rem] font-serif text-[17px] leading-[1.66] text-ink-700 sm:text-[17.5px]">
            Unifying governed enterprise context with autonomous multi-agent orchestration. Compile{' '}
            <span className="font-semibold text-ink-900">verified business meaning</span> and deploy
            active AI workflows with complete auditability.
          </p>

          {/* ONE call to action. "Explore the platform" sat beside it as an
              equal-sized outlined twin, and two buttons of the same size next
              to each other is two decisions — the page already scrolls to the
              platform section, so the second button bought nothing and halved
              the weight of the first. `pwc-logo-bright` is the shape orange
              from the mark itself. */}
          <div className="reveal mt-9">
            <a
              href={CONSOLE_SIGNIN_URL}
              className="group inline-flex items-center gap-2.5 rounded-lg bg-pwc-logo-bright px-7 py-[14px] text-[14.5px] font-semibold text-white shadow-[0_2px_10px_-2px_rgba(255,81,0,0.42),0_14px_34px_-14px_rgba(255,81,0,0.6)] transition-all duration-300 hover:bg-[#E84A00] hover:shadow-[0_3px_14px_-2px_rgba(255,81,0,0.55),0_20px_44px_-16px_rgba(255,81,0,0.78)]"
            >
              Launch Studio
              <ArrowRight
                size={17}
                className="transition-transform duration-300 group-hover:translate-x-1"
              />
            </a>
          </div>

          {/* THE THREE PROOFS. Hairline dividers rather than cards: three boxes
              here would compete with the four-pillar card directly below, and
              the eye would read seven tiles instead of a claim and its support.

              Icon BESIDE the text, not above it. Stacked, each proof became
              three stacked things and the row read as a second nav; set beside
              the label the icon is punctuation and the eye goes to the words. */}
          {/* TIGHTENED to survive the narrower column. Giving the photograph
              the width it wanted left these three sharing ~490px, and at the
              old sizing every one of them wrapped to three and four lines — a
              row of ragged paragraphs rather than three labels. The icon moves
              onto the title's own line so the text block gets the full column
              width instead of the column minus an icon. */}
          <ul className="reveal mt-10 grid grid-cols-1 gap-x-4 gap-y-5 sm:grid-cols-3">
            {HERO_PROOFS.map(({ Icon, title, body }, i) => (
              <li
                key={title}
                className={i > 0 ? 'sm:border-l sm:border-ink-900/[0.09] sm:pl-4' : undefined}
              >
                <div className="flex items-center gap-2">
                  <Icon size={17} strokeWidth={1.7} className="shrink-0 text-pwc-logo-bright" />
                  <p className="text-[12.5px] font-semibold leading-tight text-ink-900">{title}</p>
                </div>
                <p className="mt-1.5 text-[11.5px] leading-[1.5] text-ink-600">{body}</p>
              </li>
            ))}
          </ul>
        </div>

        {/* ---------------------------------------------------------------- */}
        {/* The image runs to the RIGHT VIEWPORT EDGE while its content stays in
            the grid — hence the negative margin. A hero photograph that stops
            at a container gutter reads as an illustration pasted into a page;
            one that leaves the frame reads as a window. */}
        {/* ONE bleed rule, not two. This was `lg:-mr-10` with an `xl:` override
            of `max(0px, (100vw - 1440px)/2 + 2.5rem)`. Between 1280 and 1440 —
            every ordinary laptop — that expression is NEGATIVE, so `max` pinned
            it to 0 and the xl rule cancelled the lg bleed: the photograph
            stopped 40px short of the edge and the composition became a card.
            The gutter to cover is always the container padding PLUS whatever
            centring margin exists, so `max` belongs around the margin alone. */}
        {/* RISES INTO THE SECTION'S TOP PADDING. `-mt` of exactly the pt the
            section carries at `lg` (4.5rem) takes the photograph flush to the
            band's top edge, under the header, rather than leaving a strip of
            grey above it. The section is `overflow-hidden`, so it clips there
            cleanly instead of spilling into the nav. Taller to match: at 520px
            the frame ended well above the copy block's baseline. */}
        <div className="relative lg:-mr-[calc(2.5rem+max(0px,(100vw-1440px)/2))] lg:-mt-[4.5rem] lg:h-[608px]">
          {/* NO RADIUS AND NO RING. Both were there to stop a bright image
              bleeding into a bright surface with no edge at all — but an edge
              is exactly what a hero photograph should not have: the rounded
              corner and hairline made it read as a component dropped onto the
              page rather than a window cut into it. With the surface now grey
              the photograph separates on its own tone, so the border has
              nothing left to do. */}
          <div className="relative h-[320px] overflow-hidden sm:h-[420px] lg:h-full">
            {/* Anchored to the BOTTOM. The subjects and both parallelograms sit
                in the lower half of the frame, so whatever the container's
                aspect throws away has to come off the top — where the source is
                ceiling. Centred, a short viewport crops the faces. */}
            <img
              src={heroOffice}
              alt=""
              aria-hidden
              className="h-full w-full object-cover object-[58%_bottom]"
            />
            {/* THE JOIN. The photograph's own left edge is a hard vertical cut
                against the surface; this feathers it in the surface's colour so
                the two are one band. Only on `lg`, because below it the image
                is a contained card and a fade into its own left edge would look
                like a printing fault. */}
            <div
              aria-hidden
              className="pointer-events-none absolute inset-y-0 left-0 hidden w-44 bg-gradient-to-r from-[#F0F0EF] via-[#F0F0EF]/60 to-transparent lg:block"
            />
            {/* BOTTOM ONLY, now. Dropping the radius and the ring removed the
                drawn border, but the photograph still ENDED somewhere — a hard
                cut against the grey, which is a border by another name. Two of
                its four edges no longer need one: the right leaves the viewport
                and the top is now flush with the band, so a fade there would
                only wash the ceiling grey for nothing. */}
            <div
              aria-hidden
              className="pointer-events-none absolute inset-x-0 bottom-0 hidden h-20 bg-gradient-to-t from-[#F0F0EF] via-[#F0F0EF]/45 to-transparent lg:block"
            />
          </div>
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
/** The claim the whole page rests on: one platform, two engines. */
function Engines() {
  return (
    <section id="platform" className="bg-white py-12 sm:py-16">
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="reveal mx-auto max-w-3xl text-center">
          <h2 className="font-serif text-[30px] leading-[1.12] text-pwc-ink sm:text-[36px]">
            One platform. Two powerhouse engines.
          </h2>
          <p className="mt-4 text-[14.5px] leading-relaxed text-ink-600">
            Most enterprises buy a catalogue that describes data and a framework that runs agents,
            then discover the two never meet. AgentHelix is one system: the meaning an agent needs
            and the runtime it acts in, under a single governance model.
          </p>
        </div>

        <div className="mt-10 grid gap-6 lg:grid-cols-2">
          <EngineCard
            kicker="Context engine"
            title="Context Helix"
            body="Reads your systems of record in place and compiles them into an ontology-grounded knowledge graph a human has verified. Serves it to any consumer with citations, masking and an immutable record of every answer."
            points={[
              'Read-in-place connectors — no row is copied out',
              'Typed knowledge graph with bitemporal history',
              'Context Atlas for human domain stewardship',
              'Dev → Test → Prod release gates on meaning',
            ]}
            href="#helix"
          />
          <EngineCard
            kicker="Action engine"
            title="Agent Fabric"
            body="The orchestration studio. Compose autonomous agents and multi-agent teams over governed context, with human-in-the-loop approval nodes wired into live enterprise workflows."
            points={[
              'Visual multi-agent workflow canvas',
              'Native Model Context Protocol tooling',
              'Real-time guardrails and topic controls',
              'IDE-native — VS Code, Cursor, Claude Code',
            ]}
            href="#agents"
          />
        </div>
      </div>
    </section>
  )
}

function EngineCard({
  kicker,
  title,
  body,
  points,
  href,
}: {
  kicker: string
  title: string
  body: string
  points: string[]
  href: string
}) {
  return (
    <a
      href={href}
      onClick={(e) => scrollToSection(e, href.slice(1))}
      className="card-pwc reveal group block p-8 sm:p-10"
    >
      {/* The brand's own geometry rather than a photograph at 8% opacity —
          which is a photograph nobody can see. Two planes drift apart on
          hover, so the card acknowledges the pointer without moving anything
          a reader is trying to read. */}
      <span
        aria-hidden
        className="pointer-events-none absolute -right-10 -top-6 block h-24 w-64 bg-pwc-logo-bright/[0.10] transition-transform [transition-duration:900ms] ease-swift group-hover:translate-x-3 group-hover:scale-105"
        style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
      />
      <span
        aria-hidden
        className="pointer-events-none absolute -right-4 top-14 block h-14 w-40 bg-pwc-logo-bright/[0.07] transition-transform [transition-duration:900ms] ease-swift group-hover:-translate-x-2"
        style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
      />
      <div className="relative">
        {/* The reference's chip: solid peach, black text — not a translucent
            orange wash with orange text, which is what read as "washed out". */}
        <span className="inline-flex rounded-md bg-pwc-peach-deep px-3 py-1 text-[11px] font-bold uppercase tracking-[0.1em] text-black">
          {kicker}
        </span>
        <h3 className="mt-6 font-serif text-[24px] leading-tight text-pwc-ink sm:text-[27px]">
          {title}
        </h3>
        <p className="mt-4 max-w-xl text-[14px] leading-relaxed text-ink-600">{body}</p>
        <ul className="mt-7 space-y-2.5">
          {points.map((p) => (
            <li key={p} className="flex items-start gap-2.5 text-[13px] text-ink-700">
              <span className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full bg-pwc-logo-bright" />
              {p}
            </li>
          ))}
        </ul>
        {/* A LINK THAT LOOKS LIKE ONE AT REST. It was bare orange text that
            only became an affordance on hover — on a card whose whole surface
            is clickable, the one part that says so should say it standing
            still. */}
        <span className="mt-8 inline-flex items-center gap-2 rounded-lg border border-brand-600/25 bg-brand-600/[0.05] px-3.5 py-2 text-[13px] font-semibold text-brand-600 transition-colors duration-300 group-hover:border-brand-600/45 group-hover:bg-brand-600/[0.09]">
          Explore
          <ArrowRight
            size={14}
            className="transition-transform duration-300 group-hover:translate-x-1"
          />
        </span>
      </div>
    </a>
  )
}

// ---------------------------------------------------------------------------
function HelixEngine() {
  return (
    <FeatureBand
      id="helix"
      kicker="Context engine"
      title="Meaning, compiled and verified"
      lead="Rather than shredding documents into unverified vector chunks, Helix compiles business meaning into a typed knowledge graph — carrying both business time and record time, so “what did the policy say in March, as we understood it in April?” is a real question with a real answer."
      features={HELIX_FEATURES}
      art={ASSETS.banner4.src}
      flip={false}
    />
  )
}

function AgentEngine() {
  // banner1, not banner4: banner4 is 800×267 — a 3:1 frame — and the band's
  // window is 16/10, so `object-cover` would crop away 47% of its width.
  // banner1 is 16/9 and lands almost exactly.
  return (
    <FeatureBand
      id="agents"
      kicker="Action engine"
      title="Agents that act on governed ground"
      lead="An agent is only as trustworthy as the context it reasons over. Agent Fabric composes autonomous workflows on top of the verified graph, with approval nodes at the steps that warrant a human and guardrails that fire before an answer leaves."
      features={AGENT_FEATURES}
      art={ASSETS.banner1.src}
      flip
      surface="mist"
    />
  )
}

function FeatureBand({
  id,
  kicker,
  title,
  lead,
  features,
  art,
  flip,
  surface = 'white',
}: {
  id: string
  kicker: string
  title: string
  lead: string
  features: { icon: React.ReactNode; title: string; body: string }[]
  art: string
  flip: boolean
  surface?: 'white' | 'mist'
}) {
  return (
    <section
      id={id}
      className={`border-t border-ink-900/[0.07] py-12 sm:py-16 ${
        surface === 'mist' ? 'bg-pwc-mist' : 'bg-white'
      }`}
    >
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="grid items-center gap-12 lg:grid-cols-12">
          <div className={`reveal lg:col-span-5 ${flip ? 'lg:order-2 lg:col-start-8' : ''}`}>
            <h2 className="font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[32px]">
              {title}
            </h2>
            <p className="mt-5 text-[14px] leading-relaxed text-ink-600">{lead}</p>
          </div>

          <div className={`lg:col-span-6 ${flip ? 'lg:order-1 lg:col-start-1' : 'lg:col-start-7'}`}>
            <div className="media-zoom reveal aspect-[16/10] overflow-hidden rounded-xl border border-ink-900/[0.08] shadow-card-light">
              <img src={art} alt="" aria-hidden />
              <div
                aria-hidden
                className="absolute bottom-0 left-0 h-7 w-1/2 -translate-x-6 bg-pwc-logo-bright"
                style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
              />
            </div>
          </div>
        </div>

        <div className="mt-14 grid gap-6 sm:grid-cols-2">
          {features.map((f, i) => (
            <div
              key={f.title}
              className="card-pwc reveal p-6"
              style={{ transitionDelay: `${i * 70}ms` }}
            >
              <span className="flex h-10 w-10 items-center justify-center bg-pwc-logo-bright/10 text-brand-600">
                {f.icon}
              </span>
              <h4 className="mt-4 text-[15.5px] font-bold text-pwc-ink">{f.title}</h4>
              <p className="mt-2 text-[13px] leading-relaxed text-ink-600">{f.body}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
/** The approved supply chain — one governance model across the AI plane. */
function CatalogueBand() {
  return (
    <section className="relative isolate overflow-hidden border-t border-ink-900/[0.07] bg-white py-12 sm:py-16">
      <HelixBackdrop opacity={0.16} />

      <div className="relative z-10 w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="reveal mx-auto max-w-3xl text-center">
          <h2 className="font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[34px]">
            One governance model, whole supply chain
          </h2>
          <p className="mt-5 text-[14px] leading-relaxed text-ink-600">
            A model endpoint, a data source, an MCP server and a tax table are each registered,
            owned and revocable the same way. A platform that governs context but not the models
            reading it is only half governed.
          </p>
        </div>

        <div className="mt-14 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
          {CATALOGUE.map((c, i) => (
            <div
              key={c.title}
              className="card-pwc reveal p-6"
              style={{ transitionDelay: `${i * 60}ms` }}
            >
              <div className="flex items-center gap-3">
                <span className="flex h-9 w-9 items-center justify-center bg-pwc-logo-bright/10 text-brand-600">
                  {c.icon}
                </span>
                <h4 className="text-[14.5px] font-bold text-pwc-ink">{c.title}</h4>
              </div>
              <p className="mt-3 text-[13px] leading-relaxed text-ink-600">{c.body}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
function Trust() {
  return (
    <section id="trust" className="border-t border-ink-900/[0.07] bg-pwc-mist py-12 sm:py-16">
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="reveal mx-auto max-w-3xl text-center">
          <h2 className="font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[34px]">
            Provable by design. Ready for audit.
          </h2>
          <p className="mt-5 text-[14px] leading-relaxed text-ink-600">
            Four guarantees no configuration may remove — not even a Super Admin. They are enforced
            in the schema and the approval engine, not in a settings page.
          </p>
        </div>

        <div className="mt-14">
          <TrustScenarios />
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
function Architecture() {
  return (
    <section id="architecture" className="border-t border-ink-900/[0.07] bg-white py-12 sm:py-16">
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="grid items-start gap-12 lg:grid-cols-12">
          <div className="reveal lg:col-span-5">
            <h2 className="font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[32px]">
              A modular core, deployable where you are
            </h2>
            <p className="mt-5 text-[14px] leading-relaxed text-ink-600">
              Separately deployable units behind one control plane — so an organisation can adopt
              the context engine alone, the agent engine alone, or both. Azure, AWS, GCP or
              on-premises.
            </p>
            <a href={CONSOLE_SIGNIN_URL} className="btn-pwc group mt-8">
              Launch Studio
              <ArrowRight
                size={16}
                className="transition-transform duration-300 group-hover:translate-x-1"
              />
            </a>
          </div>

          {/* NUMBERED EDITORIAL ROWS, not mono-font boxes. Six bordered cards
              with code-face titles read as a developer README; the reference
              lists things the editorial way — a serif numeral in the mark
              orange, a black name, a quiet line, and a hairline above each
              row. Numerals are one of the few places the display face and the
              mark orange are allowed to meet. */}
          <div className="grid gap-x-10 sm:grid-cols-2 lg:col-span-6 lg:col-start-7">
            {UNITS.map((u, i) => (
              <div
                key={u.name}
                className="reveal border-t border-ink-900/[0.10] py-5"
                style={{ transitionDelay: `${i * 60}ms` }}
              >
                <div className="flex items-baseline gap-4">
                  <span className="font-serif text-[22px] leading-none text-pwc-logo-bright">
                    {String(i + 1).padStart(2, '0')}
                  </span>
                  <div>
                    <div className="text-[15.5px] font-bold text-black">{u.name}</div>
                    <p className="mt-1 text-[13px] leading-relaxed text-ink-600">{u.body}</p>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </section>
  )
}

// ---------------------------------------------------------------------------
function CallToAction() {
  return (
    /* DARK, where it used to be a full-width peach wash.
       `pwc-peach` at this size was the single largest area of mid-tone salmon
       on the page, and mid-tone is exactly where the brand orange has nowhere
       to go: an orange button on a peach field is one hue at two strengths, so
       the call to action stopped reading as a call to action.

       On charcoal the same orange is at full saturation against its complement
       and the band closes the page rather than fading out of it. The colour is
       `pwc-charcoal` — the brand's own dark, not a neutral grey invented here. */
    <section className="relative overflow-hidden bg-pwc-charcoal py-16 sm:py-20">
      {/* The glow reads on dark, which is the other thing the peach field could
          not do -- a bloom on a light warm surface is invisible. */}
      <div
        aria-hidden
        className="pointer-events-none absolute -right-[6%] -top-[40%] h-[560px] w-[560px] rounded-full opacity-60 blur-[120px]"
        style={{
          background:
            'radial-gradient(closest-side, rgba(255,81,0,0.32), rgba(208,74,2,0.10) 58%, transparent 78%)',
        }}
      />
      <div className="relative z-10 flex w-full flex-wrap items-center justify-between gap-10 px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="reveal max-w-2xl">
          <h2 className="font-serif text-[26px] leading-[1.15] text-white sm:text-[30px]">
            Every answer carries its provenance.
          </h2>
          <p className="mt-4 text-[14px] leading-relaxed text-white/70">
            Who asked, what was answered, from which version, under whose grant, and what was masked
            — recorded permanently, and verifiable by anyone holding the ledger capability.
          </p>
        </div>
        <a
          href={CONSOLE_SIGNIN_URL}
          className="reveal group inline-flex items-center gap-2 rounded-lg bg-pwc-logo-bright px-6 py-[13px] text-[14px] font-semibold text-white shadow-[0_2px_10px_-2px_rgba(255,81,0,0.5),0_14px_36px_-14px_rgba(255,81,0,0.75)] transition-all duration-300 hover:bg-[#FF6A20] hover:shadow-[0_3px_14px_-2px_rgba(255,81,0,0.62),0_20px_46px_-16px_rgba(255,81,0,0.9)]"
        >
          Launch Studio
          <ArrowRight
            size={16}
            className="transition-transform duration-300 group-hover:translate-x-1"
          />
        </a>
      </div>
      <div
        aria-hidden
        className="pointer-events-none absolute bottom-0 left-0 h-9 w-1/2 -translate-x-16 translate-y-2 bg-pwc-logo-bright"
        style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
      />
    </section>
  )
}

// ---------------------------------------------------------------------------
function Footer() {
  return (
    <footer className="border-t border-ink-900/[0.08] bg-white py-12">
      <div className="flex w-full flex-wrap items-center justify-between gap-6 px-6 lg:px-10 xl:px-16 2xl:px-24">
        <div className="flex items-center gap-4">
          <img src={ASSETS.pwcWordmark.src} alt="PwC" className="h-7 w-auto" />
          <span className="border-l border-ink-900/[0.12] pl-4 text-[14px] font-medium text-black">
            AgentHelix
          </span>
        </div>
        <p className="text-[11.5px] text-ink-400">
          © 2026 PwC. All rights reserved. PwC refers to the PwC network and/or one or more of its
          member firms.
        </p>
      </div>
    </footer>
  )
}
