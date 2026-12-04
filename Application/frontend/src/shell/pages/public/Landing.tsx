import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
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
import { ProductBrand } from '../../../design/ProductBrand'
import heroOffice from '../../../design/assets/pwc-full/hero-office.jpg'
import { TrustScenarios } from '../../../design/TrustScenarios'
import { ValueFlow } from '../../../design/ValueFlow'
import { ArchitectureDiagram } from '../../../design/ArchitectureDiagram'
import { useReveal } from '../../lib/reveal'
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
    title: 'Connect and discover',
    body: 'Connect databases, warehouses, files, object stores and enterprise APIs. Discover structure and metadata before shaping it into reusable business context.',
  },
  {
    icon: <Share2 size={19} />,
    title: 'Context graphs and open formats',
    body: 'Model business concepts, relationships and rules as a typed context graph. Support Neo4j graph targets and portable Google Open Knowledge Format bundles for governed interchange.',
  },
  {
    icon: <Users size={19} />,
    title: 'Stewardship and quality',
    body: 'Give domain stewards a workspace to review concepts, resolve quality issues and record verification decisions before context is promoted for wider use.',
  },
  {
    icon: <GitBranch size={19} />,
    title: 'Version and promote',
    body: 'Package context as versioned products and move changes through controlled review and promotion stages, preserving the evidence behind each release.',
  },
]

const AGENT_FEATURES = [
  {
    icon: <Workflow size={19} />,
    title: 'Visual agent authoring',
    body: 'Design agents and multi-agent workflows on a low-code canvas. Compose models, tools, knowledge and control logic from reusable components.',
  },
  {
    icon: <Plug size={19} />,
    title: 'MCP tool binding',
    body: 'Register and bind MCP servers alongside Context Helix products, connectors and approved tools so workflows can use governed enterprise capabilities.',
  },
  {
    icon: <ShieldCheck size={19} />,
    title: 'Human-in-the-loop',
    body: 'Add approval steps where human judgement is required. Route decisions to authorised reviewers and retain the execution and decision history.',
  },
  {
    icon: <Cpu size={19} />,
    title: 'Governed publishing',
    body: 'Build and test inside Agent Fabric, then publish approved versions to UAT or production. Provide managed runtime access through dedicated agent API keys, with Microsoft Teams delivery where configured.',
  },
]

const CATALOGUE = [
  { icon: <Database size={17} />, title: 'Connections', body: 'Register governed access to databases, platforms, APIs, files and enterprise content.' },
  { icon: <Cpu size={17} />, title: 'Models', body: 'Manage approved model providers, configurations and credentials through a shared catalogue.' },
  { icon: <Plug size={17} />, title: 'MCP servers', body: 'Register, validate and control the MCP capabilities available to agent workflows.' },
  { icon: <Boxes size={17} />, title: 'Knowledge and vector stores', body: 'Connect curated knowledge bases and vector services to the workflows that need them.' },
  { icon: <Layers size={17} />, title: 'Policies and types', body: 'Standardise guardrails, graph types and reusable controls across teams and use cases.' },
  { icon: <Share2 size={17} />, title: 'Reusable assets', body: 'Share approved context products, agents, tools and components with clear ownership and lifecycle state.' },
]

