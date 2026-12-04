/**
 * ValueFlow dynamics acceptance — the diagram must MOVE.
 *
 * Static checks cannot see the difference between the old picture and the new
 * machine, so this one watches: reads the active plane, waits, and asserts it
 * advanced by itself; clicks a block and asserts the selection obeyed and the
 * hint pill retired.
 */
import { chromium } from '@playwright/test'

const BASE = process.env.UI_BASE || 'http://localhost:3000'
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1680, height: 940 } })
const errors = []
page.on('console', (m) => m.type() === 'error' && errors.push(m.text().slice(0, 120)))

await page.goto(BASE + '/', { waitUntil: 'domcontentloaded', timeout: 90000 })
await page
  .waitForFunction(() => (document.body.innerText || '').trim().length > 40, { timeout: 60000 })
  .catch(() => {})
await page.evaluate(() => document.getElementById('flow')?.scrollIntoView({ block: 'center' }))
await page.waitForTimeout(1200)
let bad = 0

const readActive = () =>
  page.evaluate(() => {
    const blocks = [...document.querySelectorAll('.value-flow svg [role="button"] rect')]
    const live = blocks.findIndex((r) => getComputedStyle(r).fill.includes('253, 81, 8'))
    const name = document.querySelector('.value-flow .text-pwc-logo-bright')?.textContent?.trim()
    const orangeRibbons = [...document.querySelectorAll('.vf-ribbon')].filter((p) =>
      getComputedStyle(p).fill.includes('253, 81, 8'),
    ).length
    const darkSources = [...document.querySelectorAll('.value-flow svg text')].filter(
      (t) => getComputedStyle(t).fill === 'rgb(0, 0, 0)' && t.getAttribute('text-anchor') === 'end',
    ).length
    return { live, name, orangeRibbons, darkSources }
  })

const a = await readActive()
console.log(`t=0     active block #${a.live} "${a.name}" — ${a.orangeRibbons} live ribbons, ${a.darkSources} sources awake`)
await page.screenshot({ path: 'ui-shots/vim-flow-live-1.png' })

await page.waitForTimeout(3600)
const b = await readActive()
console.log(`t=3.6s  active block #${b.live} "${b.name}"`)
const autoAdvanced = b.live !== a.live && b.name !== a.name
console.log(`  auto-advance  : ${autoAdvanced ? 'YES' : 'NO — static'}`)
if (!autoAdvanced) bad++

// Click block 0 and confirm the machine obeys and pauses.
await page.locator('.value-flow svg [role="button"]').first().click()
await page.waitForTimeout(600)
const c = await readActive()
const pillGone = await page.evaluate(() => {
  // The pill is the element that CARRIES pointer-events-none — querying any
  // div containing the text finds the outer wrapper first, whose opacity
  // never changes. Select the pill itself.
  const pill = [...document.querySelectorAll('.value-flow .pointer-events-none')].find((d) =>
    d.textContent?.includes('Select a plane'),
  )
  return pill ? getComputedStyle(pill).opacity === '0' : false
})
console.log(`click#0 active block #${c.live} "${c.name}" — pill hidden: ${pillGone}`)
if (c.live !== 0 || !pillGone) bad++

await page.waitForTimeout(3600)
const d = await readActive()
console.log(`t=+3.6s after click: still #${d.live} (paused: ${d.live === 0 ? 'YES' : 'NO — walk ignored the pause'})`)
if (d.live !== 0) bad++

await page.screenshot({ path: 'ui-shots/vim-flow-live-2.png' })
console.log(`console errors : ${errors.length ? errors.join(' | ') : 'none'}`)
if (errors.length) bad++

await browser.close()
console.log(`\n${bad === 0 ? 'VALUE FLOW IS ALIVE' : bad + ' behaviour(s) failing'}`)
process.exit(bad ? 1 : 0)
