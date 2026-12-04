# Lakes — proposed UI

Open `index.html` directly in a browser. No build, no server, no network.
Resize the window, zoom to 125/150%, and open DevTools device mode — every
breakpoint is real, not a screenshot.

```
MockUI-Design/
  index.html     markup — rail, topbar, page head, figures, ramp, features, table, cards, drawer
  styles.css     the design foundation + every responsive rule
  app.js         filtering, sorting, selection, view toggle, drawer, states (vanilla JS)
  audit.mjs      the acceptance test — drives every control, then measures
  assets/fonts/  PwC ITC Charter + PwC Helvetica Neue, from src/design/fonts
  assets/pict/   three OFFICIAL PwC pictograms, from the reinvention capture
  assets/img/    PwC photography, from src/design/assets/pwc-full
```

**States.** A black switcher sits at the bottom of the page: **Ready · Loading ·
Error · First run**. Or drive it by URL — `?state=loading`, `?state=error`,
`?state=firstrun`. Add `?bare=1` to remove the switcher for clean screenshots.

**Acceptance test.** `cd frontend && node MockUI-Design/audit.mjs`. It clicks
through every control and then measures what the eye misses. Anything it tags
`BUG` / `A11Y` / `WARN` is a defect; `INFO` lines are observations kept on
purpose. It currently reports none.

---

## Where the design came from

Not from a brand PDF. From pwc.com's own shipped stylesheet and from the
reference pages, read directly:

| Source | What it settled |
|---|---|
| `pwc.in/reinvention` | Orange is a **block** with **black** text, square corners, 3px active-tab bar |
| `pwc.com/gx` "value in motion" | Big figures are Helvetica Neue **Light**, not serif; serif is for statements |
| `pwc.in` AI sector band | Figures divided by **vertical rules**, never boxed into tiles |
| `pwc.in/consulting/…/digital-strategy` | Cards are square, flat, hairline-separated; icons are thin orange line-art |
| `style-colors-rebrand.min.css` | The exact hexes — `#FD5108`, `#F5F7F8`, `#DFE3E6`, `#787E8A`, `#303236` |

### The five rules

1. **Nothing is rounded.** pwc.com sets `border-radius:0` on its primary button
   explicitly. Buttons, inputs, chips, avatars, cards — all square.
2. **Nothing casts a shadow.** Separation is a 1px hairline or a change of
   surface tint. Elevation is reserved for true overlays (drawer, menu).
3. **#FD5108 is a block, not an accent.** It fills the one primary button and
   the 3px state indicator, and carries **black** text. It never sets body copy
   — at 3.3:1 on white it cannot. `#C52B09` does that job at 5.6:1.
4. **One serif moment per screen.** ITC Charter carries the page title and
   nothing else. Helvetica Neue carries every other pixel.
5. **Figures are divided by rules, not boxed.**

---

## What changed on this page, and why

| Before | After | Reason |
|---|---|---|
| Peach hero band, isometric cube, "What I build" | Compact page head: `Lakes` + one factual line + actions | ~210px above the fold carrying no information. No enterprise console opens with a marketing hero. |
| "A lake never compiles — the products inside it do." | "Curated sources and concepts for one business domain. Context products are versioned and released from inside a lake." + `How lakes work` link | The first is a slogan. The second is what the object is. Documentation belongs behind a link. |
| "Most developed / Ranked by curated meaning, then by what has been built on it." | Deleted | The Sort control already says it. Explaining your ranking algorithm in a section heading is a confession that the ranking isn't obvious. |
| Rank badges 1–4 on cards | Deleted | Order already conveys rank. A numbered badge implies a precision the weighting formula doesn't have. |
| Four rounded stat tiles with icons | Five figures divided by vertical rules | The PwC pattern, and it fits five metrics in the height the old one used for four. |
| Captions: "6 with no meaning yet", "Waiting on a person" | "2 with no concepts yet", "In 12 lakes" | Same information, no voice. |
| Featured cards as the default view | Four flat **blocks** on top, then a table; cards remain a toggle | 25 lakes is a list. A table answers "which one has open items" in one scan; four hero cards answer it in four scrolls. The card view survives because it is better for browsing an unfamiliar estate. |
| Unlabelled two-tone progress bar | Deleted | A bar with no scale is decoration. |
| Numbers 1–8 beside each nav item | Deleted | No enterprise product numbers its navigation. |
| Monospace breadcrumb | Sans breadcrumb | Mono is for identifiers and code. Scope paths keep it; breadcrumbs don't. |
| — | Owner, Updated, bulk selection, row count, "counts refreshed" | Present in every comparable console and genuinely load-bearing: you cannot govern an estate you cannot attribute or date. |
| — | Figures are clickable filters | "491 open items" is only worth printing if you can act on it. Clicking it filters to the lakes that have them. |
| Summary numbers hard-coded | Derived from the dataset | The current page shows 25 lakes over a list of 11. One disagreeing number costs you trust in all the others. |

