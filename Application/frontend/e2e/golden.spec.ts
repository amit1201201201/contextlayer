import { expect, test, type Page } from '@playwright/test'

/**
 * The golden path, driven as a human drives it. Read-only on purpose: it
 * asserts that screens render the wire's truth, and never clicks anything
 * that decides, approves, deletes or spends.
 */

const API = 'http://127.0.0.1:8100/helix/api/v1'
const DEV_HEADERS = {
  'X-Helix-Org': 'aaaaaaaa-0000-4000-8000-000000000001',
  'X-Helix-User': 'cccccccc-0000-4000-8000-000000000003',
  'X-Helix-Role': 'creator',
  'X-Helix-Scopes': 'root',
}

async function signInAsCreator(page: Page) {
  await page.goto('/#/signin')
  // The dev chooser lists the fixture identities; Maya Sharma is the Creator.
  await page.getByText('Maya Sharma', { exact: false }).first().click()
  await expect(page).toHaveURL(/lakes/, { timeout: 15_000 })
}

test('signs in through the dev chooser and reaches the estate', async ({ page }) => {
  await signInAsCreator(page)
  await expect(page.getByText('MedAssist Clinical').first()).toBeVisible()
})

test('catalogue models page registers only — no slot binding UI', async ({ page }) => {
  await signInAsCreator(page)
  await page.goto('/#/catalogue/models')
  await expect(page.getByText('Where models get chosen').first()).toBeVisible()
  // The old binding section must stay gone; choosing happens at point of use.
  await expect(page.getByText('Task slots', { exact: true })).toHaveCount(0)
})

test('product cockpit opens with its tab set and the ask action in flow', async ({ page }) => {
  await signInAsCreator(page)
  await page.getByText('MedAssist Clinical').first().click()
  await page.getByRole('link', { name: /^Products$/ }).first().click()
  await page.getByText(/Clinical Support/).first().click()
  for (const tab of ['Compose', 'Rules', 'Metrics', 'Graph', 'Lineage']) {
    await expect(page.getByRole('link', { name: new RegExp(`^${tab}$`) }).first()).toBeVisible()
  }
  // In the header, in flow — the floating FAB regression must not return.
  await expect(page.getByRole('button', { name: /Ask this product/ }).first()).toBeVisible()
})

test('identity questions render with NON-empty refs (Atlas → Conflicts)', async ({ page, request }) => {
  // Deterministic on a cold load, unlike the Compose run card (a paused run
  // is not restored after a reload — a known, separately-tracked defect).
  // Same wire, same dialect the decide cards read: `proposals` with
  // `left_ref`/`right_ref`.
  const lakesRes = await request.get(`${API}/lakes`, { headers: DEV_HEADERS })
  const lakes = ((await lakesRes.json()).lakes ?? []) as Array<{ id: string }>
  test.skip(lakes.length === 0, 'No lake yet.')

  const recRes = await request.get(`${API}/lakes/${lakes[0].id}/reconciliation`, {
    headers: DEV_HEADERS,
  })
  const undecided = (((await recRes.json()).proposals ?? []) as Array<any>).filter(
    (p) => !p.decided,
  )
  test.skip(undecided.length === 0, 'No undecided identity questions right now.')

  await signInAsCreator(page)
  await page.getByText('MedAssist Clinical').first().click()
  await page.getByRole('link', { name: /^Atlas$/ }).first().click()
  await page.getByText(/Conflicts/i).first().click()
  // Every undecided pair must show BOTH sides — empty boxes beside a merge
  // decision are exactly the regression this test keeps dead.
  await expect(page.getByText(undecided[0].left_ref).first()).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText(undecided[0].right_ref).first()).toBeVisible()
})

test('rules workbench shows its three faces without an error note', async ({ page }) => {
  await signInAsCreator(page)
  await page.getByText('MedAssist Clinical').first().click()
  await page.getByRole('link', { name: /^Products$/ }).first().click()
  await page.getByText(/Clinical Support/).first().click()
  await page.getByRole('link', { name: /^Rules$/ }).first().click()
  await expect(page.getByText(/Rules you can ask/).first()).toBeVisible()
  for (const face of [/Rules & evaluate/, /Violations/, /Coverage/]) {
    await expect(page.getByText(face).first()).toBeVisible()
  }
})
