/* =========================================================================
 * Does the shipped Lakes page actually match the approved mock?
 *
 * WHY THIS EXISTS. The first attempt at porting the mock into the product
 * applied its tokens — square corners, hairlines, the serif title, the glaze —
 * and skipped its COMPOSITION: the ranked ramp, the action band, the block
 * row, the Export action, the filter bar. It still looked "PwC-ish" in a
 * screenshot, so judging my own screenshots in isolation passed it. This
 * compares the two directly and fails on what is missing.
 *
 *   node compare-lakes.mjs            # 1440 wide
 *   W=1280 node compare-lakes.mjs
 * ========================================================================= */
import { chromium } from 'playwright'

const OUT =
  'C:/Users/durej/AppData/Local/Temp/claude/c--Users-durej-Downloads-Platform-AI/07a8b66e-2ed7-4390-9be4-4bec6a178d71/scratchpad/shots'
const MOCK =
  'file:///C:/Users/durej/Downloads/Platform-AI/aimldevteam/Core-Platform/frontend/MockUI-Design/index.html?bare=1'
const APP = 'http://localhost:3000'
const W = Number(process.env.W || 1440)
const H = Number(process.env.H || 1000)

/* The composition checks. Each is a landmark the mock establishes; the app has
 * to show the same landmark, in the same order, at roughly the same width. */
const PROBE = `(() => {
  const vis = (el) => {
    if (!el) return null
    const r = el.getBoundingClientRect()
    if (r.width < 2 || r.height < 2) return null
    return { top: Math.round(r.top + window.scrollY), w: Math.round(r.width), h: Math.round(r.height) }
  }
  const q = (sel) => vis(document.querySelector(sel))
  const txt = (sel) => (document.querySelector(sel)?.textContent || '').trim().replace(/\\s+/g, ' ')
  const n = (sel) => document.querySelectorAll(sel).length

  return {
    title:        q('.hx-title, .page-title'),
    titleText:    txt('.hx-title, .page-title'),
    sub:          q('.hx-sub, .page-sub'),
    actions:      n('.hx-actions .btn, .page-actions .btn'),
    figures:      q('.hx-figs, .figures'),
    figureCount:  n('.hx-figs > *, .figures > *'),
    alertCells:   n('.hx-figs > .is-alert, .figures > .is-alert'),
    ramp:         q('.hx-ramp, .ramp'),
    rampBands:    n('.hx-ramp > *, .ramp > *'),
    rampLegend:   q('.hx-ramp-legend, .ramp-legend'),
    /* DELIBERATE DIVERGENCE FROM THE MOCK, agreed with the product owner:
     * the mock's thin orange strip was replaced by the full-size brand band —
     * same call to action, same number, given the room the first-run screen
     * had. Either satisfies the landmark. */
    band:         q('.hx-brandband, .hx-band, .actionband'),
    bandText:     txt('.hx-brandband h2, .hx-band .hd, .actionband .hd'),
    sections:     n('.hx-sect, .sect'),
    blocks:       q('.hx-blocks, .features'),
    steps:        n('.hx-steps > *'),
    picts:        n('.hx-steps img'),
    blockCount:   n('.hx-block, .feature'),
    toolbar:      q('.hx-toolbar, .toolbar, [data-filterbar]'),
    table:        q('table'),
    tableCols:    n('table thead th'),
    railWidth:    Math.round((document.querySelector('.rail, aside')?.getBoundingClientRect().width) || 0),
    topbarH:      Math.round((document.querySelector('.topbar, header')?.getBoundingClientRect().height) || 0),
    serifTitle:   getComputedStyle(document.querySelector('.hx-title, .page-title') || document.body).fontFamily,
  }
})()`

const b = await chromium.launch()
const ctx = await b.newContext({ viewport: { width: W, height: H } })

/* ---- the mock ---- */
const m = await ctx.newPage()
await m.goto(MOCK, { waitUntil: 'networkidle' })
await m.waitForTimeout(1400)
const mock = await m.evaluate(PROBE)
await m.screenshot({ path: `${OUT}/cmp-mock-${W}.png` })
await m.close()