---

## Round 2 — the signature

The first pass was correct and quiet. Correct is not the same as memorable, so
I went back through `pwc.com/gx/en/issues/value-in-motion.html?domain=T2` with
UI automation and pulled the three devices that actually carry that page. All
three are now on Lakes, and all three carry real data — none of them is
decoration.

### 1. The ranked ramp

Value in Motion's "Domains 2035" column is one bar per domain, shaded from full
`#FD5108` down to pale peach by magnitude, with everything unranked in grey.

Here it is concept distribution: one band per lake, width by share, shaded down
the same six brand stops — **interpolated across however many ranked lakes
exist**, so the descent stays smooth on 12 lakes or 60 rather than flattening
into one tint after sixth place. Lakes holding nothing are the grey stub at the
end. Hover names the band and gives it a rank; click filters the list.

It answers a question no column of numbers answers: *is the meaning
concentrated or spread?* Today the top three hold 48%.

### 2. The flat selectable block — cards, on top, with room

Your note: cards at the bottom made no sense, and they were clustered. Both
were fair, and one was a bug: `.grid{display:grid}` is a class rule and
`hidden` is a UA attribute rule, so the class won and the grid rendered
*underneath* the table instead of instead of it. Fixed globally with
`[hidden]{display:none !important}`.

Then the design answer. **Recently active** is now four blocks across the top,
built like Value in Motion's scenario bars: no border, no shadow, a solid tint,
a small label and an enormous Helvetica Light figure. First is peach because it
is first in a list sorted by recency — not an arbitrary highlight. The full
card grid, when you toggle to it, now runs 2–3 across instead of 4, with 24px
padding and 18px titles.

### 3. The parallelogram, and one moment of contrast

The PwC mark is two skewed bars, and `pwc.com` uses that skew as its hero shape.
It is now the lake glyph (peach, going solid orange on row hover), the corner
flash on a featured block, and a light sweep that crosses the primary button on
hover.

The bigger move: **Open items is a solid orange block with black text** — the
exact treatment `pwc.in` gives its "Click here". Every other pixel on the page
is white, grey or hairline, which is what lets one block be loud. It is also
the only number on the screen that demands an action, and clicking it filters
to the lakes that have them. Selected, it inverts to black with an orange
figure.

Plus motion that Value in Motion also uses and that costs nothing: the five
figures count up over 620ms, the ramp bands grow in from zero on a 34ms
stagger, rows and blocks rise 6px on entrance. All of it is disabled outright
under `prefers-reduced-motion`.

### Page order now

```
page head          Lakes · one line · Export / New lake
figures            5 columns, rules not boxes, last one solid orange
ranked ramp        concept distribution + hover legend
RECENTLY ACTIVE    4 flat blocks, huge Light figures
ALL LAKES          filter bar → table (or card grid)
```

---

## Round 3 — driven and measured

I ran the mock through the same UI automation I used on pwc.com: every control
clicked, every breakpoint measured, contrast computed against the actually-
painted background rather than the assumed one. It found nine defects. All are
fixed and the test is checked in as `audit.mjs` so they cannot come back.

### What the automation caught

