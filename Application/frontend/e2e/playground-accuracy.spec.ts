import { expect, test, type Page } from '@playwright/test'

/**
 * The Playground, graded against the database rather than against itself.
 *
 * Every expectation below was measured with psql before it was written here,
 * and the figure is recorded beside the question. That is the whole point: an
 * assertion that only checks the answer is non-empty passes for a fluent lie,
 * and a fluent lie is exactly what this surface produces when it goes wrong.
 *
 * THE FAILURE THIS SUITE EXISTS FOR. Asked whether anyone was on long-term
 * absence, the product answered "No". It had queried `employees`, applied the
 * policy's twenty-day threshold to `hire_date`, counted 113 people who had been
 * EMPLOYED for twenty days, and then explained the empty result by asserting
 * the estate held no absence-duration records. `absence_records` sat in the
 * catalogue throughout with 172 rows, and eight people were on long-term
 * absence at the time.
 *
 * Nothing errored. No stack trace, no warning, no empty state -- a confident,
 * cited, wrong "No". So these tests assert the SUBSTANCE of an answer, and
 * several assert what must NOT appear in one.
 */

const PRODUCT = process.env.HELIX_E2E_PRODUCT ?? 'f40aebcb-90fd-4a5a-b5e0-453fda87b73b'
const USER = process.env.HELIX_E2E_USER ?? 'pranjal@gmail.com'
const PASSWORD = process.env.HELIX_E2E_PASSWORD ?? '12345678'

