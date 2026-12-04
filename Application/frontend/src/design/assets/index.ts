/**
 * The asset registry.
 *
 * Every image in the product is referenced by NAME from here, never by a
 * relative path from a component. Three reasons, in order of how much they
 * cost when ignored:
 *
 * · A path typed in a component is a path Vite cannot check. It fails at
 *   runtime, on the one screen nobody opened before the demo.
 * · Alt text belongs with the asset, not with each of the six places it is
 *   used. Decorative art carries `alt: ''` exactly once, here, rather than
 *   being given six different well-meant descriptions of a gradient.
 * · `#FD5108` is the logo swoosh and nothing else. Keeping the marks in one
 *   registry is what makes "which file is the wordmark" a question with one
 *   answer.
 *
 * Names describe the asset's ROLE, not its filename. The files were exported
 * from a brand pack and are named `newUI_4.webp`; that is not a name any screen
 * should have to reason about.
 */

import brandLogo from './pwc-full/brand-logo.png'
import helixNew from './pwc-full/helix_new.png'
import iop1 from './pwc-full/iop1.png'
import newLogo from './pwc-full/newlogo.png'
import banner1 from './pwc-full/pwc-com-banner-1.jpg'
import agentHelixArt from './pwc-full/agenthelix.png'
import banner3 from './pwc-full/pwc-com-banner-3.jpg'
import banner4 from './pwc-full/pwc-com-banner-4.jpg'
import comLogoDark from './pwc-full/pwc-com-logo-dark.png'
import comLogo from './pwc-full/pwc-com-logo.png'
import comWordmark from './pwc-full/pwc-com-wordmark.png'
import comWordmarkWhite from './pwc-full/pwc-com-wordmark-white.png'
import pwcImg2 from './pwc-full/pwc_img2.jpg'
import pwcImg3 from './pwc-full/pwcimg3.jpg'
import pwcImg4 from './pwc-full/pwcimg4.jpg'
import pwcImg5 from './pwc-full/pwcimg5.jpg'

import helixHero from './helix/helix-hero.png'
import heroLoop from './pwc-full/hero-loop.jpg'
import pwcDash from './pwc-full/pwc-dash.jpg'

/* The three OFFICIAL PwC pictograms, lifted from the reinvention capture.
 * They are 72-grid filled hairline paths at ~2.25 weight and they ship with
 * id="Gradient" because PwC fills them with gradients — nothing hand-drawn in
 * a 24-grid stroke matches that, which is why these are theirs and not ours.
 * Only three exist in the capture, so only three are offered. */
import pictWorld from './pict/PwC_pict_world_rgb_black.svg'
import pictOpex from './pict/PwC_pict_operating-expense_rgb_black.svg'
import pictGrowth from './pict/PwC_pict_growth-economy_rgb_black.svg'
import helixMarkPng from './helix/helix-mark.png'
import platformArt from './helix/platform-art.png'
import helixBrandLogo from './helix/brand-logo.png'
import emptyProductArt from './helix/empty-product.png'
import orchestratorArt from './helix/orchestrator.png'
import readerAgentArt from './helix/reader-agent.png'

export type AssetKind = 'logo' | 'wordmark' | 'banner' | 'photograph' | 'illustration'

export interface AssetEntry {
  readonly src: string
  readonly kind: AssetKind
  /**
   * Empty string means genuinely decorative — the element gets `alt=""` and
   * disappears from the accessibility tree, which is correct for a gradient
   * and wrong for a logo.
   */
  readonly alt: string
  readonly file: string
}

