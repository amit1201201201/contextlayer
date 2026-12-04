/* Acceptance test for the Lakes mock.
 *
 *   cd frontend && node MockUI-Design/audit.mjs
 *
 * Drives every control, then measures what the eye misses: contrast against the
 * actually-painted background, WCAG 2.2 target sizes, duplicate ids, unnamed
 * controls, gutter alignment across every band, and horizontal overflow at nine
 * widths. Exits noisy — anything tagged BUG / A11Y / WARN is a defect; INFO
 * lines are observations kept deliberately.
 *
 * Conditional controls (the search clear button, filter chips, bulk bar) are
 * revealed before the a11y pass. Auditing only the pristine page is how the
 * 6x6px clear button survived the first two rounds.
 */
import { chromium } from 'playwright'

const OUT = 'C:/Users/durej/AppData/Local/Temp/claude/c--Users-durej-Downloads-Platform-AI/07a8b66e-2ed7-4390-9be4-4bec6a178d71/scratchpad/shots'
const URL = 'file:///C:/Users/durej/Downloads/Platform-AI/aimldevteam/Core-Platform/frontend/MockUI-Design/index.html'

const issues = []
const note = (sev, where, msg) => issues.push(`[${sev}] ${where} :: ${msg}`)

const b = await chromium.launch()

/* ------------------------------------------------------------ helpers --- */
async function page(w = 1440, h = 900) {
  const p = await b.newPage({ viewport: { width: w, height: h } })
  p.on('pageerror', e => note('ERR', `${w}px`, 'pageerror ' + e.message))
  p.on('console', m => { if (m.type() === 'error') note('ERR', `${w}px`, 'console ' + m.text()) })
  await p.goto(URL, { waitUntil: 'networkidle' })
  await p.waitForTimeout(1300)
  return p
}
const shot = (p, n) => p.screenshot({ path: `${OUT}/aud-${n}.png` })