| Defect | Why it mattered | Fix |
|---|---|---|
| Search **clear button rendered at 6×6px** | `line-height:0` on an inline-block starved its own box; the 14px icon overflowed a padding-only button. The clear affordance was a sliver next to the Status label — findable by accident. | Explicit `display:grid` box at 24px. Same fix applied to `.btn-icon` so the failure cannot recur. |
| Table rows were **click-to-open with no keyboard path** | The whole list was mouse-only. | The lake name is a real `<a>`; the row shows `:focus-within`. Standard, and it keeps `<tr>` semantics honest. |
| **Five contrast failures** | Rail group labels, the rail copyright, the `Ctrl K` hint and the scope path on the peach block all used `--g-700` (#787E8A) at 4.08:1. The `—` for zero sat at 1.54:1 — invisible, and the only thing separating "none" from "still loading". | All moved to `--ink-quiet` (5.01:1); the peach block steps up to `--ink-body`. |
| **Targets under 24px** — sort headers (17px), breadcrumbs (18px), checkboxes (15px), chip dismiss (18px) | WCAG 2.2 AA 2.5.8. | `min-height` on the headers and crumbs; a padded `<label>` carries the checkbox hit area (36×35) without growing the box; chip dismiss to 24px. |
| **11px horizontal overflow at 340px** | Five topbar controls could not keep their labels. | Autopilot goes icon-only below 480px; the topbar mark drops below 400px. |
| **Drawer kept a cancelled draft** | Reopen and you are editing the lake you just abandoned. | Reset on open. |
| Sorting by **Status or Owner desynced the Sort select** | The toolbar displayed a sort that was no longer in effect. | Both are now real options in the select. |
| **Two filters were invisible** | The orange Open-items block and the ramp's grey stub filter the list, but neither appears in the toolbar — you could land in a filtered list with no explanation and no way back but reload. | A **Filtered by** chip row states every active filter and dismisses them individually, plus Clear all. |
| **Bulk bar undercounted** | Select 14, filter to 2, and the bar said "2 selected" while Archive would have taken 14. | Reports the true total and discloses "(12 not shown under the current filter)". |

Two things it flagged that are **not** defects, and why:

- **Ramp bands can be 20px wide.** WCAG 2.5.8's equivalence exception applies —
  every band is also a row in the table below, which is the primary control.
  Distorting the visualisation to hit a target size would cost more than it buys.
- **"How lakes work" is a 16px-tall link.** Inline link inside a sentence —
  explicitly exempt.

### What I added while I was in there

The three states I had flagged as missing are now built, because a console
spends real time in all of them and they are where products look unfinished:

- **Loading** — skeleton rows on the *exact* row rhythm, with the header strip,
  so nothing shifts when data lands. The summary band hides rather than showing
  1,884 concepts above a spinner. Sweep animation off under reduced motion.
- **Error** — parallelogram badge, plain-language cause, the actual request line
  in mono (`GET /api/lakes → 504 after 30s · req 8f2c-41ab`), retry and a route
  to Observability. Says "nothing has changed — this is a read", which is the
  first thing anyone wants to know.
- **First run** — not the no-results screen wearing different words. Serif
  headline, the two things a new workspace must do, and three numbered steps
  explaining what a lake is for.

Plus a skip link, `aria-live` on the result count, and `aria-busy` while loading.

---

## Round 4 — the glaze

The page was correct, accessible and flat. Flat was the problem: it used the
brand's colour without using the brand's *material*. Three things were wrong,
and all three came from the reference rather than from taste.

### 1. PwC does not paint flat orange

The reinvention wheel, the Value-in-Motion hexagon and the GCC banner are all
**gradient-filled** — lit from the top left, deepened at the bottom right. That
single difference is most of what separates "uses the brand colour" from "looks
like PwC". There are now three depths, used consistently:

| Token | Where |
|---|---|
| `--glaze-o` | the loud one — the action band, the primary button, the section rules |
| `--glaze-peach` | the warm one — the lead block, the Open-items cell, the error badge |
| `--glaze-wash` | the page itself, behind the title / figures / ramp |

The ramp bands each carry a top-left highlight and a bottom shade, so the whole
distribution picks up one light source instead of reading as a bar chart.

**But not everywhere.** The first pass at this glazed the entire page and it
turned the orange from an accent into a wash. PwC alternates: a warm section,
then a white one. So the page now runs *warm zone → loud orange band → white
content with a single tinted lead block → white list*.

### 2. The icons were mine, not theirs

Official PwC pictograms are **filled hairline paths on a 72-unit grid at ~2.25
weight** and they ship with `id="Gradient"` because PwC fills them with
gradients. My Lucide-style 1.6/24 strokes are roughly twice as heavy and drawn
in a different grammar entirely. That was a real part of "not PwC-ish".

So: the three official pictograms from the reinvention capture
(`PwC_pict_world`, `PwC_pict_operating-expense`, `PwC_pict_growth-economy`) now
carry the first-run steps, where they are semantically earned. The chevrons are
PwC's own — a heavier, round-capped stroke on a 47.55×74 grid, not a generic
2px Lucide chevron.

I deliberately did **not** hand-draw a fourth pictogram in that grammar and
present it as PwC's. Only three exist in the capture, so only three are used.

### 3. The parallelogram — you were right to ask

You questioned it, and the answer is in PwC's own photography. Both
`hero-loop.jpg` and `pwc-com-banner-3.jpg` — their assets, already in this repo
— carry a **large orange parallelogram slab laid across the image**, bleeding
off the frame. It is the brand's signature hero device.

My mistake was using it timidly: a 24px badge behind an icon. It is now used the
way they use it — big, overlapping, bleeding off the edge — across the first-run
hero photograph, and as the light sweep on the action band.

### What got added

- **The action band.** Straight from
  `pwc.in/services/global-capability-centre-gcc`: full-bleed orange, a bordered
  icon square, a small label over a large bold title, an arrow at the end. It is
  the one loud object on the page and the only one carrying a verb — *275
  decisions across 12 lakes need a person*. Clicking it filters the list.
- **First run gets photography.** It is the one screen here that earns it:
  PwC's own image, scrimmed, with two orange slabs across it and the headline in
  white Charter.
- **Editorial section headings.** `Recently active` and `All lakes` are set in
  Charter at 24px with an orange rule, not in 10px uppercase caps.
- **Display type up.** Page title to 46px, figures to 42px, feature figures to
  46px. The working sizes — table, labels, controls — did not move.

### One thing the glaze broke, and how it was caught

White text on the orange gradient measures **2.34:1** at the light end. It
failed on the action band, the primary button and the active Open-items cell.

The audit did not catch it at first: `getComputedStyle` reports
`backgroundColor: transparent` for a gradient, so the checker fell through to
whatever was behind and reported a nonsense 1.00:1. It now **extracts every
colour stop out of the gradient and tests the worst one**, which is the correct
test — text over a gradient has to clear the bar at its darkest *and* lightest
point.

The fix is also the more PwC-typical treatment: **black on orange**, which is
what `pwc.in/reinvention` sets on its own "Click here" block and its active
tabs, and which measures 5.2–8.9:1 across this entire ramp. The GCC band's white
text is the outlier, not the rule.

---

## Enterprise coverage

**Breakpoints** — every rule is `rem`-based, so browser zoom and Windows text
scaling move the whole chrome together.

| Width | Behaviour |
|---|---|
| ≥ 1900 | Content capped at 104rem; page keeps its left rag rather than stretching to 4K |
| 1341–1900 | Full rail (264px), all ten columns |
| 1181–1340 | Owner column drops |
| 1061–1180 | Edges drops |
| 1025–1060 | Updated drops; rail auto-collapses to a 64px icon strip unless pinned |
| 760–1024 | Rail becomes an off-canvas drawer with scrim; table gets its own horizontal scroller and all columns return |
| 360–760 | Table stops being a table — each row becomes a stacked labelled record; figures go 2-up; cards go 1-up |
| < 360 | Figures go 1-up |

Progressive column disclosure is ordered least-decisive-first, so what survives
at the narrowest desktop width is still enough to choose a lake: name, status,
concepts, products, open.

**Also handled**

- Sticky column headers under the topbar — and correctly re-anchored to `top:0`
  at the widths where the table becomes its own scroll container, which is the
  classic way this breaks.
- Focus rings on every interactive element; focus trap and `Escape` in the
  drawer; focus returned to the trigger on close.
- `aria-sort` on sortable headers, `aria-pressed` on the view toggle,
  `aria-current` on the active nav item, tri-state select-all checkbox.
- Keyboard: `Ctrl/⌘ K` and `/` focus the filter, `Escape` closes drawer → menu → mobile nav.
- `prefers-reduced-motion`, a print stylesheet, `text-overflow` on every
  user-supplied string, `—` for genuine zeros so an empty cell never reads as a
  loading cell.
- View and rail state persisted to `localStorage`.

---

## Mapping to the real code

The mock deliberately mirrors the existing vocabulary so the port is mechanical:

| Mock | Real |
|---|---|
| `.figures` / `.figure` | replaces `MetricStrip` + `StatTile` in `components/patterns.tsx` |
| `.ramp` | new component — no equivalent exists today |
| `.features` / `.feature` | replaces the `LakeCard` featured band |
| `.pgram` | replaces `ObjectMark` in `components/BrandMark.tsx` |
| `.actionband` | new component — no equivalent exists today |
| `--glaze-*` tokens | fold into `design/brand.css` alongside the flat `--bu-*` set |
| `assets/pict/`, `assets/img/` | already live at `src/design/assets/` — the mock only copies them |
| `.toolbar` | `FilterBar` + `SelectFilter` + `Segmented` |
| `table` / `.table-shell` | `MiniTable` |
| `.card` | `LakeCard` in `pages/lake/LakePortfolio.tsx` |
| `.rail` / `.topbar` | `Rail`, `RailNav`, `RailLink`, `TopBar` in `shell/AppShell.tsx` |
| token block in `styles.css` | folds into `design/brand.css` — the hexes already match |
| page head | `PageHero` — retired for this page, or reduced to a non-hero variant |

`LAKES[]` in `app.js` is shaped like the `/lakes` + `/products` payloads
(`concepts`, `edges`, `products`, `open`, `scope_path` → `key`, `updated`), so
the render functions translate one-to-one.

All five result states are built: ready, no-results, loading, error and first
run. What is still deliberately absent is anything that needs a server — real
pagination (the list is 14 rows), optimistic create, and toast confirmations.
Those belong in the React port, not in a static mock.
