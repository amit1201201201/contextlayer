/**
 * Context Studio — does it work in a browser?
 *
 * The backend is proven through the API. That does not tell you the page mounts,
 * that the orchestration canvas draws, that a steward can reach the controls, or
 * that leaving the tab and coming back replays a run instead of showing a blank
 * panel. Those are exactly the failures a typecheck cannot see: a prop renamed
 * across a boundary, a `.map` over something the API returns as null, a hook
 * after an early return, a class name that does not exist so a button renders
 * white on white.
 *
 * So this drives the real page against the real service and asserts what a
 * person would check:
 *
 *   1 · the tab is Context Studio, with Authoring and Resolution inside it
 *   2 · all three authoring panels mount, and the agent ring draws
 *   3 · the registry renders what the API returned, with its citation — a
 *       refusal nobody can trace is one that gets overridden by whoever
 *       complains loudest
 *   4 · the rehearsal returns the SAME verdict the API does; if the page and
 *       the resolver ever disagree, the page is lying about a control
 *   5 · a finished run REPLAYS after a tab switch, which is the whole reason
 *       the narration is durable
 *   6 · the old routes still land somewhere sensible rather than 404
 *
 * Any console error fails the run. A page that renders while throwing is a page
 * whose next change breaks silently.
 */
import { chromium } from '@playwright/test'

const UI = process.env.HELIX_UI ?? 'http://localhost:3000'
const API = process.env.HELIX_API ?? 'http://127.0.0.1:8100/helix/api/v1'

const H = {
  'X-Helix-Org': '884b0a42-99dc-4158-81cd-589900fb2756',
  'X-Helix-User': 'ca508bb3-5f4f-4c7d-9955-993e2c74f6b9',
  'X-Helix-Role': 'super_admin',
  'X-Helix-Scopes': 'org.pwc',
  'X-Helix-Email': 'pranjal@gmail.com',
}

const failures = []
const ok = (label) => console.log(`  PASS  ${label}`)
const bad = (label, detail) => {
  failures.push(label)
  console.log(`  FAIL  ${label}${detail ? ` — ${detail}` : ''}`)
}