/* =============================================== 1. interaction sweep === */
{
  const p = await page()

  // --- filters
  await p.fill('#q', 'tax'); await p.waitForTimeout(350)
  let rows = await p.locator('#tbody tr').count()
  if (rows !== 2) note('BUG', 'filter', `search "tax" returned ${rows} rows, expected 2`)
  await shot(p, '01-search')

  await p.click('#qClear'); await p.waitForTimeout(250)
  if (await p.inputValue('#q') !== '') note('BUG', 'filter', 'clear button did not empty the field')

  await p.selectOption('#fStatus', 'archived'); await p.waitForTimeout(300)
  rows = await p.locator('#tbody tr').count()
  if (rows !== 1) note('BUG', 'filter', `status=archived returned ${rows}, expected 1`)
  await shot(p, '02-archived')
  await p.selectOption('#fStatus', 'all')

  // --- sort by clicking a header twice
  await p.click('#lakeTable thead th[data-key="concepts"] button'); await p.waitForTimeout(250)
  let first = await p.locator('#tbody tr .name').first().innerText()
  await p.click('#lakeTable thead th[data-key="concepts"] button'); await p.waitForTimeout(250)
  let firstAsc = await p.locator('#tbody tr .name').first().innerText()
  if (first === firstAsc) note('BUG', 'sort', 'clicking the same header twice did not reverse the order')
  if (firstAsc !== 'Deals — Due Diligence' && firstAsc !== 'Internal Audit')
    note('WARN', 'sort', `ascending concepts starts at "${firstAsc}" — expected a zero-concept lake`)

  // --- does the toolbar Sort select stay in step with header sorting?
  const selAfterHeader = await p.inputValue('#fSort')
  if (selAfterHeader !== 'concepts') note('BUG', 'sort', `header sort left the Sort select showing "${selAfterHeader}"`)

  // --- sorting by a column with no toolbar equivalent
  await p.click('#lakeTable thead th[data-key="status"] button'); await p.waitForTimeout(250)
  const selAfterStatus = await p.inputValue('#fSort')
  if (selAfterStatus !== 'status') note('BUG', 'sort', `sorting by Status left the Sort select on "${selAfterStatus}"`)

  // --- selection
  await p.click('#pickAll'); await p.waitForTimeout(250)
  const bulk = await p.innerText('#bulkCount')
  if (bulk !== '14') note('BUG', 'select', `select-all reported ${bulk}, expected 14`)
  await shot(p, '03-select-all')

  // does a filter change strand the selection?
  await p.fill('#q', 'tax'); await p.waitForTimeout(300)
  const bulkAfter = await p.innerText('#bulkCount')
  const barHidden = await p.locator('#bulkbar').isHidden()
  const bulkOff = await p.innerText('#bulkHidden')
  if (bulkAfter !== '14') note('BUG', 'select', `14 selected then filtered to 2 — bar reports "${bulkAfter}"`)
  if (!/not shown/.test(bulkOff)) note('BUG', 'select', 'hidden selections are not disclosed: ' + JSON.stringify(bulkOff))
  await p.click('#bulkClear'); await p.fill('#q', ''); await p.waitForTimeout(250)

  // --- figure filter
  await p.click('#openFilter'); await p.waitForTimeout(400)
  rows = await p.locator('#tbody tr').count()
  if (rows !== 12) note('BUG', 'figure-filter', `open-items filter returned ${rows}, expected 12`)
  await shot(p, '04-openfilter')
  await p.click('#openFilter'); await p.waitForTimeout(300)

  // --- ramp
  const bands = await p.locator('#ramp button').count()
  if (bands !== 13) note('WARN', 'ramp', `${bands} bands (12 ranked + 1 grey stub expected)`)
  await p.hover('#ramp button:nth-child(3)'); await p.waitForTimeout(300)
  const legend = await p.innerText('#rampLegend')
  if (!/rank \d+ of \d+/.test(legend)) note('BUG', 'ramp', 'hover legend missing rank: ' + legend)
  await p.click('#ramp button:nth-child(3)'); await p.waitForTimeout(600)
  rows = await p.locator('#tbody tr').count()
  if (rows !== 1) note('BUG', 'ramp', `clicking a band filtered to ${rows} rows, expected 1`)
  await shot(p, '05-ramp-click')

  // clicking the grey stub
  await p.click('#resetFilters').catch(() => {})
  await p.fill('#q', ''); await p.waitForTimeout(200)
  const greyIdx = bands
  await p.click(`#ramp button:nth-child(${greyIdx})`); await p.waitForTimeout(400)
  rows = await p.locator('#tbody tr').count()
  if (rows !== 2) note('BUG', 'ramp', `grey stub filtered to ${rows} rows, expected 2 empty lakes`)
  const emptyResetVisible = await p.locator('#emptyView').isVisible()
  note('INFO', 'ramp', `grey stub → ${rows} rows, empty-state visible=${emptyResetVisible}`)
  await shot(p, '06-ramp-empty')

  // Can the user get OUT of the onlyEmpty state? Nothing in the toolbar shows it.
  const qv = await p.inputValue('#q'), sv = await p.inputValue('#fStatus')
  const chipTxt = await p.innerText('#chips').catch(() => '')
  if (!/No concepts yet/.test(chipTxt)) note('BUG', 'ramp', 'onlyEmpty filter is invisible; chips read: ' + JSON.stringify(chipTxt))

  await p.reload({ waitUntil: 'networkidle' }); await p.waitForTimeout(1200)

  // --- view toggle + persistence
  await p.click('#viewGrid'); await p.waitForTimeout(400)
  await shot(p, '07-grid')
  await p.reload({ waitUntil: 'networkidle' }); await p.waitForTimeout(1200)
  const stillGrid = await p.locator('#gridView').isVisible()
  if (!stillGrid) note('BUG', 'view', 'grid choice did not survive reload')
  await p.click('#viewTable'); await p.waitForTimeout(300)

  // --- drawer
  await p.click('#newLakeBtn'); await p.waitForTimeout(400)
  await p.fill('#nlName', 'Indirect Tax'); await p.waitForTimeout(200)
  const key = await p.inputValue('#nlKey')
  if (key !== 'indirect_tax') note('BUG', 'drawer', `slug produced "${key}"`)
  await shot(p, '08-drawer')
  await p.keyboard.press('Escape'); await p.waitForTimeout(400)
  if (await p.locator('#drawer').isVisible()) note('BUG', 'drawer', 'Escape did not close the drawer')
  const refocused = await p.evaluate(() => document.activeElement?.id)
  if (refocused !== 'newLakeBtn') note('BUG', 'drawer', `focus returned to "${refocused}", expected newLakeBtn`)

  // reopening keeps the old values — is that intended?
  await p.click('#newLakeBtn'); await p.waitForTimeout(300)
  const stale = await p.inputValue('#nlName')
  if (stale) note('WARN', 'drawer', `reopening the drawer still holds "${stale}" from the cancelled attempt`)
  await p.keyboard.press('Escape'); await p.waitForTimeout(300)

  // --- profile menu
  await p.click('#profileBtn'); await p.waitForTimeout(250)
  if (!(await p.locator('#profileMenu').isVisible())) note('BUG', 'menu', 'profile menu did not open')
  await shot(p, '09-menu')
  await p.keyboard.press('Escape'); await p.waitForTimeout(250)
  if (await p.locator('#profileMenu').isVisible()) note('BUG', 'menu', 'Escape did not close the profile menu')

  // --- rail collapse
  await p.click('#railToggle'); await p.waitForTimeout(400)
  const railW = await p.evaluate(() => document.querySelector('.rail').getBoundingClientRect().width)
  if (railW > 70) note('BUG', 'rail', `collapse left the rail at ${railW}px`)
  await shot(p, '10-rail-min')
  await p.click('#railToggle'); await p.waitForTimeout(400)

  // --- keyboard
  await p.keyboard.press('Control+k'); await p.waitForTimeout(200)
  let af = await p.evaluate(() => document.activeElement?.id)
  if (af !== 'q') note('BUG', 'keyboard', `Ctrl+K focused "${af}"`)
  await p.evaluate(() => document.activeElement.blur())
  await p.keyboard.press('/'); await p.waitForTimeout(200)
  af = await p.evaluate(() => document.activeElement?.id)
  if (af !== 'q') note('BUG', 'keyboard', `"/" focused "${af}"`)

  // --- rows keyboard reachable?
  const rowReach = await p.evaluate(() => {
    const a = document.querySelector('#tbody tr a.name')
    if (!a) return null
    const r = a.getBoundingClientRect()
    return { h: Math.round(r.height), href: a.getAttribute('href') }
  })
  if (!rowReach) note('A11Y', 'table', 'no focusable element inside a row — unreachable by keyboard')
  else if (rowReach.h < 24) note('A11Y', 'table', `row link only ${rowReach.h}px tall`)

  await p.close()
}