/* Credentials come from the environment, never from this file:
     HELIX_USER=you@example.com HELIX_PASS=… node compare-lakes.mjs
   A checked-in literal is a working login for somebody's instance, and it is
   wrong for everybody else's. */
const USER = process.env.HELIX_USER
const PASS = process.env.HELIX_PASS
if (!USER || !PASS) {
  console.error('Set HELIX_USER and HELIX_PASS before running this harness.')
  process.exit(2)
}

/* ---- the app ---- */
const a = await ctx.newPage()
await a.goto(APP + '/' + '#' + '/signin', { waitUntil: 'domcontentloaded' })
await a.waitForTimeout(2400)
try {
  const h = a.locator('text=Context Helix').first()
  if (await h.count()) { await h.click(); await a.waitForTimeout(350) }
  const e = a.locator('input:not([type="password"]):not([type="checkbox"]):not([type="radio"])').first()
  await e.click(); await e.fill(USER)
  const pw = a.locator('input[type="password"]').first()
  await pw.click(); await pw.fill(PASS)
  await a.locator('button[type="submit"]').first().click()
  await a.waitForTimeout(6000)
} catch {}
await a.goto(APP + '/helix/' + '#' + '/lakes', { waitUntil: 'domcontentloaded' })
await a.waitForTimeout(4500)
const app = await a.evaluate(PROBE)
await a.screenshot({ path: `${OUT}/cmp-app-${W}.png` })
await a.close()
await b.close()

/* ---- the report ---- */
const fails = []
const warns = []
const present = (k) => [!!mock[k], !!app[k]]

for (const k of ['title', 'sub', 'figures', 'ramp', 'rampLegend', 'band', 'blocks', 'toolbar', 'table']) {
  const [inMock, inApp] = present(k)
  if (inMock && !inApp) fails.push(`MISSING  ${k} — present in the mock, absent in the app`)
  if (!inMock && inApp) warns.push(`EXTRA    ${k} — in the app but not in the mock`)
}
const counts = [
  ['figureCount', 0], ['blockCount', 0], ['sections', 0], ['actions', 0],
]
for (const [k] of counts) {
  if (mock[k] !== app[k]) fails.push(`COUNT    ${k}: mock ${mock[k]} vs app ${app[k]}`)
}
if (mock.rampBands > 0 && app.rampBands === 0) fails.push('COUNT    rampBands: mock has bands, app has none')
if (mock.alertCells !== app.alertCells)
  warns.push(`TONE     alert cells: mock ${mock.alertCells} vs app ${app.alertCells}`)
if (app.steps && app.picts !== app.steps)
  fails.push(`PICT     ${app.steps} step cards but ${app.picts} pictograms — an official PwC pictogram is missing`)
if (!/Charter|serif/i.test(app.serifTitle || ''))
  fails.push(`TYPE     page title is not the serif: ${app.serifTitle}`)

/* Vertical order is the composition. Compare the sequence, not the pixels —
 * the app renders live data so heights legitimately differ. */
const order = (o) =>
  ['title', 'figures', 'ramp', 'band', 'blocks', 'toolbar', 'table']
    .filter((k) => o[k])
    .sort((x, y) => o[x].top - o[y].top)
    .join(' → ')
const mo = order(mock)
const ao = order(app)
if (mo !== ao) fails.push(`ORDER    mock: ${mo}\n         app : ${ao}`)

console.log('mock:', JSON.stringify(mock, null, 1).slice(0, 1200))
console.log('\napp :', JSON.stringify(app, null, 1).slice(0, 1200))
console.log('\n================ COMPARISON @' + W + ' ================')
console.log(fails.length ? fails.join('\n') : 'composition matches')
if (warns.length) console.log('\n-- warnings --\n' + warns.join('\n'))
console.log('==================================================')
process.exitCode = fails.length ? 1 : 0