async function main() {
  // Which product actually carries context artifacts — discovered, never
  // hard-coded, so this keeps working when the fixture changes.
  const prods = await (await fetch(`${API}/operations/products`, { headers: H })).json()
  let productId = null
  let registry = null
  for (const p of prods.products ?? []) {
    const r = await (await fetch(`${API}/products/${p.id}/context/artifacts`, { headers: H })).json()
    if ((r?.counts?.total ?? 0) > 0) {
      productId = p.id
      registry = r
      break
    }
  }
  if (!productId) {
    console.log('  SKIP  no product has context artifacts yet')
    return
  }
  console.log(`  product ${productId} — ${registry.counts.total} artifact(s), ` +
    `${registry.counts.approved} approved, ${registry.counts.unbound} unbound`)

  const browser = await chromium.launch()
  const ctx = await browser.newContext({ extraHTTPHeaders: H, viewport: { width: 1600, height: 1050 } })
  const page = await ctx.newPage()

  const errors = []
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
  page.on('pageerror', (e) => errors.push(String(e)))

  // 1 · the Studio mounts, on the Authoring section
  await page.goto(`${UI}/helix/#/products/${productId}/context`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(3000)

  const body = await page.textContent('body')
  if (/Context Authoring/i.test(body)) ok('Studio mounts')
  else bad('Studio mounts', 'heading not found')

  for (const section of ['Authoring', 'Resolution']) {
    if (await page.getByRole('button', { name: new RegExp(`^${section}$`) }).count()) {
      ok(`${section} section reachable`)
    } else {
      bad(`${section} section reachable`)
    }
  }

  // 2 · the three panels, and the agents
  const panels = ['Sources', 'Agentic orchestration', 'Context artifacts']
  const missing = panels.filter((p) => !new RegExp(p, 'i').test(body))
  if (!missing.length) ok('All three authoring panels render')
  else bad('All three authoring panels render', missing.join(', '))

  const robots = await page.locator('img[src*="/agents/agent-"]').count()
  // One orchestrator plus nine readers. Fewer means the ring lost an agent, or
  // the images did not resolve — and a canvas of broken images is worse than
  // no canvas.
  if (robots === 10) ok('Orchestrator and nine readers drawn')
  else bad('Orchestrator and nine readers drawn', `${robots} images`)

  const controls = ['Author from', 'Re-sync product', 'Open the Atlas']
  for (const c of controls) {
    if (await page.getByText(new RegExp(c, 'i')).count()) ok(`Control present: ${c}`)
    else bad(`Control present: ${c}`)
  }

  // 3 · the registry, behind the Resolution section
  await page.getByRole('button', { name: /^Resolution$/ }).click()
  await page.waitForTimeout(1800)
  const review = await page.textContent('body')

  if (/Context Registry/i.test(review)) ok('Registry panel renders')
  else bad('Registry panel renders')
  if (/Resolution/i.test(review)) ok('Resolution panel renders')
  else bad('Resolution panel renders')

  const first = (registry.artifacts ?? [])[0]
  if (first && review.includes(first.title)) ok(`Registry lists "${first.title.slice(0, 40)}"`)
  else bad('Registry lists the first artifact', first?.title)

  const cited = (registry.artifacts ?? []).find((a) => a.quote && a.source_document)
  if (cited) {
    if (review.includes(cited.source_document)) ok(`Citation shown (${cited.source_document})`)
    else bad('Citation shown', `${cited.source_document} missing from the page`)
  }

  // 3b · Approve all — the control, its confirmation, and what it will skip
  //
  // Clicked as far as the confirmation and then cancelled. Going through would
  // approve every proposed artifact in the fixture, and a test that changes
  // what a product enforces is a test that cannot be run twice.
  const approveAll = page.getByRole('button', { name: /Approve all/i })
  if (await approveAll.count()) {
    ok('Approve all present')
    await approveAll.first().scrollIntoViewIfNeeded()
    await approveAll.first().click()
    await page.waitForTimeout(700)
    const asked = await page.textContent('body')
    if (/Approve \d+ artifact\(s\)\?/.test(asked)) ok('Approve all confirms first')
    else bad('Approve all confirms first')
    // Unbound artifacts are refused by the API with a 409. Naming them up front
    // is the difference between a control and a button that half-fails.
    if (/unbound artifact\(s\) will be left alone/.test(asked)) {
      ok('Approve all names what it cannot approve')
    } else if (registry.counts.unbound === 0) {
      console.log('  SKIP  nothing unbound in this fixture to name')
    } else {
      bad('Approve all names what it cannot approve')
    }
    await page.getByRole('button', { name: /^Cancel$/ }).click()
    await page.waitForTimeout(400)
  } else if (registry.counts.proposed > 0) {
    bad('Approve all present', 'artifacts are awaiting review but the control is absent')
  }

  // 4 · the rehearsal agrees with the resolver
  const bound = (registry.artifacts ?? [])
    .flatMap((a) => a.bindings ?? [])
    .find((b) => b.concept_id)
  if (bound) {
    const viaApi = await (await fetch(`${API}/products/${productId}/context:resolve`, {
      method: 'POST',
      headers: { ...H, 'Content-Type': 'application/json' },
      body: JSON.stringify({ actor: { role: 'associate' }, subjects: [bound.concept_id] }),
    })).json()

    await page.selectOption('select', { label: 'associate' }).catch(() => {})
    const rehearse = page.getByRole('button', { name: /rehearse/i })
    if (await rehearse.count()) {
      await rehearse.first().click()
      await page.waitForTimeout(2500)
      const after = await page.textContent('body')
      const wanted = viaApi.decision === 'allow_masked' ? 'allow, masked' : viaApi.decision
      if (new RegExp(wanted, 'i').test(after)) ok(`Rehearsal shows ${viaApi.decision.toUpperCase()}, same as the API`)
      else bad('Rehearsal matches the API', `API said ${viaApi.decision}`)
    } else {
      bad('Rehearse control present')
    }
  }

  // 5 · a finished run replays after a tab switch
  //
  // The narration is durable precisely so this works. Before it was, leaving
  // the tab lost a run that was still going and the panel came back blank.
  const latest = await (await fetch(`${API}/products/${productId}/context/runs/latest`, { headers: H })).json()
  const runId = latest?.run?.id
  if (runId) {
    const progress = await (await fetch(
      `${API}/products/${productId}/context/runs/${runId}/progress`, { headers: H },
    )).json()
    if ((progress.events ?? []).length > 0) {
      ok(`Run narration is durable (${progress.events.length} phases)`)
      await page.goto(`${UI}/helix/#/products/${productId}/atlas`, { waitUntil: 'networkidle' })
      await page.waitForTimeout(1200)
      await page.goto(`${UI}/helix/#/products/${productId}/context`, { waitUntil: 'networkidle' })
      await page.waitForTimeout(2000)

      // The Studio remembers which section was open. This test switched to
      // Resolution above, so it should come back there — assert that, then go
      // to Authoring to check the canvas.
      const onResolution = await page.getByText(/Context Registry/i).count()
      if (onResolution) ok('Studio reopens on the section that was left open')
      else bad('Studio reopens on the section that was left open')

      await page.getByRole('button', { name: /^Authoring$/ }).click()
      await page.waitForTimeout(3500)
      const back = await page.textContent('body')
      if (/found \d|Proposed \d|Wrote \d|concept\(s\)/i.test(back)) ok('Run replays after a tab switch')
      else bad('Run replays after a tab switch', 'canvas came back empty')
    } else {
      console.log('  SKIP  the last run recorded no narration (predates this feature)')
    }
  }

  // 6 · the tabs this replaced do not 404
  for (const gone of ['rules', 'metrics']) {
    await page.goto(`${UI}/helix/#/products/${productId}/${gone}`, { waitUntil: 'networkidle' })
    await page.waitForTimeout(1500)
    if (/atlas/.test(page.url())) ok(`/${gone} redirects to the Atlas`)
    else bad(`/${gone} redirects`, `landed on ${page.url()}`)
  }

  // 7 · the graph opens where a reader should start: everything, in 3D, light
  await page.goto(`${UI}/helix/#/products/${productId}/atlas`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(2000)
  await page.getByTitle('The same concepts, as a canvas').click()
  await page.waitForTimeout(4500)
  const graph = await page.textContent('body')
  if (/Every layer at once/.test(graph)) ok('Graph opens on Everything')
  else bad('Graph opens on Everything', 'a single layer is selected')
  if (await page.locator('canvas').count()) ok('Graph opens in 3D')
  else bad('Graph opens in 3D', 'no canvas element')

  if (errors.length) {
    bad('No console errors', `${errors.length}: ${errors.slice(0, 2).join(' | ').slice(0, 200)}`)
  } else {
    ok('No console errors')
  }

  await browser.close()
}

main()
  .then(() => {
    console.log(failures.length ? `\n  ${failures.length} FAILED` : '\n  all checks passed')
    process.exit(failures.length ? 1 : 0)
  })
  .catch((e) => {
    console.error('  harness error:', e)
    process.exit(1)
  })