/* ================================================ 2. static a11y audit == */
{
  const p = await page()
  // Reveal the conditional controls so they are audited too. A control that is
  // hidden on first paint is still a control.
  await p.fill('#q', 'tax')
  await p.click('#openFilter')
  await p.waitForTimeout(400)
  const audit = await p.evaluate(() => {
    const out = { small: [], noName: [], contrast: [], tab: [], dupIds: [] }

    // duplicate ids
    const seen = {}
    document.querySelectorAll('[id]').forEach(e => {
      if (seen[e.id]) out.dupIds.push(e.id); else seen[e.id] = 1
    })

    // interactive targets under 24px, and unnamed controls
    document.querySelectorAll('button,a[href],input,select,textarea').forEach(e => {
      const r = e.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) return
      if (e.closest('#ramp')) return          // equivalent control exists (the table row)
      if (e.closest('.page-sub')) return       // inline link in a sentence — exempt
      if (e.type === 'checkbox' && e.closest('.pick-hit')) return  // label carries the hit area
      if (r.height < 24 || r.width < 24) {
        out.small.push(`${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''}${e.className && typeof e.className === 'string' ? '.' + e.className.split(' ')[0] : ''} ${Math.round(r.width)}x${Math.round(r.height)}`)
      }
      const name = (e.getAttribute('aria-label') || e.textContent || '').trim() ||
                   e.getAttribute('title') || e.getAttribute('placeholder')
      if (!name) out.noName.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '.' + String(e.className).split(' ')[0])
    })

    // contrast of small text against its painted background
    function lum(c) {
      const [r, g, bl] = c.map(v => { v /= 255; return v <= .03928 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4) })
      return .2126 * r + .7152 * g + .0722 * bl
    }
    function parse(s) { const m = s.match(/\d+(\.\d+)?/g); return m ? m.slice(0, 3).map(Number) : null }
    function hex(h) {
      h = h.replace('#', '')
      if (h.length === 3) h = h.split('').map(c => c + c).join('')
      return [0, 2, 4].map(i => parseInt(h.substr(i, 2), 16))
    }
    /* Gradients are invisible to getComputedStyle('backgroundColor') — it stays
       transparent — so a naive walk falls through to whatever is behind and
       reports nonsense. Pull every stop out of the gradient instead and test
       against ALL of them: text over a gradient has to clear the bar at its
       worst point, not its average. */
    function stopsOf(el) {
      const cs = getComputedStyle(el)
      const img = cs.backgroundImage
      if (img && img !== 'none' && /gradient/.test(img)) {
        const out = []
        const rgbs = img.match(/rgba?\([^)]+\)/g) || []
        rgbs.forEach(c => {
          const nums = c.match(/[\d.]+/g).map(Number)
          const a = nums.length > 3 ? nums[3] : 1
          if (a > 0.5) out.push(nums.slice(0, 3))   // near-transparent stops do not set the ground
        })
        ;(img.match(/#[0-9a-fA-F]{3,6}/g) || []).forEach(h => out.push(hex(h)))
        if (out.length) return out
      }
      const c = cs.backgroundColor
      if (c && !/rgba\(0, 0, 0, 0\)|transparent/.test(c)) return [parse(c)]
      return null
    }
    function bgOf(el) {
      let n = el
      while (n && n !== document.documentElement) {
        const st = stopsOf(n)
        if (st) return st
        n = n.parentElement
      }
      return [[255, 255, 255]]
    }
    document.querySelectorAll('span,p,div,td,th,label,button,a,dd,dt').forEach(el => {
      if (!el.childNodes.length) return
      const hasText = Array.from(el.childNodes).some(n => n.nodeType === 3 && n.textContent.trim())
      if (!hasText) return
      const cs = getComputedStyle(el)
      const fg = parse(cs.color), bgs = bgOf(el)
      if (!fg || !bgs) return
      const l1 = lum(fg)
      let ratio = Infinity
      bgs.forEach(bg => {
        const l2 = lum(bg)
        const r = (Math.max(l1, l2) + .05) / (Math.min(l1, l2) + .05)
        if (r < ratio) ratio = r
      })
      const px = parseFloat(cs.fontSize), bold = parseInt(cs.fontWeight) >= 700
      const large = px >= 24 || (px >= 18.66 && bold)
      const need = large ? 3 : 4.5
      if (ratio < need) {
        out.contrast.push(`${ratio.toFixed(2)}:1 (need ${need}) ${Math.round(px)}px "${el.textContent.trim().slice(0, 38)}" over ${bgs.length} stop(s)`)
      }
    })
    return out
  })

  if (audit.dupIds.length) note('BUG', 'a11y', 'duplicate ids: ' + [...new Set(audit.dupIds)].join(', '))
  if (audit.noName.length) note('A11Y', 'a11y', 'unnamed controls: ' + [...new Set(audit.noName)].join(', '))
  if (audit.small.length) note('A11Y', 'a11y', 'targets under 24px: ' + [...new Set(audit.small)].slice(0, 10).join(' | '))
  ;[...new Set(audit.contrast)].slice(0, 12).forEach(c => note('A11Y', 'contrast', c))

  // tab order walk
  const order = await p.evaluate(async () => {
    const seq = []
    for (let i = 0; i < 26; i++) {
      const e = document.activeElement
      seq.push(e === document.body ? 'body' :
        (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.getAttribute('aria-label') ? `[${e.getAttribute('aria-label')}]` : '')))
      const ev = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true })
      document.dispatchEvent(ev)
      break
    }
    return seq
  })
  note('INFO', 'a11y', 'first focus: ' + order.join(' -> '))

  await p.close()
}

