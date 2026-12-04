import { expect, test, type Page } from '@playwright/test'

/**
 * Product Pulse, driven as a steward drives it.
 *
 * Unlike `golden.spec.ts` this one DOES click things that decide: it sets a
 * schedule, starts a refresh and approves it. That is deliberate — the whole
 * feature is a control, and a read-only test of a control asserts that the
 * buttons are drawn, not that pressing them does anything.
 *
 * It runs against the same product every time and leaves the policy disabled at
 * the end. A test that left an enabled two-day schedule behind would have the
 * worker refreshing a real product on a timer because somebody ran the suite.
 */

const PRODUCT = process.env.HELIX_E2E_PRODUCT
  ?? 'd4da31fa-7b83-41cb-b230-8048e6ceb4a2'
const USER = process.env.HELIX_E2E_USER ?? 'pranjal@gmail.com'
const PASSWORD = process.env.HELIX_E2E_PASSWORD ?? '12345678'

/**
 * The sign-in page carries a PRODUCT CHOOSER above the credentials, and it
 * defaults to Agent Fabric. Signing in without touching it lands on
 * `/agent/dashboard-admin`, from which every Helix route redirects to the
 * marketing page — which reads exactly like a broken route.
 *
 * The chooser is clicked by its own description rather than by the words
 * "Context Helix", which also appear in the landing page's top navigation
 * behind it.
 */
