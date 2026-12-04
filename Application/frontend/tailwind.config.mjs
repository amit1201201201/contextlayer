/**
 * The ONE Tailwind theme — Core Platform.
 *
 * PwC IS THE SOURCE OF TRUTH, AND CONTEXT HELIX IS THE REFERENCE IMPLEMENTATION
 * OF IT. This file is AgentFabric's original theme with the Context Helix theme
 * merged into it, not the other way round: AgentFabric's 1,244 files consume
 * ~200 CSS-variable-backed colour tokens and a dozen bespoke plugins, so it is
 * the theme that cannot move. What moves is the VALUES those variables carry —
 * see `src/design/console.css` and `src/agentfabric/style/index.css`, where the
 * whole palette is repainted to PwC in one place instead of in a thousand
 * components.
 *
 * WHAT WAS MERGED IN, and why it does not collide:
 *
 * · `colors.pwc/brand/ink/page/paper/ok/warn/danger/info/stage` — the Helix
 *   palette. AgentFabric had no token by any of those names; it uses
 *   `destructive`, `warning` and `error`, which stay exactly as they are
 *   because they are STATES rather than brand.
 * · `colors.c.*` — the shell console's shadcn-shaped set, `hsl(var(--c-…))`.
 * · `fontFamily.serif` / `.display` — Helix's editorial faces. `sans` and
 *   `mono` keep AgentFabric's `var(--font-*)` form, and the VARIABLES are
 *   repointed at the PwC stack, so both products resolve to one typography
 *   without either config winning an argument.
 * · geometry (`spacing.chrome/rail`, `maxWidth.content/reading`), the named
 *   `zIndex` ladder, the Helix card shadows, the PwC cover gradients, the
 *   `swift` easing curve and the Helix keyframes. Every key is new.
 *
 * #FD5108 NEVER CARRIES TEXT. It is `pwc.logo`, present so the marks and the
 * large decorative parallelogram can use it. `#D04A02` (`pwc.tangerine`, the
 * Office theme's `accent1`) does every interactive and typographic job because
 * it is the only PwC orange that clears WCAG AA on white.
 */
/** @type {import('tailwindcss').Config} */
import tailwindcssForms from "@tailwindcss/forms";
import tailwindcssTypography from "@tailwindcss/typography";
import { fontFamily } from "tailwindcss/defaultTheme";
import plugin from "tailwindcss/plugin";
import tailwindcssAnimate from "tailwindcss-animate";
import tailwindcssDottedBackground from "tailwindcss-dotted-background";

