/**
 * Screenshots of every area, for looking at a design change.
 *
 * `shots.mjs` photographs one product's tabs. This walks the whole navigation
 * so a change to the page grammar can be reviewed as a set rather than one
 * screen at a time.
 *
 *   node e2e/design-shots.mjs [outdir] [--only=dashboard,lakes]
 *
 * It refuses to report a shot it cannot prove is a loaded page: the harness has
 * previously photographed the sign-in screen and the loading skeleton and
 * reported both as passes, so every capture asserts (a) the hash is where we
 * asked for it, (b) "Signing in" is gone, (c) the DOM carries real text, and
 * (d) no page-level error surface is showing. A shot that fails any of those is
 * reported FAIL and the file is still written, so it can be looked at.
 */
import { chromium } from '@playwright/test'
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'

const UI = process.env.HELIX_UI ?? 'http://127.0.0.1:3200'
const args = process.argv.slice(2)
const OUT = resolve(args.find((a) => !a.startsWith('--')) ?? 'e2e/shots-design')
const only = (args.find((a) => a.startsWith('--only=')) ?? '').replace('--only=', '')
const wanted = only ? new Set(only.split(',').map((s) => s.trim())) : null

mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1600, height: 1100 } })

// ---- sign in once, in one page, and reuse the tab -------------------------
const page = await ctx.newPage()
const consoleErrors = []
page.on('console', (m) => {
  if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200))
})

await page.goto(`${UI}/#/signin`, { waitUntil: 'domcontentloaded', timeout: 60000 })
await page.waitForSelector('text=Maya Sharma', { timeout: 30000 })
await page.getByText('Maya Sharma', { exact: false }).first().click()
await page.waitForFunction(() => !location.hash.includes('signin'), { timeout: 45000 })
console.log('signed in as Maya Sharma (creator)')

// Discover a lake and a product so the deep routes are real ids, not guesses.
const base = process.env.HELIX_API ?? 'http://127.0.0.1:8100/helix/api/v1'
const ids = await page.evaluate(async (b) => {
  const tok = JSON.parse(localStorage.getItem('helix.session.v2') ?? '{}')?.token
  const h = tok ? { Authorization: `Bearer ${tok}` } : {}
  const j = async (p) => (await fetch(`${b}${p}`, { headers: h })).json()
  const lakes = await j('/lakes')
  // `/operations/products` returns a bare array; `/products` is not a route.
  const prods = await j('/operations/products')
  const list = Array.isArray(prods) ? prods : (prods.products ?? [])
  const best = (lakes.lakes ?? []).slice().sort((x, y) => (y.concepts ?? 0) - (x.concepts ?? 0))[0]
  // Prefer a product inside the richest lake, so the deep tabs have data.
  const inBest = list.find((p) => p.lake_id === best?.id)
  return { lake: best?.id ?? null, product: (inBest ?? list[0])?.id ?? null }
}, base)
console.log('lake:', ids.lake, ' product:', ids.product)

const SHOTS = [
  ['01-dashboard', '/dashboard'],
  ['02-work', '/work'],
  ['03-lakes', '/lakes'],
  ['04-operations', '/operations'],
  ['05-observability', '/observability'],
  ['06-catalogue', '/catalogue'],
  ['07-copilot', '/copilot'],
  ...(ids.lake
    ? [
        ['10-lake-overview', `/lakes/${ids.lake}`],
        ['11-lake-compose', `/lakes/${ids.lake}/compose`],
        ['12-lake-atlas-graph', `/lakes/${ids.lake}/atlas`, 'Graph'],
        ['12b-lake-repository', `/lakes/${ids.lake}/atlas`, 'Repository'],
        ['15-fabric-estate', `/lakes/${ids.lake}/fabric`],
        ['16-fabric-schema', `/lakes/${ids.lake}/fabric`, 'Schema'],
        ['16b-fabric-profile', `/lakes/${ids.lake}/fabric`, 'Profile'],
        ['16c-fabric-sample', `/lakes/${ids.lake}/fabric`, 'Profile', 'sample'],
        ['17-fabric-relationships', `/lakes/${ids.lake}/fabric`, 'Relationships'],
        ['18-fabric-lineage', `/lakes/${ids.lake}/fabric`, 'Lineage'],
        ['19-fabric-enrichment', `/lakes/${ids.lake}/fabric`, 'Enrichment'],
        ['13-lake-atlas', `/lakes/${ids.lake}/atlas`],
        ['14-lake-products', `/lakes/${ids.lake}/products`],
      ]
    : []),
  ...(ids.product
    ? [
        ['20-product-overview', `/products/${ids.product}`],
        ['26-product-fabric', `/products/${ids.product}/fabric`],
        ['27-product-compose', `/products/${ids.product}/compose`],
        ['21-product-ontology', `/products/${ids.product}/ontology`],
        ['22-product-methods', `/products/${ids.product}/methods`],
        ['23-product-atlas', `/products/${ids.product}/atlas`],
        ['24-product-atlas-graph', `/products/${ids.product}/atlas`, 'Graph'],
        ['25-product-metrics', `/products/${ids.product}/metrics`],
      ]
    : []),
]