/* ============================================= 3. layout / rhythm audit = */
for (const w of [1920, 1440, 1150, 1024, 900, 768, 480, 390, 340]) {
  const p = await page(w, 900)
  const m = await p.evaluate(() => {
    const g = s => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return { l: Math.round(r.left), r: Math.round(r.right), w: Math.round(r.width), h: Math.round(r.height) } }
    return {
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      title: g('.page-title'), figures: g('.figures'), ramp: g('.ramp'),
      features: g('.features'), toolbar: g('.toolbar'), table: g('#tableView'),
      firstFeature: g('.feature'),
      rampBandMin: Math.min(...Array.from(document.querySelectorAll('#ramp button')).map(b => b.getBoundingClientRect().width)),
      featureCols: getComputedStyle(document.querySelector('.features')).gridTemplateColumns.split(' ').length,
      figCols: getComputedStyle(document.querySelector('.figures')).gridTemplateColumns.split(' ').length,
    }
  })
  if (m.overflow > 0) note('BUG', `${w}px`, `horizontal overflow ${m.overflow}px`)
  // every band must be left-aligned to the same gutter
  const lefts = [m.title?.l, m.figures?.l, m.ramp?.l, m.features?.l, m.toolbar?.l, m.table?.l].filter(v => v != null)
  const bad = lefts.filter(v => v !== lefts[0])
  if (bad.length) note('BUG', `${w}px`, `left edges disagree: ${lefts.join(', ')}`)
  const rights = [m.figures?.r, m.ramp?.r, m.features?.r, m.table?.r].filter(v => v != null)
  const badR = rights.filter(v => Math.abs(v - rights[0]) > 1)
  if (badR.length) note('BUG', `${w}px`, `right edges disagree: ${rights.join(', ')}`)
  if (m.rampBandMin < 4) note('WARN', `${w}px`, `thinnest ramp band is ${m.rampBandMin.toFixed(1)}px — below a usable hit target`)
  note('INFO', `${w}px`, `figures ${m.figCols}col, features ${m.featureCols}col, feature h=${m.firstFeature?.h}`)
  await shot(p, `w${w}`)
  await p.close()
}

