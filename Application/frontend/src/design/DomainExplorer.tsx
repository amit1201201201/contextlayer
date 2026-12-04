/**
 * The domain explorer — the platform's version of the *Value in motion*
 * domain tab band (Make · Build · Feed · Care · Move …).
 *
 * SAME GRAMMAR, OUR STORY. The reference sets a full-width peach band of
 * plain-text tabs, the active one carrying a thick orange underline flush to
 * the band's bottom edge, and below it an editorial panel: illustration on the
 * left, a serif headline with a peach chip, body copy, and a "Who's got the
 * edge?" list. Here the tabs are the platform's eight capabilities and the
 * panel says where each one shows up.
 *
 * ONE FILE, TWO CONSUMERS — both public Landing copies render this, so it
 * lives in `src/design/` and cannot drift between them.
 *
 * Client state only. A tab switch swaps local content; nothing is fetched,
 * because a marketing page that queries a warehouse fails for exactly the
 * person it exists to impress.
 */
import { useState } from 'react'
import { ASSETS } from './assets'
import heroLoop from './assets/pwc-full/hero-loop.jpg'

type Domain = {
  label: string
  chip: string
  title: string
  body: string
  edge: string[]
  art: string
  /** object-position — lets two tabs share a photograph without showing the
   *  same crop, which is what makes a small pool read as a large one. */
  pos: string
}

const DOMAINS: Domain[] = [
  {
    label: 'Context Graphs',
    chip: 'Context engine',
    title: 'Your business, as a living map of meaning',
    body: 'Every policy, product, customer and rule your organisation runs on becomes a connected graph of verified knowledge — each fact typed, dated and traceable to its source. Ask how things stood in March, or how they stand right now, and the graph answers with evidence rather than guesswork.',
    edge: [
      'Domain stewards who certify meaning before an agent may reason over it',
      'Analysts who need citations back to the row, not to a vector store',
      'Auditors who ask how an answer knew what it knew',
    ],
    art: ASSETS.banner3.src,
    pos: '30% center',
  },
  {
    label: 'Agent Fabric',
    chip: 'Action engine',
    title: 'Agents composed over governed ground',
    body: 'A visual canvas for autonomous agents and multi-agent teams, bound to the verified graph. Branching logic, tool bindings and approval nodes are drawn, versioned and published under the same governance as everything else on the platform.',
    edge: [
      'Builders who ship workflows without waiting on a platform team',
      'Risk owners who need an approval node a developer cannot delete',
      'Teams reusing published agents instead of rebuilding them',
    ],
    art: heroLoop,
    pos: '64% center',
  },
  {
    label: 'MCP Native',
    chip: 'Open protocol',
    title: 'Any agent consumes it — scoped and metered',
    body: 'Context products, databases and reference tools are served over the standard Model Context Protocol. One policy door, whichever transport an agent arrives on — the IDE, the web client, or somebody else\'s framework entirely.',
    edge: [
      'Engineering teams binding VS Code, Cursor and Claude Code to real context',
      'Platform owners metering exactly which agent read what, and when',
      'Vendors whose agents plug in without a bespoke integration',
    ],
    art: ASSETS.banner1.src,
    pos: '70% center',
  },
  {
    label: 'Human Governed',
    chip: 'Trust fabric',
    title: 'Approved by a person, not merely logged',
    body: 'High-risk steps pause for explicit approval, and the approval is a governed act with a named human on it. Maker and checker are different identities by database constraint — not by a permission string an administrator could quietly grant.',
    edge: [
      'Compliance officers who must show who approved, not just what ran',
      'Operators pausing an agent mid-flight without killing the run',
      'Regulators who accept evidence, not assurances',
    ],
    art: ASSETS.banner4.src,
    pos: '75% center',
  },
  {
    label: 'Observability',
    chip: 'Operations',
    title: 'Every answer traceable to what produced it',
    body: 'Traces and spans tie each response to the model call, the retrieval, the version of meaning it read and the grant it ran under. When an answer is wrong, the question is "which step", never "which system".',
    edge: [
      'SREs walking a failed run back to the exact span that broke',
      'Model owners watching cost and latency per agent, per team',
      'Product owners proving an answer\'s provenance to a sceptical user',
    ],
    art: ASSETS.banner3.src,
    pos: '60% center',
  },
  {
    label: 'Evaluations',
    chip: 'Release gates',
    title: 'Nothing ships without clearing its bar',
    body: 'A candidate version of meaning — or of an agent — is frozen, evaluated against a golden suite, and approved by somebody who did not author it. Dev, Test and Prod are gates on meaning itself, not just on code.',
    edge: [
      'Reviewers comparing a candidate against the suite before promotion',
      'Teams catching a regression in retrieval before a customer does',
      'Leads who want "it works" to be a measurement, not a mood',
    ],
    art: ASSETS.banner4.src,
    pos: 'center',
  },
  {
    label: 'Multi-Tenancy',
    chip: 'Isolation',
    title: 'Isolation enforced in the database itself',
    body: 'Row-level security, a non-owning application role and forced policies mean tenant separation holds even if every line of application code is wrong. The org boundary is a property of the schema, not a habit of the middleware.',
    edge: [
      'Platform operators hosting rival business units on one deployment',
      'Security reviewers who test isolation by trying to break it',
      'Clients who ask where their rows end and somebody else\'s begin',
    ],
    art: ASSETS.banner1.src,
    pos: '15% center',
  },
  {
    label: 'Lineage',
    chip: 'Audit',
    title: 'Where every fact came from, end to end',
    body: 'From source column through compiled concept to served answer, lineage is recorded at each hop and the record is append-only and hash-chained. Altering one entry invalidates every entry after it, so verification is a scan rather than a trust exercise.',
    edge: [
      'Auditors replaying how a figure reached a board pack',
      'Data owners tracing which products a deprecated column still feeds',
      'Engineers assessing blast radius before a schema change',
    ],
    art: ASSETS.banner3.src,
    pos: '85% center',
  },
]

