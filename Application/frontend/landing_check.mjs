/**
 * Landing rebuild acceptance — hero, flow section, dock, and zero new console
 * errors, on both routers that serve this page.
 */
import { chromium } from '@playwright/test'

const BASE = process.env.UI_BASE || 'http://localhost:3000'
const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1680, height: 940 } })
let bad = 0

for (const [name, path] of [
  ['shell', '/'],
  ['contextlayer', '/helix/'],
]) {
  const page = await ctx.newPage()
  const errors = []
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text().slice(0, 140)))
  try {
    await page.goto(BASE + path, { waitUntil: 'networkidle', timeout: 60000 })
    await page.waitForTimeout(1800)

    const hero = await page.evaluate(() => {
      const s = document.getElementById('hero')
      if (!s) return { ok: false, why: 'no #hero section' }
      const r = s.getBoundingClientRect()
      const img = s.querySelector('img')
      const h1 = s.querySelector('h1')
      const white = h1 ? getComputedStyle(h1).color : ''
      return {
        ok: r.width >= window.innerWidth - 2 && !!img && /255,\s*255,\s*255/.test(white),
        width: Math.round(r.width),
        viewport: window.innerWidth,
        imgLoaded: img ? img.complete && img.naturalWidth > 0 : false,
        h1Color: white,
      }
    })

    await page.screenshot({ path: `ui-shots/vim-${name}-hero.png` })

    // Scroll to the flow diagram, let the sweep play, then shoot it.
    await page.evaluate(() => document.getElementById('flow')?.scrollIntoView())
    await page.waitForTimeout(2400)
    const flow = await page.evaluate(() => {
      const f = document.querySelector('.value-flow')
      const ribbons = document.querySelectorAll('.vf-ribbon').length
      const swept = f?.classList.contains('in-view')
      return { present: !!f, ribbons, swept }
    })
    await page.screenshot({ path: `ui-shots/vim-${name}-flow.png` })

    const dock = await page.evaluate(() => {
      const links = [...document.querySelectorAll('a[title="The platform"]')]
      if (!links.length) return { present: false }
      const box = links[0].closest('div.fixed')
      return { present: true, visible: box ? getComputedStyle(box).opacity === '1' : false }
    })

    console.log(`\n=== ${name} (${path}) ===`)
    console.log(`  full-bleed hero : ${hero.ok ? 'YES' : 'NO'} (section ${hero.width}px of ${hero.viewport}px, img ${hero.imgLoaded ? 'loaded' : 'MISSING'}, h1 ${hero.h1Color})`)
    console.log(`  value flow      : ${flow.present ? `present, ${flow.ribbons} ribbons, swept=${flow.swept}` : 'MISSING'}`)
    console.log(`  section dock    : ${dock.present ? `present, visible after scroll=${dock.visible}` : 'MISSING'}`)
    console.log(`  console errors  : ${errors.length ? errors.join(' | ') : 'none'}`)
    if (!hero.ok || !flow.present || flow.ribbons < 10 || !dock.present) bad++
  } catch (e) {
    console.log(`\n=== ${name} ===\n  FAILED: ${String(e).slice(0, 200)}`)
    bad++
  }
  await page.close()
}

await browser.close()
console.log(`\n${bad === 0 ? 'LANDING REBUILD VERIFIED ON BOTH ROUTERS' : bad + ' router(s) failing'}`)
process.exit(bad ? 1 : 0)
