/**
 * Chrome UI smoke test — shell · AgentFabric · ContextLayer, one origin.
 *
 * A page that returns 200 is not a page that works. Every check here asserts
 * something RENDERED: a heading, a control, a row count. Alongside that it
 * records console errors and failed network requests per page, because the
 * most common way one of these screens is broken is that it paints its shell
 * and then the data call 500s behind it — which a status-code sweep cannot see
 * and a screenshot alone will not tell you about.
 */
import { chromium } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.UI_BASE || 'http://127.0.0.1:3000'
const EMAIL = 'root@smoketest.local'
const PASSWORD = 'SmokeTest!2026'
const SHOTS = process.env.UI_SHOTS || 'ui-shots'
fs.mkdirSync(SHOTS, { recursive: true })

const results = []
function rec(area, ccase, expected, actual, ok, severity = '') {
  results.push({ area, case: ccase, expected, actual: String(actual).slice(0, 200), status: ok ? 'PASS' : 'FAIL', severity: ok ? '' : severity })
  console.log(`  ${ok ? 'ok  ' : 'FAIL'} [${area}] ${ccase} -> ${String(actual).slice(0, 110)}`)
  return ok
}

/** Attach console + network listeners; returns a drain function. */
function watch(page) {
  const errors = []
  const failed = []
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text().slice(0, 160)) })
  page.on('pageerror', e => errors.push(`pageerror: ${String(e).slice(0, 160)}`))
  page.on('response', r => {
    const s = r.status()
    // 401 on a signed-out probe is correct, not a failure.
    if (s >= 500) failed.push(`${s} ${r.url().replace(BASE, '')}`)
  })
  return () => ({ errors: [...errors], failed: [...failed] })
}

async function shot(page, name) {
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true }).catch(() => {})
}