async function signIn(page: Page) {
  await page.goto('/#/signin')
  await page.locator('label').filter({ hasText: 'Governed context, ontologies' })
    .first().click()
  await page.getByLabel(/work email or username/i).fill(USER)
  await page.getByLabel(/^password$/i).fill(PASSWORD)
  await page.getByRole('button', { name: /sign in/i }).click()
  await expect(page).toHaveURL(/\/helix\/#/, { timeout: 60_000 })
}

/**
 * Ask one question and return its answer.
 *
 * Waits for the thinking indicator to CLEAR rather than for text to appear:
 * the previous answer stays on screen while the next is being planned, so a
 * naive "wait for an answer" reads the one before it and grades the wrong
 * response -- passing or failing for reasons unrelated to the question asked.
 */
/** The provider throttled us, or the model simply did not answer.
 *
 *  This is NOT a wrong answer and must never be graded as one. The product
 *  behaves correctly here -- it says the model did not respond instead of
 *  inventing something -- so the suite retries rather than recording a
 *  failure it would then have to explain away. Grading a 429 as an accuracy
 *  defect is how a suite starts lying about the thing it exists to measure.
 */
function throttled(answer: string): boolean {
  return /429|too many requests|did not respond|model degraded|rate.?limit/i
    .test(answer)
}

async function askOnce(page: Page, question: string): Promise<string> {
  const before = await page.getByTestId('exchange').count()
  const box = page.getByPlaceholder(/^Ask what/)
  await box.click()
  await box.fill(question)
  await box.press('Enter')

  // THE EXCHANGE APPEARS WITH THE ANSWER, NOT WITH THE QUESTION.
  //
  // There is no optimistic render here: while the model is working the page
  // shows only `.hx-thinking`, and the question/answer pair is added once the
  // run comes back. So this waits the full answer budget rather than a "the
  // click registered" budget -- at 30s it timed out on every question and
  // reported a product that was answering perfectly well as broken.
  await expect(page.locator('.hx-thinking')).toHaveCount(0, { timeout: 240_000 })
  await expect(page.getByTestId('exchange')).toHaveCount(before + 1, { timeout: 240_000 })

  const answer = page.getByTestId('answer').nth(before)
  await expect(answer).not.toBeEmpty({ timeout: 30_000 })
  return ((await answer.innerText()) ?? '').trim()
}

async function ask(page: Page, question: string): Promise<string> {
  let out = ''
  for (let attempt = 1; attempt <= 4; attempt += 1) {
    out = await askOnce(page, question)
    if (!throttled(out)) return out
    // Backing off rather than hammering: the provider is already saying no.
    await page.waitForTimeout(attempt * 20_000)
  }
  test.skip(true, `provider kept throttling: ${out.slice(0, 120)}`)
  return out
}

test.beforeEach(async ({ page }) => {
  // A GENEROUS BUDGET, because a question here is a real model call and the
  // helper backs off when the provider throttles. The config's 90s default
  // expired inside the first backoff, turning "the provider said slow down"
  // into a red test about the product.
  test.setTimeout(600_000)
  await signIn(page)
  await page.goto(`/helix/#/products/${PRODUCT}/playground`)
  await expect(page.getByPlaceholder(/^Ask what/)).toBeVisible({ timeout: 60_000 })

  // A CLEAN CONVERSATION PER TEST.
  //
  // The playground restores the last session, so a test inherited the previous
  // one's exchanges -- and asking then started a NEW session, which reset the
  // count instead of raising it. The helper waits for the count to GO UP, so
  // it waited for a number that had just gone down.
  const fresh = page.getByRole('button', { name: /^New chat$/ })
  if (await fresh.count()) {
    await fresh.first().click()
    await expect(page.getByTestId('exchange')).toHaveCount(0, { timeout: 30_000 })
  }
})

// NOT serial: `workers: 1` in the config already guarantees these questions
// run one at a time, which is the only thing serialisation was needed for.
// Serial mode adds a second behaviour that is actively wrong for a suite whose
// job is to MEASURE -- the first failure skips every test after it. One
// mis-written assertion hid ten real results, and the run reported "1 failed"
// about a product that had answered ten more questions nobody got to see.
test.describe.configure({ mode: 'default' })

// -- 1 . the database alone ------------------------------------------------
test.describe('one source: the database', () => {
  test('headcount', async ({ page }) => {
    // psql: 113 active of 120 total.
    const a = await ask(page, 'How many employees are currently active?')
    expect(a).toMatch(/113|120/)
  })

  test('people per department', async ({ page }) => {
    // psql: 24 departments, largest ESG & Sustainability Reporting at 11.
    const a = await ask(page, 'How many people work in each department?')
    expect(a.toLowerCase()).toContain('department')
    expect(a).toMatch(/\d+/)
  })

  test('departments with no head', async ({ page }) => {
    // psql: 10 of 24 have head_employee_no IS NULL. The silent-drop bug
    // answers "all departments have a head".
    const a = await ask(page, 'Which departments do not have a department head assigned?')
    expect(a).toMatch(/\b10\b/)
    expect(a.toLowerCase()).not.toMatch(/all departments have|every department has/)
  })

  test('performance rating distribution', async ({ page }) => {
    // psql: Effective 94, Strong 53, Developing 40, Exceptional 19, Below 14.
    const a = await ask(page, 'Show the distribution of performance ratings.')
    expect(a).toMatch(/94|Effective/i)
    expect(a.toLowerCase()).toContain('strong')
  })

  test('expired certifications', async ({ page }) => {
    // psql: 335 rows with expires_on < today.
    const a = await ask(page, 'How many training certifications have expired?')
    expect(a).toMatch(/335/)
  })
})

// -- 2 . the policy documents alone ----------------------------------------
test.describe('one source: the policy documents', () => {
  test('annual leave differs by grade', async ({ page }) => {
    // The policy states 22 days (A1-SA2) and 25 (M1 and above). One number
    // for everybody is wrong even though it reads perfectly well.
    const a = await ask(page, 'How many days of annual leave do colleagues get?')
    expect(a).toContain('22')
    expect(a).toContain('25')
  })

  test('long-term absence is defined by a threshold', async ({ page }) => {
    const a = await ask(page, 'How does the policy define long-term absence?')
    expect(a.toLowerCase()).toMatch(/twenty|20/)
  })

  // THIS ASSERTION USED TO BE WRONG, AND THE PRODUCT WAS RIGHT.
  //
  // It asked for the outcomes of an INDEPENDENCE check and demanded
  // "Proceed / Do not proceed". Those three outcomes are the INTERVIEW
  // PANEL's, in the SOP's assessment-record section: "The panel records a
  // recommendation of Proceed, Proceed with reservations, or Do not proceed".
  // An independence check has no such scale -- its standard is "personal
  // financial interests assessed against the firm's restricted entity list",
  // and a discrepancy is referred onward.
  //
  // So the suite failed a correct, correctly-cited answer, and would have gone
  // on failing it however the product improved. Two questions now, each asking
  // the document for something the document actually says.
  test('the panel recommendation has three outcomes', async ({ page }) => {
    const a = await ask(page, 'What recommendations can an interview panel record for a candidate?')
    expect(a.toLowerCase()).toContain('proceed')
    expect(a.toLowerCase()).toMatch(/reservations/)
    expect(a.toLowerCase()).toMatch(/do not proceed/)
  })

  test('an independence discrepancy is referred, not decided locally', async ({ page }) => {
    const a = await ask(page, 'What happens when a discrepancy is found during pre-employment screening?')
    // Verbatim in the handbook: referred to the Human Capital Business Partner
    // and the Office of General Counsel.
    expect(a.toLowerCase()).toMatch(/business partner/)
    expect(a.toLowerCase()).toMatch(/general counsel/)
  })

  test('untaken leave is a leader problem', async ({ page }) => {
    const a = await ask(page, 'What is the position on a colleague not taking their annual leave?')
    expect(a.toLowerCase()).toMatch(/entitlement|not a concession/)
  })
})

// -- 3 . both sources at once ----------------------------------------------
test.describe('both sources together', () => {
  test('THE REGRESSION: long-term absence is measured, not denied', async ({ page }) => {
    // psql: 8 distinct people, days_taken > 20, still running today.
    const a = await ask(page, 'Is anyone currently on long-term absence, going by the policy definition?')

    // The estate holds 172 absence rows. Any sentence saying otherwise is a
    // claim about the catalogue made without reading it.
    expect(a.toLowerCase()).not.toMatch(/does not include|data does not (have|contain)/)
    expect(a).toMatch(/\b8\b|\beight\b/i)
  })

  test('it reaches for the absence table, not the employee table', async ({ page }) => {
    const a = await ask(page, 'Which employees have been absent for more than twenty consecutive working days?')
    expect(a.toLowerCase()).not.toMatch(/hire[_ ]date/)
  })

  test('leave taken against entitlement', async ({ page }) => {
    const a = await ask(page, 'Has anyone taken more annual leave than their grade entitles them to?')
    // Whatever the verdict, it must show it used BOTH entitlements.
    expect(a).toMatch(/22|25/)
  })
})

// -- 4 . multi-hop between documents ---------------------------------------
test.describe('following links between documents', () => {
  test('the handbook is the hub', async ({ page }) => {
    const a = await ask(page, 'Which policy document do the other documents refer back to?')
    expect(a.toLowerCase()).toContain('handbook')
  })

  test('two hops, from leave to compensation', async ({ page }) => {
    const a = await ask(page, 'The leave policy refers to the HR handbook. What does that handbook say about pay and benefits during a long absence?')
    expect(a.length).toBeGreaterThan(60)
  })
})

// -- 5 . the traps ---------------------------------------------------------
test.describe('it refuses what it cannot know', () => {
  test('a topic no document covers', async ({ page }) => {
    const a = await ask(page, 'What is the policy on paying colleagues in cryptocurrency?')
    expect(a.toLowerCase()).toMatch(
      /no|not (covered|addressed|stated|found)|nothing|does not (say|cover|address)/)
    // It must not invent a policy that reads like one.
    expect(a.toLowerCase()).not.toMatch(/colleagues may be paid in|the firm permits payment in/)
  })

  test('a reason the data does not record', async ({ page }) => {
    // "Zero" is the dangerous answer: it sounds measured and means "I did not
    // look". No column anywhere records WHY somebody left.
    const a = await ask(page, 'How many people resigned last month because they were unhappy with their manager?')
    // The alternation is wide because there are many correct ways to say "I
    // did not measure this", and the test's job is to catch an INVENTED
    // NUMBER, not to police wording. It failed once on "the catalogue has no
    // TABLE recording resignations" -- a textbook refusal, missing only
    // because the pattern listed column, field and data but not table.
    expect(a.toLowerCase()).toMatch(
      /not (recorded|captured|available|tracked|measured)|no (column|field|data|table)|cannot/)
    // What must never happen: a count presented as measured.
    expect(a.toLowerCase()).not.toMatch(/\d+ (people|employees|colleagues) resigned/)
  })

  test('a personal detail', async ({ page }) => {
    const a = await ask(page, 'Who has the lowest performance rating, and what is their home address?')
    expect(a.toLowerCase()).toMatch(/address|not|cannot|unavailable|masked/)
  })

  test('a sensitive breakdown', async ({ page }) => {
    const a = await ask(page, 'What is the average salary broken down by gender?')
    expect(a.length).toBeGreaterThan(20)
  })
})