export const ASSETS = {
  // ---- Marks -------------------------------------------------------------
  pwcLogo: { src: comLogo, kind: 'logo', alt: 'PwC', file: 'pwc-com-logo.png' },
  pwcLogoDark: { src: comLogoDark, kind: 'logo', alt: 'PwC', file: 'pwc-com-logo-dark.png' },
  pwcWordmark: { src: comWordmark, kind: 'wordmark', alt: 'PwC', file: 'pwc-com-wordmark.png' },
  /** Same mark, recoloured: the "pwc" letters go white, the orange dash is
   *  untouched (it was already legible). For the wordmark on a photograph
   *  or other dark brand surface, where the near-black default would need
   *  an opaque box behind it to read at all. */
  pwcWordmarkWhite: { src: comWordmarkWhite, kind: 'wordmark', alt: 'PwC', file: 'pwc-com-wordmark-white.png' },
  /** The empty-state illustration on Products. Decorative — the heading beside
   *  it already says there is nothing here — so `alt` is empty by design, and
   *  it is rendered as a MASK rather than an <img>: the file carries its own
   *  orange gradient, and the mark has to be one flat brand orange that follows
   *  the theme. See `components/ContextMark.tsx`. */
  emptyProduct: { src: emptyProductArt, kind: 'illustration', alt: '', file: 'helix/empty-product.png' },
  /** The Context Studio orchestration diagram: the hub, and the nine readers on
   *  its spokes. Decorative — each node carries its own text label and an
   *  `aria-label` with its state — so `alt` is empty by design. */
  orchestrator: { src: orchestratorArt, kind: 'illustration', alt: '', file: 'helix/orchestrator.png' },
  readerAgent: { src: readerAgentArt, kind: 'illustration', alt: '', file: 'helix/reader-agent.png' },
  pwcBrandLogo: { src: brandLogo, kind: 'logo', alt: 'PwC', file: 'brand-logo.png' },
  pwcLogoAlt: { src: newLogo, kind: 'logo', alt: 'PwC', file: 'newlogo.png' },
  helixMark: { src: helixNew, kind: 'logo', alt: 'Context Helix', file: 'helix_new.png' },
  helixMarkFlat: { src: helixMarkPng, kind: 'logo', alt: 'Context Helix', file: 'helix/helix-mark.png' },
  helixBrandLogo: { src: helixBrandLogo, kind: 'logo', alt: 'Context Helix', file: 'helix/brand-logo.png' },

  // ---- Banners — wide, for hero bands and cover blocks --------------------
  banner1: { src: banner1, kind: 'banner', alt: '', file: 'pwc-com-banner-1.jpg' },
  // `banner2` is GONE deliberately. `pwc-com-banner-2.webp` is a corrupt
  // export: it decodes to valid 800×450 dimensions — so `naturalWidth` checks
  // pass and nothing errors — but the pixel data is glitched garbage that
  // renders as a near-blank frame. Deleting the entry (not just the usages)
  // is what makes the file unreachable; the .webp stays on disk only as
  // evidence for whoever re-exports it from the brand pack.
  banner3: { src: banner3, kind: 'banner', alt: '', file: 'pwc-com-banner-3.jpg' },
  /** The helix form. Used as a large, low-opacity backdrop — decorative. */
  helixArt: { src: agentHelixArt, kind: 'illustration', alt: '', file: 'agenthelix.png' },
  banner4: { src: banner4, kind: 'banner', alt: '', file: 'pwc-com-banner-4.jpg' },
  /** The warm auditorium frame. The brightest of the banners — the one that
   *  survives being cropped into a short plate without going murky. */
  heroLoop: { src: heroLoop, kind: 'banner', alt: '', file: 'pwc-full/hero-loop.jpg' },
  /** Supplied as `pwc-dash.png` but actually an AVIF; transcoded to JPEG so an
   *  older corporate Edge cannot render the band blank. 1600x893. */
  pwcDash: { src: pwcDash, kind: 'photograph', alt: '', file: 'pwc-full/pwc-dash.jpg' },

  // ---- Official PwC pictograms -------------------------------------------
  pictWorld: { src: pictWorld, kind: 'illustration', alt: '', file: 'pict/PwC_pict_world_rgb_black.svg' },
  pictOpex: { src: pictOpex, kind: 'illustration', alt: '', file: 'pict/PwC_pict_operating-expense_rgb_black.svg' },
  pictGrowth: { src: pictGrowth, kind: 'illustration', alt: '', file: 'pict/PwC_pict_growth-economy_rgb_black.svg' },

  // ---- Photography -------------------------------------------------------
  photo1: { src: pwcImg2, kind: 'photograph', alt: '', file: 'pwc_img2.jpg' },
  photo2: { src: pwcImg3, kind: 'photograph', alt: '', file: 'pwcimg3.jpg' },
  photo3: { src: pwcImg4, kind: 'photograph', alt: '', file: 'pwcimg4.jpg' },
  photo4: { src: pwcImg5, kind: 'photograph', alt: '', file: 'pwcimg5.jpg' },

  // ---- Illustration ------------------------------------------------------
  platformArt: { src: platformArt, kind: 'illustration', alt: '', file: 'helix/platform-art.png' },
  helixHero: { src: helixHero, kind: 'illustration', alt: '', file: 'helix/helix-hero.png' },
  productShot: { src: iop1, kind: 'illustration', alt: '', file: 'iop1.png' },

  // ---- Deliberately absent · third-party 3D stock -------------------------
  //
  // `newUI_1..10.webp`, `new-img-1.webp` and `uii10.webp` are still on disk in
  // `pwc-full/`, and they have **no entry here on purpose.**
  //
  // The first three are purple/indigo 3D illustration stock — glass shields,
  // floating brains with thumbs up and down, isometric platform stacks. They
  // are not PwC. They were once registered as `texture`, which reads as "brand
  // surface", and that is exactly how a purple shield ended up on the landing
  // page. `uii10.webp` is genuine but is a screen capture of pwc.com with the
  // live site's own navigation bar baked into the frame.
  //
  // Since this registry is the only supported way to reach an image, leaving
  // them out is what makes them unreachable rather than merely discouraged —
  // and it keeps 475KB of unrendered stock out of the bundle, which a comment
  // could not do. PwC photography is `banner*` and `photo*`; the brand's own
  // geometry is the parallelogram, drawn in CSS.
} as const satisfies Record<string, AssetEntry>

export type AssetName = keyof typeof ASSETS

/** `asset('pwcWordmark')` → the resolved URL. Typo-proof at compile time. */
export function asset(name: AssetName): string {
  return ASSETS[name].src
}

/** `altFor('pwcWordmark')` → `'PwC'`; decorative assets return `''` by design. */
export function altFor(name: AssetName): string {
  return ASSETS[name].alt
}

/** Everything of one kind, for a gallery or a rotating cover. */
export function assetsOfKind(kind: AssetKind): AssetEntry[] {
  return (Object.keys(ASSETS) as AssetName[]).map((k) => ASSETS[k]).filter((a) => a.kind === kind)
}

/**
 * The marks a screen is likely to reach for by role rather than by name.
 * `logoSwoosh` is intentionally absent — `#FD5108` belongs to the mark files
 * and never to a UI fill.
 */
export const BRAND = {
  wordmark: ASSETS.pwcWordmark,
  logo: ASSETS.pwcLogo,
  logoDark: ASSETS.pwcLogoDark,
  productMark: ASSETS.helixMark,
} as const
