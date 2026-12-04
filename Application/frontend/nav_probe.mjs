/** Masthead measurements vs the reference (pwc.com 2026): links ~17-18px
 *  regular #000, bar ~86-90px, mark ~34-38px. Read from the DOM, not the CSS. */
import { chromium } from '@playwright/test'

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1920, height: 940 } })
await page.goto('http://localhost:3000/', { waitUntil: 'domcontentloaded', timeout: 90000 })
// First hit after an edit makes vite recompile the entry — wait for real text,
// not for network idle, which fires while the module graph is still building.
await page
  .waitForFunction(() => (document.body.innerText || '').trim().length > 40, { timeout: 60000 })
  .catch(() => {})
await page.waitForTimeout(1500)

const m = await page.evaluate(() => {
  const link = [...document.querySelectorAll('nav a')].find((a) => a.textContent?.trim() === 'Platform')
  const cs = link ? getComputedStyle(link) : null
  const header = document.querySelector('header')
  const logo = document.querySelector('header img')
  const crumb = [...document.querySelectorAll('a')].find((a) => a.textContent?.includes('PwC Products'))
  return {
    navFont: cs ? `${cs.fontSize} / weight ${cs.fontWeight} / ${cs.color}` : 'NO LINK',
    navFamily: cs ? cs.fontFamily.split(',')[0] : '',
    headerH: header ? Math.round(header.getBoundingClientRect().height) : 0,
    logoH: logo ? Math.round(logo.getBoundingClientRect().height) : 0,
    crumb: crumb ? `${getComputedStyle(crumb).fontSize} / ${getComputedStyle(crumb).color}` : 'NONE',
  }
})
console.log(`nav link    : ${m.navFont}`)
console.log(`nav family  : ${m.navFamily}`)
console.log(`header      : ${m.headerH}px   logo: ${m.logoH}px`)
console.log(`breadcrumb  : ${m.crumb}`)
await page.screenshot({ path: 'ui-shots/vim-masthead.png', clip: { x: 0, y: 0, width: 1920, height: 240 } })
await browser.close()

const ok =
  m.navFont.includes('17px') &&
  m.navFont.includes('weight 400') &&
  m.navFont.includes('rgb(0, 0, 0)') &&
  m.headerH >= 84 &&
  m.logoH >= 32
console.log(ok ? '\nMASTHEAD MATCHES REFERENCE METRICS' : '\nMASTHEAD STILL OFF')
process.exit(ok ? 0 : 1)