const config = {
  variants: {
    extend: {
      display: ["group-hover"],
      textColor: ["group-increment-hover", "group-decrement-hover"],
    },
  },
  darkMode: ["class"],
  content: [
    // Three HTML entries, one scanner. Missing one means the classes used only
    // on that page are tree-shaken out of the build while looking perfect in
    // dev — the single most expensive Tailwind mistake there is.
    "./index.html",
    "./agent/index.html",
    "./helix/index.html",
    "./src/**/*.{js,ts,tsx,jsx}",
  ],
  safelist: [
    "bg-status-blue",
    "bg-status-green",
    "bg-status-red",
    "bg-status-yellow",
    /**
     * Component classes composed at runtime — `btn-${variant}`,
     * `chip-${variant}` — never appear as literal strings for the content
     * scanner to find, so Tailwind tree-shakes them and the button renders
     * unstyled in the built bundle while looking perfect in dev. The closed
     * sets are enumerated rather than pattern-matched loosely, so adding a
     * variant to the CSS without adding it here fails visibly at review
     * rather than in production.
     */
    /**
     * WHY STRINGS AND NOT `{ pattern: /.../ }`: Tailwind validates a safelist
     * PATTERN against the utilities it generates itself, and these are hand-
     * authored `@layer components` classes, so every pattern drew a "doesn't
     * match any Tailwind CSS classes" warning on each build. The warning was a
     * false positive -- verified by compiling with and without: 21 selectors
     * disappear when this list is removed -- but a warning nobody can act on
     * trains people to ignore the whole build log. Literal strings safelist
     * identically and warn about nothing.
     */
    // Buttons.
    "btn-brand", "btn-ink", "btn-light", "btn-ghost", "btn-danger",
    "btn-danger-solid", "btn-link", "btn-xs", "btn-sm", "btn-lg",
    // Chips.
    "chip-dark", "chip-light", "chip-brand", "chip-ink", "chip-hollow", "chip-struck",
    // Data tables.
    "dt-head", "dt-cell", "dt-row", "dt-row-selected", "dt-row-focus", "dt-sticky",
    // Surfaces.
    "panel", "panel-tight", "card-raised", "surface-accent", "surface-quiet",
    // Forms.
    "field-label", "field-input", "field-hint", "field-error",
    // Navigation.
    "nav-link", "nav-link-active", "subtab", "subtab-active",
    // Overlays and console chrome.
    "scrim", "overlay-card", "console", "console-phase", "kbd", "hairline", "sr-only-abs",
    "btn-pwc", "btn-pwc-ghost", "media-zoom", "card-pwc", "reveal",
    /**
     * The PwC motion primitives (`src/design/pwc.css`). `in-view` is added by
     * the IntersectionObserver at RUNTIME and `reveal-stagger` / `brand-rule` /
     * `display-reveal` are applied by pages that the scanner has not been
     * pointed at yet — so without this entry Tailwind drops all four and the
     * animations silently do nothing. Verified: before safelisting,
     * `.brand-rule` computed to `rgba(0,0,0,0)` in all three apps.
     */
    "reveal-stagger", "display-reveal", "brand-rule", "in-view",
    // The landing-page Sankey (src/design/ValueFlow.tsx + design/pwc.css).
    "value-flow", "vf-sweep", "vf-ribbon", "vf-live", "vf-arrow",
    // The elevation & gradient layer. `grad-${tone}` and `elev-${plane}` are
    // both composed at runtime by the KPI and hero components.
    "elev-1", "elev-2", "elev-3",
    "grad-steel", "grad-steel-r", "grad-flare", "grad-ember", "grad-cover", "grad-graphite",
    "surface-card", "surface-card-hover", "surface-card-brand",
    "kpi", "kpi-wash", "sheen", "rim",
    "bg-iso", "bg-grid-fine", "toolbar-shell", "input-search", "select-quiet", "rank-mark",
  ],
  important: false,
  theme: {
    container: {
      center: true,
      screens: {
        "2xl": "1400px",
        "3xl": "1500px",
      },
    },
    extend: {
      screens: {
        xl: "1200px",
        "2xl": "1400px",
        "3xl": "1500px",
      },
      keyframes: {
        // Overlay animations
        overlayShow: {
          from: { opacity: 0 },
          to: { opacity: 1 },
        },
        overlayHide: {
          from: { opacity: 1 },
          to: { opacity: 0 },
        },

        // Content animations - now including both scale and clip in one animation
        contentShow: {
          from: {
            opacity: 0,
            transform: "translate(-50%, -50%) scale(0.95)",
            clipPath: "inset(50% 0)",
            boxShadow: "0 4px 8px -2px rgba(0, 0, 0, 0.1)", // Smaller shadow
          },
          to: {
            opacity: 1,
            transform: "translate(-50%, -50%) scale(1)",
            clipPath: "inset(0% 0)",
            boxShadow:
              "0 10px 15px -3px rgba(0, 0, 0, 0.1), 0 4px 6px -2px rgba(0, 0, 0, 0.05)",
          },
        },
        contentHide: {
          from: {
            opacity: 1,
            transform: "translate(-50%, -50%) scale(1)",
            clipPath: "inset(0% 0)",
            boxShadow:
              "0 10px 15px -3px rgba(0, 0, 0, 0.1), 0 4px 6px -2px rgba(0, 0, 0, 0.05)",
          },
          to: {
            opacity: 0,
            transform: "translate(-50%, -50%) scale(0.95)",
            clipPath: "inset(50% 0)",
            boxShadow: "0 4px 8px -2px rgba(0, 0, 0, 0.1)",
          },
        },
        wiggle: {
          "0%, 100%": { transform: "scale(100%)" },
          "50%": { transform: "scale(120%)" },
        },
        "border-beam": {
          "100%": {
            "offset-distance": "100%",
          },
        },
        "pulse-pink": {
          "0%, 100%": { backgroundColor: "hsla(var(--accent-pink), 1)" },
          "50%": { backgroundColor: "hsla(var(--accent-pink), 0.4)" },
        },

        // ---- The PwC / Context Helix motion set ------------------------- //
        // Every key below is new; none collides with the block above.
        "fade-up": {
          "0%": { opacity: "0", transform: "translateY(8px)" },
          "100%": { opacity: "1", transform: "translateY(0)" },
        },
        "fade-in": { "0%": { opacity: "0" }, "100%": { opacity: "1" } },
        "scale-in": {
          "0%": { opacity: "0", transform: "translateY(6px) scale(0.985)" },
          "100%": { opacity: "1", transform: "translateY(0) scale(1)" },
        },
        /* The mobile nav drawer. A full -100% rather than the small offset the
           right-hand variant uses: this panel enters from off-screen, so it has
           its whole width to travel and reads as a drawer rather than a fade. */
        "slide-in-left": {
          "0%": { transform: "translateX(-100%)" },
          "100%": { transform: "translateX(0)" },
        },
        "slide-in-right": {
          "0%": { transform: "translateX(24px)", opacity: "0" },
          "100%": { transform: "translateX(0)", opacity: "1" },
        },
        float: {
          "0%,100%": { transform: "translateY(0)" },
          "50%": { transform: "translateY(-10px)" },
        },
        shimmer: { "100%": { transform: "translateX(100%)" } },
        // A job that is genuinely running, with no honest percentage to report.
        // A fake progress bar in a governance product is a fabricated number.
        indeterminate: {
          "0%": { transform: "translateX(-100%) scaleX(0.4)" },
          "60%": { transform: "translateX(60%) scaleX(0.7)" },
          "100%": { transform: "translateX(220%) scaleX(0.35)" },
        },
        "pulse-ring": {
          "0%": { transform: "scale(0.85)", opacity: "0.55" },
          "70%,100%": { transform: "scale(1.9)", opacity: "0" },
        },
        // ---- Landing brand motion --------------------------------------- //
        // The swoosh TRACES itself rather than fading in. A mark that draws
        // reads as being set; one that springs reads as a toy.
        draw: {
          "0%": { strokeDashoffset: "1" },
          "100%": { strokeDashoffset: "0" },
        },
        // The parallelogram field. 26-35s per cycle is slow enough to read as
        // depth rather than as something moving while you try to read.
        drift: {
          "0%,100%": { transform: "translate3d(0,0,0)" },
          "50%": { transform: "translate3d(38px,-22px,0)" },
        },
        // The helix backdrop breathes. Any faster and it competes with the copy.
        "float-slow": {
          "0%,100%": { transform: "translate(-50%,-50%) scale(1) rotate(0deg)" },
          "50%": { transform: "translate(-50%,-52%) scale(1.04) rotate(1.2deg)" },
        },
        // A swoosh crossing a rule, left to right, then resting.
        sweep: {
          "0%": { transform: "translateX(-120%)" },
          "60%,100%": { transform: "translateX(400%)" },
        },
        // pwc.in's scroll cue. A short nudge with a long rest — a cue that
        // bounces continuously reads as an error state, not an invitation.
        nudge: {
          "0%,72%,100%": { transform: "translateY(0)" },
          "82%": { transform: "translateY(5px)" },
        },
        // The cited node in the hero graph. It is the ONE thing that keeps
        // moving after the reveal settles, because it is the one thing the
        // composition is about: this concept was used in that answer.
        "pulse-node": {
          "0%,100%": { transform: "scale(1)", filter: "brightness(1)" },
          "50%": { transform: "scale(1.14)", filter: "brightness(1.18)" },
        },
      },
      animation: {
        // Animation definitions
        overlayShow: "overlayShow 400ms cubic-bezier(0.16, 1, 0.3, 1)",
        overlayHide: "overlayHide 500ms cubic-bezier(0.16, 1, 0.3, 1)",
        contentShow: "contentShow 400ms cubic-bezier(0.16, 1, 0.3, 1)",
        contentHide: "contentHide 500ms cubic-bezier(0.16, 1, 0.3, 1)",
        wiggle: "wiggle 150ms ease-in-out 1",
        "pulse-pink": "pulse-pink 2s linear infinite",
        "slow-wiggle": "wiggle 500ms ease-in-out 1",
        "border-beam": "border-beam calc(var(--duration)*1s) infinite linear",

        "fade-up": "fade-up 380ms cubic-bezier(0.16,1,0.3,1) both",
        "fade-in": "fade-in 200ms cubic-bezier(0.16,1,0.3,1) both",
        "scale-in": "scale-in 200ms cubic-bezier(0.16,1,0.3,1) both",
        "slide-in-left": "slide-in-left 260ms cubic-bezier(0.16,1,0.3,1) both",
        "slide-in-right": "slide-in-right 240ms cubic-bezier(0.16,1,0.3,1) both",
        float: "float 7s ease-in-out infinite",
        shimmer: "shimmer 1.6s infinite",
        indeterminate: "indeterminate 1.5s cubic-bezier(0.4,0,0.2,1) infinite",
        "pulse-ring": "pulse-ring 2s cubic-bezier(0.4,0,0.6,1) infinite",
        draw: "draw 900ms cubic-bezier(0.16,1,0.3,1) 220ms forwards",
        drift: "drift 28s cubic-bezier(0.45,0,0.55,1) infinite",
        "float-slow": "float-slow 18s cubic-bezier(0.45,0,0.55,1) infinite",
        sweep: "sweep 3.2s cubic-bezier(0.16,1,0.3,1) infinite",
        nudge: "nudge 2.6s cubic-bezier(0.45,0,0.55,1) infinite",
        "pulse-node": "pulse-node 3.4s cubic-bezier(0.45,0,0.55,1) infinite",
      },
      colors: {
        // ================================================================= //
        //  THE PwC BRAND CORE · measured from ppt/theme/theme2.xml, the one
        //  authoritative NAMED PwC palette. Shared by all three route trees.
        // ================================================================= //
        pwc: {
          tangerine: "#D04A02", // accent1 — PRIMARY. 4.50:1 on white.
          "tangerine-700": "#B03E02", // derived — links, small text. 5.94:1.
          // The bright mark orange. On pwc.in this DOES appear as a large
          // decorative parallelogram — so the rule is narrower than "logo
          // only": it is never a text colour and never sits behind text
          // (3.30:1 fails AA). As a graphic shape it is brand-correct, and
          // `#D04A02` still does every interactive and typographic job.
          logo: "#FD5108",
          "logo-bright": "#FF5100", // the shape orange sampled from pwc.in
          red: "#E0301E", // accent2
          orange: "#EB8C00", // accent3
          yellow: "#FFB600", // accent4
          rose: "#DB536A", // accent5
          grey: "#7D7D7D", // accent6
          charcoal: "rgb(var(--pwc-charcoal) / <alpha-value>)", // dk2
          sand: "rgb(var(--pwc-sand) / <alpha-value>)", // lt2 — the only warm surface PwC uses
          // ---- pwc.in surfaces, sampled from the live site ----------------
          peach: "rgb(var(--pwc-peach) / <alpha-value>)",
          "peach-deep": "rgb(var(--pwc-peach-deep) / <alpha-value>)",
          mist: "rgb(var(--pwc-mist) / <alpha-value>)",
          ink: "rgb(var(--pwc-ink) / <alpha-value>)",
        },
        // BRAND-COLOURED TEXT. `text-link` is the readable form of the
        // brand for TYPE, themed so it clears AA on either ground. The ramp
        // below is untouched -- every orange FILL is unchanged.
        link: "rgb(var(--brand-text) / <alpha-value>)",
        // The orange ramp, measured from the CEO Survey chart fills.
        brand: {
          // 50 and 100 are SURFACES that carry text, so they follow the
          // theme. 200-900 are brand fills and never move.
          50: "rgb(var(--brand-surface) / <alpha-value>)",
          100: "rgb(var(--brand-surface-2) / <alpha-value>)",
          200: "#FFCDA8",
          300: "#F9A973",
          400: "#F47B3C",
          500: "#D04A02", // primary
          600: "#B03E02", // hover / links
          700: "#8F3202",
          800: "#6E2701",
          900: "#4D1B01",
        },
        // ---- Ink · text ----------------------------------------------------
        //
        // THESE ARE VARIABLES, NOT HEX, AND THAT IS WHAT MAKES A THEME
        // POSSIBLE. They were literals, so `text-ink-900` compiled to one
        // fixed colour and no amount of CSS could re-theme it -- which is why
        // Helix had no dark mode to offer. The light values now live in
        // `theme.css` on `:root`, and a dark block redefines the same names.
        //
        // The `<alpha-value>` placeholder keeps Tailwind's opacity modifiers
        // working -- `text-ink-900/70`, `border-ink-900/[0.08]` and the ~300
        // other uses of that syntax in this product. A bare `var(--ink-900)`
        // silently drops the alpha and the whole UI loses its hairlines.
        // Hence the channel triplets rather than whole colours.
        //
        // AgentFabric uses NONE of these names (measured: zero occurrences),
        // so this changes exactly one product's rendering.
        ink: {
          900: "rgb(var(--ink-900) / <alpha-value>)",
          800: "rgb(var(--ink-800) / <alpha-value>)",
          700: "rgb(var(--ink-700) / <alpha-value>)",
          600: "rgb(var(--ink-600) / <alpha-value>)",
          500: "rgb(var(--ink-500) / <alpha-value>)",
          400: "rgb(var(--ink-400) / <alpha-value>)",
          300: "rgb(var(--ink-300) / <alpha-value>)",
          200: "rgb(var(--ink-200) / <alpha-value>)",
        },
        // ---- Paper · surfaces ---------------------------------------------
        page: "rgb(var(--page) / <alpha-value>)",
        paper: {
          DEFAULT: "rgb(var(--paper) / <alpha-value>)",
          50: "rgb(var(--paper-50) / <alpha-value>)",
          100: "rgb(var(--paper-100) / <alpha-value>)",
          200: "rgb(var(--paper-200) / <alpha-value>)",
        },
        // ---- Semantic status ----------------------------------------------
        // PLACEHOLDER. No PwC source defines a status palette, and the brand's
        // accents are almost entirely orange/red/yellow/rose — so success and
        // info are derived and awaiting a Brand ruling. All four clear AA.
        // THROUGH VARIABLES, so they stay legible in both themes. These are
        // the AA-on-WHITE variants; on a dark page they fall to roughly
        // 2.4:1 and read as mud. 459 uses of `text-ok` / `bg-warn/15` /
        // `text-danger` in Helix alone were unreadable in dark mode until
        // these were wired up. The HUE never moves -- red means danger in
        // both themes -- only the lightness.
        ok: "rgb(var(--status-ok) / <alpha-value>)",
        warn: "rgb(var(--status-warn) / <alpha-value>)",
        danger: "rgb(var(--status-danger) / <alpha-value>)",
        info: "rgb(var(--status-info) / <alpha-value>)",
        // ---- Stage semantics ----------------------------------------------
        stage: {
          dev: "#7D7D7D",
          test: "#B26A00",
          prod: "#1F3A5F", // no PwC blue exists — placeholder
        },
        /**
         * The console set — the shell's operator screens and, through
         * `src/design/console.css`, the same shadcn shape AgentFabric uses.
         * `<alpha-value>` is what makes `bg-c-card/50` work; the variables are
         * therefore HSL CHANNELS and never colours.
         */
        c: {
          fg: "hsl(var(--c-foreground) / <alpha-value>)",
          bg: "hsl(var(--c-background) / <alpha-value>)",
          muted: "hsl(var(--c-muted) / <alpha-value>)",
          "muted-fg": "hsl(var(--c-muted-foreground) / <alpha-value>)",
          card: "hsl(var(--c-card) / <alpha-value>)",
          "card-fg": "hsl(var(--c-card-foreground) / <alpha-value>)",
          popover: "hsl(var(--c-popover) / <alpha-value>)",
          "popover-fg": "hsl(var(--c-popover-foreground) / <alpha-value>)",
          border: "hsl(var(--c-border) / <alpha-value>)",
          input: "hsl(var(--c-input) / <alpha-value>)",
          primary: "hsl(var(--c-primary) / <alpha-value>)",
          "primary-fg": "hsl(var(--c-primary-foreground) / <alpha-value>)",
          secondary: "hsl(var(--c-secondary) / <alpha-value>)",
          "secondary-fg": "hsl(var(--c-secondary-foreground) / <alpha-value>)",
          accent: "hsl(var(--c-accent) / <alpha-value>)",
          "accent-fg": "hsl(var(--c-accent-foreground) / <alpha-value>)",
          danger: "hsl(var(--c-destructive) / <alpha-value>)",
          "danger-fg": "hsl(var(--c-destructive-foreground) / <alpha-value>)",
          ring: "hsl(var(--c-ring) / <alpha-value>)",
          placeholder: "hsl(var(--c-placeholder) / <alpha-value>)",
          brand: "hsl(var(--c-brand) / <alpha-value>)",
        },

        // ================================================================= //
        //  AgentFabric's own token surface. Every value below resolves
        //  through a CSS variable, and those variables are repainted to the
        //  palette above in `src/agentfabric/style/index.css`.
        // ================================================================= //
        "frozen-blue": "rgba(128, 190, 219, 0.86)", // Custom blue color for the frozen effect
        "frosted-glass": "rgba(255, 255, 255, 0.8)", // Custom frosted glass effect
        "component-icon": "var(--component-icon)",
        "agent-icon": "var(--agent-icon)",
        "low-indigo": "var(--low-indigo)",
        "chat-send": "var(--chat-send)",
        connection: "var(--connection)",
        "almost-dark-gray": "var(--almost-dark-gray)",
        "almost-light-blue": "var(--almost-light-blue)",
        "almost-medium-gray": "var(--almost-medium-gray)",
        "almost-medium-green": "var(--almost-medium-green)",
        "almost-medium-red": "var(--almost-medium-red)",
        "btn-shadow": "var(--round-btn-shadow)",
        "build-trigger": "var(--build-trigger)",
        "chat-trigger": "var(--chat-trigger)",
        "chat-trigger-disabled": "var(--chat-trigger-disabled)",
        "dark-blue": "var(--dark-blue)",
        "dark-gray": "var(--dark-gray)",
        "dark-red": "var(--dark-red)",
        button: {
          primary: "hsl(var(--button-primary))",
          "primary-foreground": "hsl(var(--button-primary-foreground))",
          "primary-hover": "hsl(var(--button-primary-hover))",
          "primary-disabled": "hsl(var(--button-primary-disabled))",
        },
        error: {
          DEFAULT: "var(--error)",
          background: "var(--error-background)",
          foreground: "var(--error-foreground)",
        },
        "high-dark-gray": "var(--high-dark-gray)",
        "high-indigo": "var(--high-indigo)",
        "high-light-gray": "var(--high-light-gray)",
        "info-background": "var(--info-background)",
        "info-foreground": "var(--info-foreground)",
        "light-blue": "var(--light-blue)",
        "light-gray": "var(--light-gray)",
        "light-slate": "var(--light-slate)",
        "medium-blue": "var(--medium-blue)",
        "status-blue": "var(--status-blue)",
        "medium-dark-gray": "var(--medium-dark-gray)",
        "medium-dark-green": "var(--medium-dark-green)",
        "medium-dark-red": "var(--medium-dark-red)",
        "medium-emerald": "var(--medium-emerald)",
        "medium-gray": "var(--medium-gray)",
        "medium-high-indigo": "var(--medium-high-indigo)",
        "medium-indigo": "var(--medium-indigo)",
        "medium-low-gray": "var(--medium-low-gray)",
        "note-amber": "hsl(var(--note-amber))",
        "note-neutral": "hsl(var(--note-neutral))",
        "note-rose": "hsl(var(--note-rose))",
        "note-blue": "hsl(var(--note-blue))",
        "note-lime": "hsl(var(--note-lime))",
        "status-green": "var(--status-green)",
        "status-red": "var(--status-red)",
        "status-yellow": "var(--status-yellow)",
        "status-gray": "var(--status-gray)",
        warning: {
          DEFAULT: "hsl(var(--warning))",
          foreground: "hsl(var(--warning-foreground))",
          text: "hsl(var(--warning-text))",
        },
        "success-background": "var(--success-background)",
        "success-foreground": "var(--success-foreground)",
        "accent-pink-foreground": "hsl(var(--accent-pink-foreground))",
        "accent-purple-foreground": "hsl(var(--accent-purple-foreground))",
        "accent-red-foreground": "hsl(var(--accent-red-foreground))",
        filter: {
          foreground: "var(--filter-foreground)",
          background: "var(--filter-background)",
        },
        beta: {
          background: "var(--beta-background)",
          foreground: "var(--beta-foreground)",
          "foreground-soft": "var(--beta-foreground-soft)",
        },
        "chat-bot-icon": "var(--chat-bot-icon)",
        "chat-user-icon": "var(--chat-user-icon)",
        "code-background": "hsl(var(--code-background))",
        "code-description-background":
          "hsl(var(--code-description-background))",
        "code-foreground": "hsl(var(--code-foreground))",
        canvas: {
          DEFAULT: "hsl(var(--canvas))",
          dot: "hsl(var(--canvas-dot))",
        },
        ice: "var(--ice)",
        selected: "var(--selected)",
        hover: "var(--hover)",
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        "error-red": "hsl(var(--error-red))",
        "error-red-border": "hsl(var(--error-red-border))",
        "node-selected": "hsl(var(--node-selected))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        "emerald-smooth": "hsl(var(--emaral-smooth))",
        "emerald-hard": "hsl(var(--emeral-hard))",
        placeholder: "hsl(var(--placeholder))",
        "hard-zinc": "hsl(var(--hard-zinc))",
        "smooth-red": "hsl(var(--smooth-red))",
        "placeholder-foreground": "hsl(var(--placeholder-foreground))",
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
          hover: "hsl(var(--primary-hover))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
          hover: "hsl(var(--secondary-hover))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        "accent-amber": {
          DEFAULT: "hsl(var(--accent-amber))",
          foreground: "hsl(var(--accent-amber-foreground))",
        },
        "accent-emerald": {
          DEFAULT: "hsl(var(--accent-emerald))",
          foreground: "hsl(var(--accent-emerald-foreground))",
          hover: "hsl(var(--accent-emerald-hover))",
        },
        "accent-indigo": {
          DEFAULT: "hsl(var(--accent-indigo))",
          foreground: "hsl(var(--accent-indigo-foreground))",
        },
        "accent-pink": {
          DEFAULT: "hsl(var(--accent-pink))",
          foreground: "hsl(var(--accent-pink-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        tooltip: {
          DEFAULT: "hsl(var(--tooltip))",
          foreground: "hsl(var(--tooltip-foreground))",
        },
        "code-block": {
          DEFAULT: "#18181B",
          muted: "#27272A",
        },
        "datatype-yellow": {
          DEFAULT: "hsl(var(--datatype-yellow))",
          foreground: "hsl(var(--datatype-yellow-foreground))",
        },
        "datatype-blue": {
          DEFAULT: "hsl(var(--datatype-blue))",
          foreground: "hsl(var(--datatype-blue-foreground))",
        },
        "datatype-gray": {
          DEFAULT: "hsl(var(--datatype-gray))",
          foreground: "hsl(var(--datatype-gray-foreground))",
        },
        "datatype-lime": {
          DEFAULT: "hsl(var(--datatype-lime))",
          foreground: "hsl(var(--datatype-lime-foreground))",
        },
        "datatype-red": {
          DEFAULT: "hsl(var(--datatype-red))",
          foreground: "hsl(var(--datatype-red-foreground))",
        },
        "datatype-violet": {
          DEFAULT: "hsl(var(--datatype-violet))",
          foreground: "hsl(var(--datatype-violet-foreground))",
        },
        "datatype-emerald": {
          DEFAULT: "hsl(var(--datatype-emerald))",
          foreground: "hsl(var(--datatype-emerald-foreground))",
        },
        "datatype-fuchsia": {
          DEFAULT: "hsl(var(--datatype-fuchsia))",
          foreground: "hsl(var(--datatype-fuchsia-foreground))",
        },
        "datatype-purple": {
          DEFAULT: "hsl(var(--datatype-purple))",
          foreground: "hsl(var(--datatype-purple-foreground))",
        },
        "datatype-cyan": {
          DEFAULT: "hsl(var(--datatype-cyan))",
          foreground: "hsl(var(--datatype-cyan-foreground))",
        },
        "datatype-indigo": {
          DEFAULT: "hsl(var(--datatype-indigo))",
          foreground: "hsl(var(--datatype-indigo-foreground))",
        },
        "node-ring": "hsl(var(--node-ring))",
        "neon-fuschia": "hsl(var(--neon-fuschia))",
        "digital-orchid": "hsl(var(--digital-orchid))",
        "plasma-purple": "hsl(var(--plasma-purple))",
        "electric-blue": "hsl(var(--electric-blue))",
        "holo-frost": "hsl(var(--holo-frost))",
        "terminal-green": "hsl(var(--terminal-green))",
        "cosmic-void": "hsl(var(--cosmic-void))",
        "slider-input-border": "var(--slider-input-border)",
        "zinc-foreground": "hsl(var(--zinc-foreground))",
        "red-foreground": "hsl(var(--red-foreground))",
        "indigo-foreground": "hsl(var(--indigo-foreground))",
        "discord-color": "var(--discord-color)",
      },
      borderRadius: {
        /* A FALLBACK, because three steps of this scale were doing nothing.
           `--radius` is declared only by the agentfabric entry's stylesheets,
           so on the shell and contextlayer entries `var(--radius)` resolved to
           nothing at all and `rounded-lg`, `rounded-md` and `rounded-sm` were
           silently inert — a public landing page whose buttons carried
           `rounded-lg` still rendered hard 90° corners, and nothing in the
           markup said why. `rounded-xl` and `rounded-full` are Tailwind's own
           values and kept working, which is what made it look like a choice.

           8px is the number the rest of the system already names: the product's
           `.surface-card` and `.shadow-overlay` set it literally, and
           `helix.css` exempts `.btn-pwc` from the square rule to keep it. An
           entry that declares `--radius` still wins. */
        lg: `var(--radius, 8px)`,
        md: `calc(var(--radius, 8px) - 2px)`,
        sm: "calc(var(--radius, 8px) - 4px)",
        // 6px chips · 8px buttons · 12px tight panels · 16px panels · 32px
        // hero. Tailwind's md/lg/xl/2xl already land on the first four; only
        // the hero radius has to be added.
        "4xl": "32px",
      },
      borderWidth: {
        1.75: "1.75px",
        1.5: "1.5px",
      },
      fontFamily: {
        // `--font-sans` and `--font-mono` are repointed at the PwC stack in
        // src/agentfabric/style/index.css, so AgentFabric's 1,244 files pick
        // up PwC typography without one of them being edited. Arial is
        // BRAND-SANCTIONED rather than a degradation: PwC's own Office theme
        // sets both majorFont and minorFont to Arial.
        sans: ["var(--font-sans)", ...fontFamily.sans],
        mono: ["var(--font-mono)", ...fontFamily.mono],
        // Chivo is not a PwC face. The variable now resolves to the display
        // stack, so the three `font-chivo` call sites became PwC rather than
        // needing to be found and rewritten.
        chivo: ["var(--font-chivo)", ...fontFamily.sans],
        // ITC Charter does every display line in PwC print — and now in the
        // product. The webfont is self-hosted in `src/design/fonts.css`, so
        // this is the REAL face rather than the Georgia stand-in that used to
        // sit here. Georgia is kept at the back of the stack as the fallback
        // during the swap, because it is the closest metric match we have.
        serif: [
          '"PwC ITC Charter"',
          '"ITC Charter Com"',
          "Charter",
          "Georgia",
          "Cambria",
          "serif",
        ],
        // The licensed PwC cut leads. "Helvetica Neue LT Pro" was first here
        // and is installed on nobody's machine, so this stack resolved to Inter
        // on every developer and every user — the product has never actually
        // rendered in a PwC face until now.
        display: [
          '"PwC Helvetica Neue"',
          '"Helvetica Neue LT Pro"',
          '"Helvetica Neue"',
          "Arial",
          "system-ui",
          "sans-serif",
        ],
      },
      letterSpacing: { tightest: "-0.018em" },
      // ---- Geometry tokens ---------------------------------------------- //
      // The chrome is 56px and never scrolls away; the rail is 252px; content
      // is capped at 1360px. Named here so no screen re-measures them by hand.
      spacing: {
        chrome: "56px",
        rail: "252px",
        gutter: "16px",
        "gutter-lg": "24px",
      },
      maxWidth: { content: "1360px", reading: "68ch" },
      boxShadow: {
        "frozen-ring": "0 0 10px 2px rgba(128, 190, 230, 0.5)",
        node: "0 0px 15px -3px rgb(0 0 0 / 0.1), 0 0px 6px -4px rgb(0 0 0 / 0.1);",
        "frosted-ring": "0 0 10px 2px rgba(128, 190, 230, 0.7)",
        "card-soft": "0 1px 0 rgba(20,23,28,0.02), 0 8px 24px -20px rgba(20,23,28,0.12)",
        "card-flat": "0 1px 2px rgba(20,23,28,0.03)",
        "card-light": "0 1px 2px rgba(20,23,28,0.03), 0 12px 34px -26px rgba(20,23,28,0.14)",
        "card-hover": "0 1px 2px rgba(20,23,28,0.04), 0 22px 48px -28px rgba(80,40,10,0.24)",
        /* Tinted to the mark orange #FF5100, matching the primary button it
           falls beneath — a glow in the older #D04A02 under a brighter button
           reads as a shadow from a different light. */
        glow: "0 1px 2px rgba(20,23,28,0.04), 0 20px 60px -22px rgba(255,81,0,0.26)",
        overlay: "0 8px 24px rgba(3,4,4,.14), 0 0 0 1px rgba(20,23,28,0.07)",
        // Overlays sit above content and need a deeper, softer fall-off than a
        // card — otherwise a drawer reads as a panel that lost its column.
        drawer: "-24px 0 64px -32px rgba(20,23,28,0.30), 0 0 0 1px rgba(20,23,28,0.06)",
        dialog: "0 32px 80px -32px rgba(20,23,28,0.42), 0 0 0 1px rgba(20,23,28,0.07)",
        // The hairline a sticky table column casts over the scrolling body, so
        // the identity column reads as pinned rather than accidentally aligned.
        "sticky-col": "10px 0 12px -12px rgba(20,23,28,0.16)",
        "sticky-row": "0 10px 12px -12px rgba(20,23,28,0.14)",
      },
      backdropBlur: {
        xs: "2px",
      },
      backgroundSize: { shimmer: "200% 100%" },
      backgroundImage: {
        // The cover gradient, measured from the PwC India playbook.
        "pwc-cover": "linear-gradient(115deg,#FEDBE0 0%,#FEAA87 45%,#FFFFFF 100%)",
        "brand-sheen": "linear-gradient(115deg,#D04A02 0%,#EB8C00 55%,#FFB600 100%)",
      },
      transitionTimingFunction: {
        // The one easing curve. Everything that moves in this platform moves
        // on it, which is why the motion reads as one hand rather than four.
        swift: "cubic-bezier(0.16,1,0.3,1)",
      },
      transitionDuration: { interactive: "150ms", surface: "200ms" },
      zIndex: {
        60: "60",
        70: "70",
        80: "80",
        90: "90",
        100: "100",
        999: "999",
        // A single named z-order ladder. Overlays are the one place where an
        // ad-hoc number quietly wins an argument it should not have been in.
        rail: "40",
        chrome: "30",
        drawer: "60",
        dialog: "70",
        tooltip: "80",
      },
      fontSize: {
        xxs: "11px",
        mmd: "13px",
      },
    },
  },

  plugins: [
    tailwindcssAnimate,
    tailwindcssForms({
      strategy: "class", // only generate classes
    }),
    plugin(({ addUtilities }) => {
      addUtilities({
        ".scrollbar-hide": {
          /* IE and Edge */
          "-ms-overflow-style": "none",
          /* Firefox */
          "scrollbar-width": "none",
          /* Safari and Chrome */
          "&::-webkit-scrollbar": {
            display: "none",
          },
        },
        ".truncate-multiline": {
          display: "-webkit-box",
          "-webkit-line-clamp":
            "3" /* Change this number to the number of lines you want to show */,
          "-webkit-box-orient": "vertical",
          overflow: "hidden",
          "text-overflow": "ellipsis",
        },
        ".truncate-doubleline": {
          display: "-webkit-box",
          "-webkit-line-clamp":
            "2" /* Change this number to the number of lines you want to show */,
          "-webkit-box-orient": "vertical",
          overflow: "hidden",
          "text-overflow": "ellipsis",
        },
        ".word-break-break-word": {
          wordBreak: "break-word",
        },
        ".arrow-hide": {
          "&::-webkit-datatype-spin-button": {
            "-webkit-appearance": "none",
            margin: 0,
          },
          "&::-webkit-outer-spin-button": {
            "-webkit-appearance": "none",
            margin: 0,
          },
        },
        ".password": {
          "-webkit-text-security": "disc",
          "font-family": "text-security-disc",
        },
        ".stop": {
          "-webkit-animation-play-state": "paused",
          "-moz-animation-play-state": "paused",
          "animation-play-state": "paused",
        },
        ".custom-scroll": {
          "&::-webkit-scrollbar": {
            width: "8px",
            height: "8px",
          },
          "&::-webkit-scrollbar-track": {
            backgroundColor: "hsl(var(--muted))",
          },
          "&::-webkit-scrollbar-thumb": {
            backgroundColor: "hsl(var(--border))",
            borderRadius: "999px",
          },
          "&::-webkit-scrollbar-thumb:hover": {
            backgroundColor: "hsl(var(--placeholder-foreground))",
          },
          "&::-webkit-scrollbar-corner": {
            backgroundColor: "transparent",
          },
          cursor: "auto",
        },
        ".dark .theme-attribution .react-flow__attribution": {
          backgroundColor: "rgba(255, 255, 255, 0.2)",
          padding: "0px 5px",
        },
        ".dark .theme-attribution .react-flow__attribution a": {
          color: "black",
        },
        ".text-align-last-left": {
          "text-align-last": "left",
        },
        ".text-align-last-right": {
          "text-align-last": "right",
        },
        ":focus-visible": {
          outline: "none  !important",
          outlineOffset: "0px !important",
        },
        ".note-node-markdown": {
          lineHeight: "1",
          "& ul li::marker": {
            color: "black",
          },
          "& ol li::marker": {
            color: "black",
          },
          "& h1, & h2, & h3, & h4, & h5, & h6, & p, & ul, & ol": {
            marginBottom: "0.25rem",
          },
        },
      });
    }),
    tailwindcssTypography,
    tailwindcssDottedBackground,
    plugin(({ addUtilities, theme, e }) => {
      const colors = theme("colors");

      const generateUtilities = (colors, prefix = "") => {
        return Object.keys(colors).reduce((acc, colorName) => {
          const colorValue = colors[colorName];
          const className = prefix ? `${prefix}-${e(colorName)}` : e(colorName);

          if (typeof colorValue === "string") {
            acc[`.truncate-${className}`] = {
              position: "relative",
              overflow: "hidden",
              pointerEvents: "none",
              "&::after": {
                content: '""',
                position: "absolute",
                inset: "0 0 0 0",
                background: `linear-gradient(to right, transparent 80%, ${colorValue})`,
              },
            };
          } else if (typeof colorValue === "object") {
            // Use the DEFAULT value for the base class if it exists
            if (colorValue.DEFAULT) {
              acc[`.truncate-${className}`] = {
                position: "relative",
                overflow: "hidden",
                pointerEvents: "none",
                "&::after": {
                  content: '""',
                  position: "absolute",
                  inset: "0 0 0 0",
                  background: `linear-gradient(to right, transparent 80%, ${colorValue.DEFAULT})`,
                },
              };
            }
            // Recursively generate utilities for nested color objects
            Object.assign(acc, generateUtilities(colorValue, className));
          }

          return acc;
        }, {});
      };

      const newUtilities = generateUtilities(colors);

      addUtilities(newUtilities, ["responsive", "hover"]);
    }),
    plugin(({ addVariant }) => {
      addVariant("group-increment-hover", ":merge(.group-increment):hover &");
      addVariant("group-decrement-hover", ":merge(.group-decrement):hover &");
    }),
  ],
};

export default config;
