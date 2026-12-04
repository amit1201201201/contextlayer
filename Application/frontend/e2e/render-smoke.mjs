/**
 * Render smoke — does every rebuilt page actually mount against the live API?
 *
 * A green typecheck and a green bundle prove the surfaces compose at the type
 * and module level. Neither executes a component, so neither can tell you that
 * a page throws on its first render — which is exactly the failure a large
 * parallel re-skin produces: a prop renamed on one side of a boundary, a hook
 * called after an early return, a `.map` over something the API returns as null.
 *
 * So this loads each page in a real browser, waits for it to settle, and fails
 * on any console error or unhandled rejection. It asserts the pages RUN. It
 * does not assert they look right — that judgement stays with a person.
 */
import { chromium } from '@playwright/test'

const UI = process.env.HELIX_UI ?? 'http://127.0.0.1:3200'

const PAGES = [
  ['Dashboard', '/'],
  ['My Work', '/work'],
  ['Catalogue', '/catalogue'],
  ['Connections', '/catalogue/connections'],
  ['Connect wizard', '/catalogue/connections/new'],
  ['MCP servers', '/catalogue/mcp'],
  ['Models', '/catalogue/models'],
  ['Skills', '/catalogue/skills'],
  ['Type registry', '/catalogue/types'],
  ['Exchange', '/catalogue/exchange'],
  ['Reference tools', '/catalogue/tools'],
  ['Lakes', '/lakes'],
  ['Operations', '/operations'],
  ['Governance', '/governance'],
]

// The product surfaces, discovered at run time so this does not hard-code ids.
const API = process.env.HELIX_API ?? 'http://127.0.0.1:8100/helix/api/v1'
const H = {
  'X-Helix-Org': 'aaaaaaaa-0000-4000-8000-000000000001',
  'X-Helix-User': 'cccccccc-0000-4000-8000-000000000003',
  'X-Helix-Role': 'creator',
  'X-Helix-Scopes': 'root',
}

async function discover() {
  const out = []
  try {
    const lakes = await (await fetch(`${API}/lakes`, { headers: H })).json()
    const lake = (lakes.lakes ?? []).find((l) => (l.concepts ?? 0) > 0) ?? (lakes.lakes ?? [])[0]
    if (lake) {
      for (const tab of ['', 'compose', 'graph', 'lineage', 'atlas', 'ontology', 'knowledge', 'rules', 'overview']) {
        out.push([`Lake ${tab || 'overview'}`, `/lakes/${lake.id}${tab ? '/' + tab : ''}`])
      }
    }
    const prods = await (await fetch(`${API}/operations/products`, { headers: H })).json()
    const p = (prods.products ?? [])[0]
    if (p) {
      for (const tab of ['', 'graph', 'lineage', 'atlas', 'ontology', 'methods', 'metrics', 'compose']) {
        out.push([`Product ${tab || 'overview'}`, `/products/${p.id}${tab ? '/' + tab : ''}`])
      }
    }
  } catch (e) {
    console.log('  (discovery failed:', e.message, ')')
  }
  return out
}

const IGNORE = [
  /favicon/i,
  /Download the React DevTools/i,
  /ResizeObserver loop/i,
  // React Flow measures nodes on mount; in headless the first frame can warn.
  /\[React Flow\]: (Node type|The React Flow parent)/i,
]

const run = async () => {
  const targets = [...PAGES, ...(await discover())]
  const browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })

  // Sign in for real, through the dev chooser — the app authenticates by
  // session, not by a header a script can plant. Guessing that wrong is how a
  // smoke run reports 31 broken pages that are all in fact fine.
  const auth = await ctx.newPage()
  await auth.goto(`${UI}/#/signin`, { waitUntil: 'networkidle', timeout: 30000 })
  await auth.getByText('Maya Sharma', { exact: false }).first().click()
  await auth.waitForTimeout(1500)
  await auth.close()

  let failures = 0
  for (const [name, path] of targets) {
    const page = await ctx.newPage()
    const errs = []
    page.on('console', (m) => {
      if (m.type() !== 'error') return
      const t = m.text()
      if (IGNORE.some((re) => re.test(t))) return
      errs.push(t)
    })
    page.on('pageerror', (e) => errs.push(`UNCAUGHT: ${e.message}`))
    try {
      // Sign in ON THIS PAGE. The bearer token does not survive into a fresh
      // tab, so a sign-in done once per browser context left every subsequent
      // page unauthenticated — which reported 31 broken pages that were fine.
      await page.goto(`${UI}/#/signin`, { waitUntil: 'networkidle', timeout: 30000 })
      await page.getByText('Maya Sharma', { exact: false }).first().click()
      await page.waitForFunction(() => !location.hash.includes('signin'), { timeout: 15000 })
      errs.length = 0
      await page.goto(`${UI}/#${path}`, { waitUntil: 'networkidle', timeout: 30000 })
      await page.waitForTimeout(900)
      const body = (await page.textContent('body')) ?? ''
      const blank = body.trim().length < 40
      const crashed = /Something went wrong|Unexpected Application Error/i.test(body)
      if (errs.length || blank || crashed) {
        failures++
        console.log(`FAIL  ${name.padEnd(22)} ${path}`)
        if (blank) console.log('        page rendered blank')
        if (crashed) console.log('        error boundary caught a crash')
        errs.slice(0, 3).forEach((e) => console.log('        ' + e.slice(0, 190)))
      } else {
        console.log(`ok    ${name.padEnd(22)} ${path}`)
      }
    } catch (e) {
      failures++
      console.log(`FAIL  ${name.padEnd(22)} ${path}\n        ${e.message.slice(0, 190)}`)
    }
    await page.close()
  }

  await browser.close()
  console.log(`\n${targets.length - failures}/${targets.length} pages render clean.`)
  process.exit(failures ? 1 : 0)
}

run()