// The four trust guarantees now render through `src/design/TrustScenarios.tsx`
// — the reference's selectable scenario-bar pattern — so their copy lives
// there, beside the enforcement detail each bar reveals.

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
// ---------------------------------------------------------------------------
/** What the fabric does, in six phrases — the strip above the flow diagram. */
const CAPABILITIES = [
  { icon: <Layers size={26} strokeWidth={1.6} />, title: 'Connect enterprise sources',
    body: 'Bring structured and unstructured sources into a governed context workflow.' },
  { icon: <ShieldCheck size={26} strokeWidth={1.6} />, title: 'Model trusted context',
    body: 'Create typed concepts and relationships with lineage and stewardship.' },
  { icon: <Share2 size={26} strokeWidth={1.6} />, title: 'Build agent workflows',
    body: 'Compose agents with approved models, tools, knowledge and connectors.' },
  { icon: <BarChart3 size={26} strokeWidth={1.6} />, title: 'Control the lifecycle',
    body: 'Move context and agents through review, UAT and production stages.' },
  { icon: <Lock size={26} strokeWidth={1.6} />, title: 'Enforce access',
    body: 'Use roles, scoped permissions, approvals and managed credentials.' },
  { icon: <History size={26} strokeWidth={1.6} />, title: 'Operate with evidence',
    body: 'Monitor versions, executions, decisions and operational behaviour.' },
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
              From enterprise knowledge to governed action.
            </h2>
            <span className="brand-rule mt-5" />
            <p className="mt-5 text-[13.5px] leading-relaxed text-ink-600">
              Connect enterprise sources, shape them into trusted context and activate that context
              through controlled agent workflows. One platform carries governance from source to
              runtime.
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
  { Icon: ShieldCheck, title: 'Governed context', body: 'Connected, modelled and stewarded' },
  { Icon: Share2, title: 'Visual orchestration', body: 'Models, tools, knowledge and agents' },
  { Icon: Sparkles, title: 'Controlled delivery', body: 'Review, deploy, observe and improve' },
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
            The Enterprise Context &amp; Agent Platform
          </p>

          {/* No left keyline. The rule was there to give three lines of grey an
              edge of their own under a display face; at this size and measure
              the paragraph holds its own, and the keyline read as a pull-quote
              bar on a page that has no quotes. */}
          <p className="reveal mt-7 max-w-[31rem] font-serif text-[17px] leading-[1.66] text-ink-700 sm:text-[17.5px]">
            Build <span className="font-semibold text-ink-900">trusted business context</span> from
            enterprise knowledge, then design, govern and deploy AI agents that use it. One platform
            connects context graphs, visual orchestration and controlled delivery.
          </p>

          {/* ONE call to action. "Explore the platform" sat beside it as an
              equal-sized outlined twin, and two buttons of the same size next
              to each other is two decisions — the page already scrolls to the
              platform section, so the second button bought nothing and halved
              the weight of the first. `pwc-logo-bright` is the shape orange
              from the mark itself. */}
          <div className="reveal mt-9">
            <Link
              to="/signin"
              className="group inline-flex items-center gap-2.5 rounded-lg bg-pwc-logo-bright px-7 py-[14px] text-[14.5px] font-semibold text-white shadow-[0_2px_10px_-2px_rgba(255,81,0,0.42),0_14px_34px_-14px_rgba(255,81,0,0.6)] transition-all duration-300 hover:bg-[#E84A00] hover:shadow-[0_3px_14px_-2px_rgba(255,81,0,0.55),0_20px_44px_-16px_rgba(255,81,0,0.78)]"
            >
              Launch Studio
              <ArrowRight
                size={17}
                className="transition-transform duration-300 group-hover:translate-x-1"
              />
            </Link>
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
            One platform. Two connected engines.
          </h2>
          <p className="mt-4 text-[14.5px] leading-relaxed text-ink-600">
            Context Helix turns enterprise knowledge into governed context products. Agent Fabric
            uses those products with approved models, tools and knowledge to build and operate AI
            agents. Shared identity, catalogues and lifecycle controls connect the two.
          </p>
        </div>

        <div className="mt-10 grid gap-6 lg:grid-cols-2">
          <EngineCard
            kicker="Context engine"
            title="Context Helix"
            body="Connect enterprise sources and organise their meaning as governed context products. Model concepts, relationships and rules in a typed graph, then review, version and publish them for authorised consumers and agents."
            points={[
              'Connectors for structured and unstructured sources',
              'Typed graphs, ontologies and OKF bundles',
              'Context Atlas for domain stewardship',
              'Versioned context products and promotion controls',
            ]}
            href="#helix"
          />
          <EngineCard
            kicker="Action engine"
            title="Agent Fabric"
            body="Design agents and multi-agent workflows in a visual studio. Combine approved models, MCP tools, knowledge and Context Helix products, then govern how each version is tested, approved, deployed and accessed."
            points={[
              'Low-code agent and workflow canvas',
              'Models, MCP, knowledge and connector catalogues',
              'RBAC, approvals, guardrails and observability',
              'UAT and production publishing with agent API keys',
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
      title="Turn enterprise knowledge into trusted context"
      lead="Context Helix connects enterprise sources and turns their structure, terminology and relationships into governed context products. Typed graphs, open formats, provenance and stewardship make that context reusable across people, applications and agents."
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
      title="Build agents on governed foundations"
      lead="Agent Fabric is the low-code environment for creating, testing and operating agents and multi-agent workflows. Teams can combine governed context with approved models, MCP tools, knowledge sources and human controls without moving authoring outside the platform."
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
            Govern the full AI delivery chain
          </h2>
          <p className="mt-5 text-[14px] leading-relaxed text-ink-600">
            Enterprise AI depends on more than a model. AgentHelix brings context, models, tools,
            knowledge, connectors and reusable assets into managed catalogues so teams can apply
            consistent ownership, access and lifecycle controls.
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
            Governance designed for enterprise operation
          </h2>
          <p className="mt-5 text-[14px] leading-relaxed text-ink-600">
            Apply role-based access, separation of duties, approval workflows and traceable versions
            across context and agent delivery. Operational evidence stays connected to the people,
            assets and environments involved.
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
/**
 * THE DIAGRAM IS THE SECTION NOW.
 *
 * This used to open with "Modular services. One control plane." — a heading, a
 * paragraph, a Launch Studio button and six numbered units — and the diagram
 * came after all of it. Clicking Architecture in the nav landed on prose, and
 * the reader had to scroll past a summary of the picture to reach the picture.
 * The six units said in words what the six columns say in place, and Launch
 * Studio is already in the nav and in the closing band.
 *
 * So: one heading and the drawing. The anchor lands on the thing it names.
 */
function Architecture() {
  return (
    <section id="architecture" className="border-t border-ink-900/[0.07] bg-white py-12 sm:py-16">
      <div className="w-full px-6 lg:px-10 xl:px-16 2xl:px-24">
        <h2 className="reveal font-serif text-[28px] leading-[1.15] text-pwc-ink sm:text-[32px]">
          Architecture — Context Helix
        </h2>
        <div className="mt-8">
          <ArchitectureDiagram />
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
            Move from governed context to governed action.
          </h2>
          <p className="mt-4 text-[14px] leading-relaxed text-white/70">
            Connect enterprise knowledge, build agents visually, validate them through controlled
            environments and publish them through managed interfaces—all from one platform.
          </p>
        </div>
        <Link
          to="/signin"
          className="reveal group inline-flex items-center gap-2 rounded-lg bg-pwc-logo-bright px-6 py-[13px] text-[14px] font-semibold text-white shadow-[0_2px_10px_-2px_rgba(255,81,0,0.5),0_14px_36px_-14px_rgba(255,81,0,0.75)] transition-all duration-300 hover:bg-[#FF6A20] hover:shadow-[0_3px_14px_-2px_rgba(255,81,0,0.62),0_20px_46px_-16px_rgba(255,81,0,0.9)]"
        >
          Launch Studio
          <ArrowRight
            size={16}
            className="transition-transform duration-300 group-hover:translate-x-1"
          />
        </Link>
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
    <footer className="border-t border-ink-900/[0.08] bg-paper-50 py-5 sm:py-6">
      <div className="flex w-full flex-col gap-4 px-6 sm:flex-row sm:items-center sm:justify-between lg:px-10 xl:px-16 2xl:px-24">
        <ProductBrand product="agenthelix" size="compact" />
        <p className="max-w-3xl text-[12px] leading-relaxed text-ink-500 sm:text-right">
          © 2026 PwC. All rights reserved. PwC refers to the PwC network and/or one or more of its
          member firms.
        </p>
      </div>
    </footer>
  )
}
