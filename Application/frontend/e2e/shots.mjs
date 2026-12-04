/**
 * Screenshots of the surfaces a change touched, so they can be looked at.
 *
 * The render smoke proves a page MOUNTS. It cannot tell you that a layer
 * switcher shows the wrong counts, that a table has an empty column, or that a
 * badge collides with a label — and those are exactly the faults a reviewer
 * catches in two seconds and a console-error check never will.
 *
 *   node e2e/shots.mjs <product-id> [outdir]
 *
 * Auth mirrors `render-smoke.mjs`: sign in ON EACH PAGE, because the dev token
 * does not survive into a fresh tab.
 */
import { chromium } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const UI = process.env.HELIX_UI ?? 'http://127.0.0.1:3200'
const PRODUCT = process.argv[2]
const OUT = resolve(process.argv[3] ?? 'e2e/shots')

if (!PRODUCT) {
  console.error('usage: node e2e/shots.mjs <product-id> [outdir]')
  process.exit(2)
}

const EXTRA = (process.env.HELIX_SHOT_PATHS ?? '')
  .split(',')
  .map((s) => s.trim())
  .filter(Boolean)
  .map((p, i) => [`extra-${i + 1}-${p.split('/').pop()}`, p])

const SHOTS = [
  ['type-registry', '/catalogue/types'],
  ['product-graph-business', `/products/${PRODUCT}/graph`],
  ['product-ontology', `/products/${PRODUCT}/ontology`],
  ['product-atlas', `/products/${PRODUCT}/atlas`],
  ['product-metrics', `/products/${PRODUCT}/metrics`],
  ...EXTRA,
]

mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } })

for (const [name, path] of SHOTS) {
  const page = await ctx.newPage()
  try {
    // `domcontentloaded`, not `networkidle`. The shell polls, so a page that is
    // perfectly usable may never go quiet for the 500ms networkidle wants —
    // which timed the harness out on pages the smoke run had just proved fine.
    await page.goto(`${UI}/#/signin`, { waitUntil: 'domcontentloaded', timeout: 60000 })
    await page.waitForSelector('text=Maya Sharma', { timeout: 30000 })
    await page.getByText('Maya Sharma', { exact: false }).first().click()
    await page.waitForFunction(() => !location.hash.includes('signin'), { timeout: 45000 })
    await page.goto(`${UI}/#${path}`, { waitUntil: 'domcontentloaded', timeout: 60000 })
    // Wait for CONTENT, not for a timer.
    //
    // A fixed `waitForTimeout` photographed the loading skeleton with "Signing
    // in…" still in the header and reported it as a successful shot — the same
    // class of false result as the smoke run that photographed the login
    // screen. A screenshot harness that cannot tell a loaded page from a
    // skeleton is worse than none, because it looks like evidence.
    await page
      .waitForFunction(
        () => {
          const body = document.body.innerText || ''
          if (/Signing in/i.test(body)) return false
          // Skeleton rows carry no text; a mounted page has plenty.
          return body.replace(/\s+/g, ' ').trim().length > 600
        },
        { timeout: 45000 },
      )
      .catch(() => console.log(`      (${name}: content never settled — shot may show a skeleton)`))
    await page.waitForTimeout(1800)
    await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true })
    console.log(`shot  ${name}`)
  } catch (e) {
    console.log(`FAIL  ${name}: ${e.message.slice(0, 120)}`)
  } finally {
    await page.close()
  }
}

await browser.close()
console.log(`\nwritten to ${OUT}`)