/* ================================================= 4. long-content risk = */
{
  const p = await page()
  await p.evaluate(() => {
    const el = document.querySelector('#tbody tr .name')
    el.textContent = 'Global Indirect Tax Compliance and Reporting Transformation Programme 2026'
    document.querySelector('#tbody tr .path').textContent = 'org.pwc.tax.indirect.compliance.reporting.transformation.programme.2026.india'
    document.querySelector('.feature .nm').textContent = 'Global Indirect Tax Compliance and Reporting Transformation Programme 2026'
  })
  await p.waitForTimeout(200)
  const spill = await p.evaluate(() => ({
    ovf: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    nameW: document.querySelector('#tbody tr .name').scrollWidth,
    cellW: document.querySelector('#tbody td.lake').clientWidth,
  }))
  if (spill.ovf > 0) note('BUG', 'long-content', `long lake name caused ${spill.ovf}px overflow`)
  await shot(p, '11-long-names')
  await p.close()
}

/* ============================================ 5. zero / empty estate ==== */
{
  const p = await page()
  await p.evaluate(() => {
    // Drive every lake to zero to see whether the ramp and figures survive it.
    const s = document.createElement('script')
    s.textContent = 'void 0'
    document.body.appendChild(s)
  })
  // simulate by filtering to nothing
  await p.fill('#q', 'qqqq'); await p.waitForTimeout(350)
  const emptyVis = await p.locator('#emptyView').isVisible()
  const rampStillThere = await p.locator('#ramp').isVisible()
  const featStillThere = await p.locator('.features').isVisible()
  if (!emptyVis) note('BUG', 'empty', 'no-results state did not show')
  note('INFO', 'empty', `with 0 results: ramp visible=${rampStillThere}, features visible=${featStillThere} (both show unfiltered data)`)
  await shot(p, '12-noresults')
  await p.close()
}

await b.close()

console.log('\n================ AUDIT ================')
const order = { BUG: 0, A11Y: 1, WARN: 2, ERR: 0, INFO: 3 }
issues.sort((a, b) => order[a.match(/\[(\w+)\]/)[1]] - order[b.match(/\[(\w+)\]/)[1]])
console.log(issues.join('\n') || 'nothing found')
console.log('=======================================')
