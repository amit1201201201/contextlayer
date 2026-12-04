/**
 * Landing sections acceptance — the two interactive VIM patterns.
 *
 * Not just "did it render": this CLICKS. A tab bar that paints but does not
 * switch, or a scenario bar whose selection never moves, would pass any static
 * check and still be broken for the first person who touches it.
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
await page.waitForTimeout(1500)
let bad = 0

// ---- Domain explorer: switch to the 4th tab and confirm the panel follows --
await page.evaluate(() => document.getElementById('capabilities')?.scrollIntoView())
await page.waitForTimeout(900)
const tabs = page.locator('[role="tab"]')
const tabCount = await tabs.count()
await tabs.nth(3).click()
await page.waitForTimeout(700)
const tabState = await page.evaluate(() => {
  const active = document.querySelector('[role="tab"][aria-selected="true"]')
  const panelTitle = document.querySelector('#capabilities h3')?.textContent ?? ''
  const underline = active?.querySelector('span')
  return {
    activeLabel: active?.textContent?.trim() ?? '',
    panelTitle,
    hasUnderline: underline ? getComputedStyle(underline).backgroundColor : 'none',
  }
})
// Either mark orange passes: #FD5108 (bu-orange) or #FF5100 (pwc-logo-bright,
// the shape orange every other decorative element on this page uses).
const tabsOk =
  tabCount === 8 &&
  tabState.activeLabel.includes('Human Governed') &&
  tabState.panelTitle.includes('Approved by a person') &&
  /(253,\s*81,\s*8|255,\s*81,\s*0)/.test(tabState.hasUnderline)
console.log(`domain tabs     : ${tabCount} tabs; 4th selected="${tabState.activeLabel}"`)
console.log(`  panel follows : ${tabState.panelTitle.slice(0, 44)}…`)
console.log(`  underline     : ${tabState.hasUnderline} ${tabsOk ? '(OK)' : '(WRONG)'}`)
if (!tabsOk) bad++
await page.screenshot({ path: 'ui-shots/vim-domains.png' })

// ---- Trust scenarios: select the 2nd bar, open the enforcement list --------
await page.evaluate(() => document.getElementById('trust')?.scrollIntoView())
await page.waitForTimeout(900)
const bars = page.locator('#trust [aria-pressed]')
const barCount = await bars.count()
await bars.nth(1).click()
await page.waitForTimeout(500)
const barState = await page.evaluate(() => {
  const sel = document.querySelector('#trust [aria-pressed="true"]')
  const detail = [...document.querySelectorAll('#trust h3')].map((h) => h.textContent).join(' ')
  return {
    selText: sel?.textContent?.slice(0, 40) ?? '',
    selBg: sel ? getComputedStyle(sel).backgroundColor : 'none',
    detail,
  }
})
await page.locator('#trust button', { hasText: 'How is it enforced?' }).click()
await page.waitForTimeout(500)
const enforcedCount = await page.locator('#trust ul li').count()
// brand-300 = #F9A973 -> rgb(249, 169, 115)
const barsOk =
  barCount === 4 &&
  barState.selText.includes('The ledger') &&
  /249,\s*169,\s*115/.test(barState.selBg) &&
  barState.detail.includes('Immutable') &&
  enforcedCount >= 3
console.log(`trust bars      : ${barCount} bars; selected="${barState.selText.trim()}"`)
console.log(`  selected fill : ${barState.selBg}`)
console.log(`  detail panel  : ${barState.detail.slice(0, 44)}…`)
console.log(`  enforcement   : ${enforcedCount} items after toggle`)
if (!barsOk) bad++
await page.screenshot({ path: 'ui-shots/vim-trust.png' })

console.log(`console errors  : ${errors.length ? errors.join(' | ') : 'none'}`)
if (errors.length) bad++
await browser.close()
console.log(`\n${bad === 0 ? 'INTERACTIVE SECTIONS VERIFIED' : bad + ' section(s) failing'}`)
process.exit(bad ? 1 : 0)