async function signIn(page: Page) {
  await page.goto('/#/signin')
  await page.locator('label')
    .filter({ hasText: 'Governed context, ontologies' })
    .first()
    .click()
  await page.getByLabel(/work email or username/i).fill(USER)
  await page.getByLabel(/^password$/i).fill(PASSWORD)
  await page.getByRole('button', { name: /sign in/i }).click()
  // Helix is mounted at `/helix/`, so this is also the assertion that the
  // chooser took: an Agent Fabric sign-in never reaches this URL.
  await expect(page).toHaveURL(/\/helix\/#/, { timeout: 30_000 })
}

async function openPulse(page: Page) {
  await page.goto(`/helix/#/products/${PRODUCT}/pulse`)
  await expect(page.getByTestId('product-pulse')).toBeVisible({ timeout: 30_000 })
}

test.describe('Product Pulse', () => {
  test('the tab exists in the product cockpit and opens the control', async ({ page }) => {
    await signIn(page)
    await page.goto(`/helix/#/products/${PRODUCT}`)
    // The tab, not just the route — Pulse was reachable only by typing the URL
    // once before, which is how a control nobody can find stays unused.
    const tab = page.getByRole('link', { name: /^Pulse$/ }).first()
    await expect(tab).toBeVisible({ timeout: 30_000 })
    await tab.click()
    await expect(page.getByTestId('product-pulse')).toBeVisible()
    await expect(page.getByText(/no version is cut/i)).toBeVisible()
  })

  test('a schedule can be set, and it says when it next fires', async ({ page }) => {
    await signIn(page)
    await openPulse(page)

    const enabled = page.getByTestId('pulse-enabled')
    if (!(await enabled.isChecked())) await enabled.check()
    // Each control saves on change and reloads, so give the round trip a beat
    // before driving the next one — otherwise the second save is built on a
    // draft the first has already replaced.
    await page.waitForTimeout(1200)

    // `role="radio"`, not a button — `Segmented` is a radiogroup, and a
    // getByRole('button') here waits ninety seconds for something that will
    // never exist.
    await page.getByRole('radio', { name: /Every N days/i }).click()
    const interval = page.getByTestId('pulse-interval')
    await expect(interval).toBeVisible()
    await interval.fill('2')
    await interval.blur()
    await page.waitForTimeout(1500)

    // The derived due date is the proof the policy was actually SAVED: the
    // server computes `next_run_at` from the mode, so its presence means a
    // round trip happened and agreed. Unanchored because the line begins with
    // a calendar icon, not with the word.
    await expect(page.getByText(/Next:/).first()).toBeVisible({ timeout: 20_000 })
  })

  test('each of the three layers can be excluded from a refresh', async ({ page }) => {
    await signIn(page)
    await openPulse(page)

    // The layer switches now sit behind a disclosure. All three refresh by
    // default, so the common path asks nothing; narrowing them is a deliberate
    // act and reads as one.
    await page.getByText(/Narrow what it refreshes/).click()

    for (const layer of ['technical', 'meaning', 'context']) {
      await expect(page.getByTestId(`pulse-scope-${layer}`)).toBeVisible()
    }

    // Turning meaning off is a supported position — a product whose ontology is
    // hand-curated — and the run must then SAY it skipped it rather than
    // quietly doing nothing.
    const meaning = page.getByTestId('pulse-scope-meaning')
    await meaning.uncheck()
    await page.waitForTimeout(1200)
    await page.reload()
    await expect(page.getByTestId('pulse-scope-meaning')).not.toBeChecked()
    await page.getByTestId('pulse-scope-meaning').check()
    await page.waitForTimeout(1200)
  })

  test('a refresh reports what it skipped, not only what it ran', async ({ page }) => {
    await signIn(page)
    await openPulse(page)

    // A refresh already in flight — waiting on approval, or waiting on identity
    // answers — DISABLES this button on purpose: a second run would write the
    // same layer twice and would raise the same questions again. Asserting that
    // is worth as much as asserting the click, and fighting it would test the
    // opposite of what the product promises.
    const run = page.getByTestId('pulse-run-now')
    if (await run.isDisabled()) {
      const held = (await page.getByTestId('pulse-blocked').count())
        || (await page.getByTestId('pulse-gate').count())
      expect(held, 'Refresh is disabled with no run in flight to explain it')
        .toBeTruthy()
      return
    }
    await run.click()

    // Either it finds nothing (the common case, and it must be cheap) or it
    // stops at the gate. Both are correct; what is NOT acceptable is a run that
    // reports no work without saying why.
    await expect(async () => {
      const skipped = page.getByTestId('pulse-skipped')
      const gate = page.getByTestId('pulse-gate')
      expect(
        (await skipped.count()) > 0 || (await gate.count()) > 0,
      ).toBeTruthy()
    }).toPass({ timeout: 90_000 })

    const detail = page.getByTestId('pulse-run-detail')
    await expect(detail).toBeVisible()

    // THE COST ARGUMENT, on screen. A refresh that ran in nine seconds because
    // nothing changed and one that ran in nine seconds because it was
    // misconfigured look identical without this list.
    if (await page.getByTestId('pulse-skipped').count()) {
      const text = await page.getByTestId('pulse-skipped').innerText()
      expect(text.length).toBeGreaterThan(20)
      expect(text).toMatch(/no source change|no structural change|no new documents|does not refresh/)
    }
  })

  test('a refresh is never parked behind an approval', async ({ page }) => {
    await signIn(page)
    await openPulse(page)

    // THE GATE IS GONE, AND ITS ABSENCE IS THE ASSERTION. A refresh re-reads
    // sources this product is already bound to and republishes under the same
    // version -- it cuts nothing and promotes nothing -- so asking a person to
    // re-confirm a decision they made when they connected the source parked
    // runs for hours and put their content in no release.
    //
    // Written as an assertion rather than deleted: a gate that reappears is a
    // regression somebody should be told about, and a skipped test says
    // nothing. The policy is written `require_approval: false` on every save,
    // so no run reaches `awaiting_approval` to be shown here.
    await expect(page.getByTestId('pulse-gate')).toHaveCount(0)
    await expect(page.getByTestId('pulse-require-approval')).toHaveCount(0)
  })

  test('the history lists every refresh and whether the bundle moved', async ({ page }) => {
    await signIn(page)
    await openPulse(page)
    const history = page.getByTestId('pulse-history')
    if (!(await history.count())) {
      test.skip(true, 'No refresh has run against this product yet.')
    }
    await expect(history).toBeVisible()
    await expect(history.getByText(/Skipped/i).first()).toBeVisible()
    // `unchanged` vs `N → M` is the difference between a run that swapped the
    // served bundle and one that did not.
    await expect(history.locator('tbody tr').first()).toBeVisible()
  })

  test('Operations lists the fleet and links to whoever needs a person',
    async ({ page }) => {
      await signIn(page)
      await page.goto('/helix/#/operations')
      const fleet = page.getByTestId('pulse-fleet')
      await expect(fleet).toBeVisible({ timeout: 30_000 })
      await expect(fleet.getByText(/Product_A/i).first()).toBeVisible()
    })

  test.afterAll(async ({ browser }) => {
    // Leave no schedule behind. An enabled policy surviving a test run has the
    // worker refreshing a real product because somebody ran the suite.
    const page = await browser.newPage()
    try {
      await signIn(page)
      await openPulse(page)
      const enabled = page.getByTestId('pulse-enabled')
      if (await enabled.isChecked()) await enabled.uncheck()
      await page.waitForTimeout(1500)
    } finally {
      await page.close()
    }
  })
})
