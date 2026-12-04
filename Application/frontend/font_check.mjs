/**
 * Design-system acceptance check — typography, brand tokens, motion primitives.
 *
 * Everything here is asked of the RENDERED document rather than of the source,
 * because every one of these can be perfectly correct in CSS and still not
 * reach the screen: an undefined custom property silently invalidates the whole
 * declaration, a later `body` rule overrides a token, and a class that Tailwind
 * tree-shook is simply absent. Source greps cannot see any of that.
 */
import { chromium } from '@playwright/test'

const BASE = process.env.UI_BASE || 'http://localhost:3000'
const PAGES = [
  ['shell', '/'],
  ['agentfabric', '/agent/'],
  ['contextlayer', '/helix/'],
]

// token -> expected computed value
const TOKENS = {
  '--bu-orange': '#fd5108',
  '--bu-orange700': '#c52b09',
  '--bu-grey50': '#f5f7f8',
  '--bu-grey200': '#dfe3e6',
  '--brand-mark': '#fd5108',
  '--brand-ink': '#c52b09',
}

const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } })
let bad = 0

for (const [name, path] of PAGES) {
  const page = await ctx.newPage()
  try {
    await page.goto(BASE + path, { waitUntil: 'domcontentloaded', timeout: 60000 })
    await page
      .waitForFunction(() => (document.body.innerText || '').trim().length > 40, { timeout: 45000 })
      .catch(() => {})
    await page.waitForTimeout(2500)

    const info = await page.evaluate(async (TOKENS) => {
      await document.fonts.ready
      const cs = getComputedStyle(document.documentElement)
      const tokens = {}
      for (const k of Object.keys(TOKENS)) tokens[k] = cs.getPropertyValue(k).trim()

      // Does a motion primitive actually exist in the compiled stylesheet?
      const probe = document.createElement('div')
      probe.className = 'brand-rule'
      document.body.appendChild(probe)
      const hasRule = getComputedStyle(probe).backgroundColor
      probe.remove()

      const probe2 = document.createElement('div')
      probe2.className = 'reveal-stagger'
      probe2.innerHTML = '<i></i><i></i>'
      document.body.appendChild(probe2)
      const staggerOpacity = getComputedStyle(probe2.children[0]).opacity
      probe2.remove()

      return {
        bodyFF: cs.getPropertyValue('--font-sans').trim() ? getComputedStyle(document.body).fontFamily : '(no token)',
        tokens,
        hasRule,
        staggerOpacity,
        charter: document.fonts.check('16px "PwC ITC Charter"'),
        helv: document.fonts.check('16px "PwC Helvetica Neue"'),
      }
    }, TOKENS)

    const usesPwc = /PwC Helvetica Neue/i.test(info.bodyFF)
    const tokenMisses = Object.entries(TOKENS).filter(
      ([k, v]) => info.tokens[k].toLowerCase() !== v.toLowerCase(),
    )
    // brand-rule paints in the mark orange -> rgb(253, 81, 8)
    const ruleOk = /253,\s*81,\s*8/.test(info.hasRule)
    const staggerOk = info.staggerOpacity === '0'

    console.log(`\n=== ${name} (${path}) ===`)
    console.log(`  PwC typeface     : ${usesPwc ? 'YES' : 'NO'}   Charter:${info.charter} Helvetica:${info.helv}`)
    console.log(`  brand tokens     : ${tokenMisses.length === 0 ? 'all 6 exact' : 'MISS ' + tokenMisses.map(([k]) => k).join(', ')}`)
    console.log(`  .brand-rule      : ${ruleOk ? 'compiled (mark orange)' : 'MISSING -> ' + info.hasRule}`)
    console.log(`  .reveal-stagger  : ${staggerOk ? 'compiled (starts hidden)' : 'MISSING -> opacity ' + info.staggerOpacity}`)

    if (!usesPwc || tokenMisses.length || !ruleOk || !staggerOk) bad++
    await page.screenshot({ path: `ui-shots/pwc-${name}.png`, fullPage: false })
  } catch (e) {
    console.log(`\n=== ${name} (${path}) ===\n  FAILED: ${String(e).slice(0, 160)}`)
    bad++
  }
  await page.close()
}

await browser.close()
console.log(`\n${bad === 0 ? 'DESIGN SYSTEM LIVE ON ALL THREE APPS' : bad + ' app(s) incomplete'}`)
process.exit(bad === 0 ? 0 : 1)