const location = { hashOf: null }
const report = []
for (const entry of SHOTS) {
  const [name, path, lens, then] = entry
  if (wanted && ![...wanted].some((w) => name.includes(w) || path.includes(w))) continue
  const before = consoleErrors.length
  let verdict = 'OK'
  let why = ''
  try {
    // Two shots of the same route must not share state. A hash change to the
    // SAME hash does not remount, so a shot that clicked a lens left the next
    // one photographing that lens and reporting it as the default view — which
    // is a false negative on the surface it was meant to prove.
    const sameRoute = location.hashOf === path
    location.hashOf = path
    await page.goto(`${UI}/#${path}`, { waitUntil: 'domcontentloaded', timeout: 60000 })
    if (sameRoute) await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 })
    // The gate reads MAIN, not the whole body: the identity chip in the chrome
    // says "Signing in…" until `/me` settles, and testing the whole document
    // for that string made a fully-rendered page look like a login screen.
    await page.waitForFunction(
      (p) => {
        if (!location.hash.includes(p)) return false
        const main = document.querySelector('main') ?? document.body
        const text = (main.innerText || '').replace(/\s+/g, ' ').trim()
        if (/Signing in/i.test(text)) return false
        // Skeleton rows carry no text; a mounted page has plenty.
        return text.length > 400
      },
      path,
      { timeout: 40000 },
    )
    // Let charts finish their entry transition before the shutter.
    await page.waitForTimeout(14000)
    if (lens) {
      // Lens switchers are roving-tabindex radios, so click the label.
      await page.getByRole('radio', { name: lens, exact: true }).click({ timeout: 15000 })
      await page.waitForTimeout(11000)
      // The Profile lens is an explicit act, so the shot has to perform it.
      const run = page.getByRole('button', { name: /Profile this table/i }).first()
      if (await run.count()) {
        await run.click()
        await page
          .waitForFunction(
            () => !/Reading rows/i.test(document.body.innerText || ''),
            { timeout: 120000 },
          )
          .catch(() => {})
        await page.waitForTimeout(2500)
      }
      if (then === 'sample') {
        const tab = page.getByRole('radio', { name: /Sample rows/i }).first()
        if (await tab.count()) {
          await tab.click()
          await page.waitForTimeout(1500)
        }
      }
    }
    const state = await page.evaluate(() => {
      const main = document.querySelector('main') ?? document.body
      const body = (main.innerText || '').replace(/\s+/g, ' ').trim()
      return {
        chars: body.length,
        svgs: document.querySelectorAll('svg').length,
        denied: /Access denied|You do not have/i.test(body),
        crashed: /Something went wrong|Unexpected error/i.test(body),
        hash: location.hash,
      }
    })
    if (state.crashed) {
      verdict = 'FAIL'
      why = 'page rendered an error surface'
    } else if (state.denied) {
      verdict = 'DENIED'
      why = 'access denied for this principal'
    }
    await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true })
    const newErrors = consoleErrors.slice(before)
    report.push({ name, path, verdict, why, ...state, consoleErrors: newErrors })
    console.log(
      `${verdict.padEnd(6)} ${name.padEnd(22)} chars=${String(state.chars).padEnd(6)} svg=${String(state.svgs).padEnd(4)} ${newErrors.length ? `console:${newErrors.length}` : ''} ${why}`,
    )
  } catch (e) {
    await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true }).catch(() => {})
    report.push({ name, path, verdict: 'FAIL', why: e.message.slice(0, 160) })
    console.log(`FAIL   ${name.padEnd(22)} ${e.message.slice(0, 120)}`)
  }
}

writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 2))
console.log(`\n${report.filter((r) => r.verdict === 'OK').length}/${report.length} clean → ${OUT}`)
await browser.close()
