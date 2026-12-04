/**
 * Auth pages acceptance — the VIM brand panel, and the reveal actually firing.
 *
 * The reveal check exists because these pages once carried `.reveal` blocks
 * with no `useReveal()` call — everything was styled perfectly and rendered at
 * opacity 0 forever. Only a computed-style read catches that class of bug.
 */
import { chromium } from '@playwright/test'

const BASE = process.env.UI_BASE || 'http://localhost:3000'
const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1680, height: 940 } })
let bad = 0

// The shell is a HashRouter — the routes live behind `/#/`. Bare `/signin`
// falls into the `path="*"` catch-all and redirects to the Landing page,
// which is exactly what this check's first run proved by accident.
for (const [name, path, headline] of [
  ['signin', '/#/signin', 'Sign in'],
  ['signup', '/#/signup', 'Create an account'],
]) {
  const page = await ctx.newPage()
  const errors = []
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text().slice(0, 120)))
  try {
    await page.goto(BASE + path, { waitUntil: 'networkidle', timeout: 60000 })
    await page.waitForTimeout(1800)

    const r = await page.evaluate((headline) => {
      const h1 = [...document.querySelectorAll('h1')].find((h) => h.textContent?.includes(headline))
      const opener = h1?.closest('.reveal')
      const openerVisible = opener ? getComputedStyle(opener).opacity === '1' : false

      // The brand panel: carries the orange-corridor portrait (pwcimg3) — a
      // DIFFERENT frame from the landing hero, by request, so the two pages
      // stop reading as one screenshot reused.
      const panelImg = [...document.querySelectorAll('img')].find((i) =>
        i.currentSrc.includes('pwcimg3'),
      )
      const h2 = [...document.querySelectorAll('h2')].find((h) =>
        h.textContent?.includes('One platform'),
      )
      const h2White = h2 ? getComputedStyle(h2).color === 'rgb(255, 255, 255)' : false
      const h2Visible = h2 ? getComputedStyle(h2.closest('.reveal') ?? h2).opacity === '1' : false
      // Vite inlines the 1.3KB svg as a data: URI, so a filename substring
      // finds nothing. The mark's intrinsic box (72×55) identifies it instead.
      const whiteLogo = [...document.querySelectorAll('img')].some(
        (i) => i.naturalWidth === 72 && i.naturalHeight === 55 && i.complete,
      )
      const form = !!document.querySelector('form')

      return {
        openerVisible,
        panelImg: !!panelImg && panelImg.complete && panelImg.naturalWidth > 0,
        h2White,
        h2Visible,
        whiteLogo,
        form,
      }
    }, headline)

    console.log(`\n=== ${name} (${path}) ===`)
    console.log(`  opener visible  : ${r.openerVisible ? 'YES' : 'NO — reveal never fired'}`)
    console.log(`  VIM panel image : ${r.panelImg ? 'loaded' : 'MISSING'}`)
    console.log(`  white Charter h2: ${r.h2White && r.h2Visible ? 'YES' : `color=${r.h2White} visible=${r.h2Visible}`}`)
    console.log(`  white PwC mark  : ${r.whiteLogo ? 'YES' : 'MISSING'}`)
    console.log(`  form present    : ${r.form ? 'YES' : 'MISSING'}`)
    console.log(`  console errors  : ${errors.length ? errors.join(' | ') : 'none'}`)
    if (!r.openerVisible || !r.panelImg || !r.h2White || !r.h2Visible || !r.form) bad++

    await page.screenshot({ path: `ui-shots/vim-${name}.png` })
  } catch (e) {
    console.log(`\n=== ${name} ===\n  FAILED: ${String(e).slice(0, 180)}`)
    bad++
  }
  await page.close()
}

await browser.close()
console.log(`\n${bad === 0 ? 'AUTH PAGES VERIFIED' : bad + ' page(s) failing'}`)
process.exit(bad ? 1 : 0)