export function DomainExplorer() {
  const [active, setActive] = useState(0)
  const d = DOMAINS[active]

  return (
    <section id="capabilities" className="reveal">
      {/* ---- The peach tab band — full-bleed, flush underline ------------- */}
      <div className="bg-pwc-peach">
        <div className="mx-auto max-w-[1440px] px-6 lg:px-10">
          <div
            role="tablist"
            aria-label="Platform capabilities"
            className="flex items-stretch gap-1 overflow-x-auto"
          >
            {DOMAINS.map((t, i) => (
              <button
                key={t.label}
                role="tab"
                aria-selected={i === active}
                onClick={() => setActive(i)}
                className={`relative shrink-0 whitespace-nowrap px-5 py-[18px] text-[15.5px] transition-colors ${
                  i === active ? 'font-semibold text-ink-900' : 'text-ink-900/75 hover:text-ink-900'
                }`}
              >
                {t.label}
                {/* The underline sits flush on the band's bottom edge, exactly
                    as the reference draws it — 4px, mark orange. */}
                {i === active && (
                  <span
                    aria-hidden
                    className="absolute inset-x-0 bottom-0 h-[4px] bg-pwc-logo-bright"
                  />
                )}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* ---- The editorial panel ------------------------------------------ */}
      <div className="bg-white">
        <div className="mx-auto max-w-[1440px] px-6 py-16 lg:px-10">
          {/* `key` remounts the panel per tab so the entrance replays — the
              reference's panels arrive, they do not merely change. */}
          <div
            key={d.label}
            className="grid items-center gap-12 duration-500 animate-in fade-in slide-in-from-bottom-2 lg:grid-cols-12"
          >
            <div className="lg:col-span-5">
              {/* PHOTOGRAPHY, COVER-CROPPED, IN A HAIRLINE FRAME. The first
                  cut of this panel floated a 3D helix render on grey with
                  `object-contain`, which read as clip-art — exactly the note
                  it got. The reference treats panel art as a picture window;
                  a fixed 16/10 frame with `object-cover` is that treatment,
                  and per-tab `object-position` lets a small photo pool serve
                  eight tabs without repeating a crop. */}
              <div className="relative aspect-[16/10] overflow-hidden border border-ink-900/[0.08]">
                <img
                  src={d.art}
                  alt=""
                  aria-hidden
                  className="h-full w-full object-cover"
                  style={{ objectPosition: d.pos }}
                />
                <span
                  aria-hidden
                  className="absolute bottom-0 left-0 h-6 w-1/3 -translate-x-4 bg-pwc-logo-bright"
                  style={{ clipPath: 'polygon(20% 0%, 100% 0%, 80% 100%, 0% 100%)' }}
                />
              </div>
            </div>

            <div className="lg:col-span-6 lg:col-start-7">
              <h3 className="font-serif text-[27px] leading-[1.16] text-ink-900 sm:text-[32px]">
                {d.title}
              </h3>
              {/* The reference chip: solid peach, black text, square corners. */}
              <span className="mt-4 inline-block bg-pwc-peach-deep px-2.5 py-1 text-[12.5px] font-medium text-ink-900">
                {d.chip}
              </span>
              <p className="mt-5 text-[15px] leading-relaxed text-ink-700">{d.body}</p>

              <div className="mt-7">
                <div className="text-[14.5px] font-semibold text-ink-900">Who's got the edge?</div>
                <ul className="mt-3 space-y-2.5">
                  {d.edge.map((e) => (
                    <li key={e} className="flex items-start gap-2.5 text-[13.5px] text-ink-700">
                      <span className="mt-[7px] h-1.5 w-1.5 shrink-0 bg-black" />
                      {e}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
