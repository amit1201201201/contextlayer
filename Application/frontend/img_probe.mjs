/** Every <img> on the landing page: did it actually paint pixels? */
import { chromium } from '@playwright/test'

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1680, height: 940 } })
await page.goto('http://localhost:3000/', { waitUntil: 'domcontentloaded', timeout: 90000 })
await page
  .waitForFunction(() => (document.body.innerText || '').trim().length > 40, { timeout: 60000 })
  .catch(() => {})
// Force every lazy path: walk the page so all sections mount.
await page.evaluate(async () => {
  for (let y = 0; y < document.body.scrollHeight; y += 700) {
    window.scrollTo(0, y)
    await new Promise((r) => setTimeout(r, 120))
  }
})
await page.waitForTimeout(1200)

const imgs = await page.evaluate(() =>
  [...document.querySelectorAll('img')].map((i) => {
    // `naturalWidth > 0` is NOT proof of a picture: a corrupt file can decode
    // to valid dimensions and paint near-blank (pwc-com-banner-2.webp did
    // exactly that). So draw what the browser actually painted and measure
    // whether there is any image in it: near-uniform pixels = blank.
    let mean = -1
    let spread = -1
    try {
      const c = document.createElement('canvas')
      c.width = 32
      c.height = 32
      const ctx = c.getContext('2d')
      ctx.drawImage(i, 0, 0, 32, 32)
      const px = ctx.getImageData(0, 0, 32, 32).data
      let sum = 0
      const lum = []
      for (let k = 0; k < px.length; k += 4) {
        const l = 0.299 * px[k] + 0.587 * px[k + 1] + 0.114 * px[k + 2]
        lum.push(l)
        sum += l
      }
      mean = sum / lum.length
      spread = Math.sqrt(lum.reduce((a, l) => a + (l - mean) ** 2, 0) / lum.length)
    } catch {
      /* cross-origin or svg — dimension check still applies */
    }
    const decoded = i.complete && i.naturalWidth > 0
    const blank = spread >= 0 && spread < 6
    return {
      src: (i.currentSrc || i.getAttribute('src') || '').split('/').pop()?.slice(0, 60),
      ok: decoded && !blank,
      why: !decoded ? 'not decoded' : blank ? `BLANK (spread ${spread.toFixed(1)})` : '',
      natural: `${i.naturalWidth}x${i.naturalHeight}`,
      shown: `${Math.round(i.getBoundingClientRect().width)}x${Math.round(i.getBoundingClientRect().height)}`,
    }
  }),
)
let bad = 0
for (const i of imgs) {
  if (!i.ok) bad++
  console.log(
    `${i.ok ? 'ok  ' : 'FAIL'} ${String(i.src).padEnd(52)} natural=${i.natural} shown=${i.shown} ${i.why}`,
  )
}
await browser.close()
console.log(`\n${bad === 0 ? 'ALL IMAGES PAINT' : bad + ' image(s) broken'}`)
process.exit(bad ? 1 : 0)