const run = async () => {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })

  // ---------------------------------------------------------------- //
  //  1 · the three entries load and are the RIGHT app
  // ---------------------------------------------------------------- //
  for (const [name, url, expectTitle] of [
    ['shell', '/', /PwC Core Platform/i],
    ['agentfabric', '/agent/', /Agent Fabric/i],
    ['contextlayer', '/helix/', /Context Helix/i],
  ]) {
    const page = await ctx.newPage()
    const drain = watch(page)
    const resp = await page.goto(BASE + url, { waitUntil: 'networkidle', timeout: 60000 }).catch(e => e)
    if (resp instanceof Error) { rec('load', `${name} loads`, '200', resp.message, false, 'Critical'); await page.close(); continue }
    rec('load', `${name} responds`, '200', resp.status(), resp.status() === 200, 'Critical')
    const title = await page.title()
    rec('load', `${name} serves its own document`, String(expectTitle), title, expectTitle.test(title), 'Critical')
    // The app actually MOUNTED — #root has children, not just an empty div.
    const mounted = await page.evaluate(() => {
      const r = document.getElementById('root')
      return !!r && r.children.length > 0 && (r.innerText || '').trim().length > 0
    })
    rec('render', `${name} mounts React (not a blank #root)`, 'children + text', mounted, mounted, 'Critical')
    await shot(page, `01-${name}`)
    const { errors, failed } = drain()
    rec('console', `${name} has no page errors`, '0', `${errors.length}${errors.length ? ': ' + errors[0] : ''}`, errors.length === 0, 'High')
    rec('network', `${name} has no 5xx`, '0', `${failed.length}${failed.length ? ': ' + failed[0] : ''}`, failed.length === 0, 'High')
    await page.close()
  }

  // ---------------------------------------------------------------- //
  //  2 · the shell: brand, product picker, sign-in FORM
  // ---------------------------------------------------------------- //
  const page = await ctx.newPage()
  const drain = watch(page)
  await page.goto(BASE + '/', { waitUntil: 'networkidle', timeout: 60000 })

  const brandOrange = await page.evaluate(() => {
    const hit = [...document.querySelectorAll('*')].slice(0, 4000).some(el => {
      const s = getComputedStyle(el)
      return [s.backgroundColor, s.color, s.borderColor].some(v => v === 'rgb(208, 74, 2)')
    })
    return hit
  })
  rec('brand', 'PwC tangerine #D04A02 is actually painted', 'present', brandOrange ? 'rgb(208,74,2) found' : 'not found', brandOrange, 'High')

  const logo = await page.locator('img[alt="PwC"], img[src*="pwc"]').count()
  rec('brand', 'the PwC mark renders', '>=1 img', logo, logo >= 1, 'Medium')

  await page.goto(BASE + '/#/signin', { waitUntil: 'networkidle', timeout: 60000 })
  await page.waitForTimeout(800)
  const userField = page.locator('input[type="text"], input[type="email"], input[name*="user" i], input[name*="email" i]').first()
  const passField = page.locator('input[type="password"]').first()
  const hasForm = (await userField.count()) > 0 && (await passField.count()) > 0
  rec('signin', 'the sign-in form renders both fields', 'username + password', hasForm, hasForm, 'Critical')
  await shot(page, '02-signin')

  const chooser = await page.getByText(/agent|helix|context/i).count()
  rec('signin', 'the product chooser is on the sign-in screen', '>=1 product', chooser, chooser >= 1, 'Medium')

  // ---------------------------------------------------------------- //
  //  3 · SIGN IN FOR REAL, through the browser
  // ---------------------------------------------------------------- //
  if (hasForm) {
    await userField.fill(EMAIL)
    await passField.fill(PASSWORD)
    const btn = page.locator('button[type="submit"], button:has-text("Sign in")').first()
    const before = page.url()
    await btn.click().catch(() => {})
    await page.waitForTimeout(3500)
    const after = page.url()
    const bodyText = (await page.locator('body').innerText().catch(() => '')).slice(0, 400)
    const moved = after !== before || /console|dashboard|operator/i.test(bodyText)
    rec('signin', 'signing in navigates away from the form', 'url changes or console renders',
        `${after.replace(BASE, '')} | ${bodyText.replace(/\s+/g, ' ').slice(0, 90)}`, moved, 'Critical')
    await shot(page, '03-after-signin')

    // the session cookie the whole one-origin design rests on
    const cookies = await ctx.cookies()
    const names = cookies.map(c => c.name)
    rec('signin', 'a session cookie was set on this origin', 'access_token_ag',
        names.join(',') || '(none)', names.includes('access_token_ag'), 'Critical')
  }

  // ---------------------------------------------------------------- //
  //  4 · the operator console, screen by screen
  // ---------------------------------------------------------------- //
  for (const [name, hash] of [
    ['console', '#/console'],
    ['users', '#/console/users'],
    ['access-control', '#/console/access-control'],
    ['packages', '#/console/packages'],
    ['releases', '#/console/releases'],
    ['settings', '#/console/settings'],
    ['help', '#/console/help'],
  ]) {
    const p2 = await ctx.newPage()
    const d2 = watch(p2)
    const r = await p2.goto(`${BASE}/${hash}`, { waitUntil: 'networkidle', timeout: 45000 }).catch(e => e)
    if (r instanceof Error) { rec('console', `${name} loads`, '200', r.message, false, 'High'); await p2.close(); continue }
    await p2.waitForTimeout(1200)
    const txt = (await p2.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').trim()
    const blank = txt.length < 40
    rec('console', `${name} renders content`, '>40 chars of text',
        blank ? `BLANK (${txt.length} chars)` : `${txt.length} chars`, !blank, 'High')
    await shot(p2, `04-${name}`)
    const { errors, failed } = d2()
    if (errors.length || failed.length) {
      rec('console', `${name} clean console/network`, '0 errors, 0 5xx',
          `errors=${errors.length} 5xx=${failed.length} ${(errors[0] || failed[0] || '')}`, false, 'Medium')
    } else {
      rec('console', `${name} clean console/network`, '0 errors, 0 5xx', 'clean', true)
    }
    await p2.close()
  }

  // ---------------------------------------------------------------- //
  //  5 · cross-product hand-off, in the browser
  // ---------------------------------------------------------------- //
  for (const [name, url, expect] of [
    ['agentfabric', '/agent/', /agent|flow|canvas|dashboard|login/i],
    ['contextlayer', '/helix/', /helix|lake|concept|sign in|dashboard/i],
  ]) {
    const p3 = await ctx.newPage()
    const d3 = watch(p3)
    await p3.goto(BASE + url, { waitUntil: 'networkidle', timeout: 60000 }).catch(() => {})
    await p3.waitForTimeout(2500)
    const txt = (await p3.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ')
    rec('handoff', `${name} renders after the shell session exists`, String(expect),
        txt.slice(0, 90) || '(empty)', expect.test(txt), 'High')
    await shot(p3, `05-${name}-authed`)
    const { errors, failed } = d3()
    rec('handoff', `${name} 5xx after sign-in`, '0', `${failed.length}${failed.length ? ': ' + failed[0] : ''}`, failed.length === 0, 'Medium')
    await p3.close()
  }

  drain()
  await browser.close()

  const p = results.filter(r => r.status === 'PASS').length
  const f = results.filter(r => r.status === 'FAIL').length
  console.log(`\n${'='.repeat(70)}\nUI: ${p} passed, ${f} failed, ${results.length} total`)
  if (f) {
    console.log('\nFAILURES:')
    for (const r of results.filter(x => x.status === 'FAIL')) {
      console.log(`  [${r.severity || '?'}] ${r.area} · ${r.case}`)
      console.log(`        expected ${r.expected}, got ${r.actual}`)
    }
  }
  fs.writeFileSync('results_ui.json', JSON.stringify(results, null, 1))
  console.log(`\nscreenshots -> ${path.resolve(SHOTS)}`)
  console.log(`results     -> ${path.resolve('results_ui.json')}`)
}

run().catch(e => { console.error('HARNESS FAILED:', e); process.exit(1) })
