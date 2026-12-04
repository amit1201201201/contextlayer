# Business rules — People & Culture

Obligations the organisation holds itself to. Each states what must be true, who
owns it, the authority behind it, and what to do when it is breached.

Add each in **Atlas → Author → Business Rule**. Note that several of these are
also stated in the policy documents — that overlap is deliberate. The ontology
engine will draft them from the PDFs; authoring them here gives the *same* rule
a human owner and an authority chain, and lets you see the engine's version
reconciled against yours rather than duplicated.

---

## Salary must sit within the published grade range
**Rule.** An employee's annual base salary must be greater than or equal to the
minimum, and less than or equal to the maximum, of the published range for their
pay grade.

**Why.** A salary outside the range means either the range is wrong or the grade
is wrong. Both are pay-equity exposures.

**On breach.** Correct at the next payroll run, or re-grade the role.
**Authority:** Global Compensation Policy 2026 §1 · **Owner:** Head of Reward
**Severity:** error

---

## A pay increase requires a calibrated review
**Rule.** An annual-review pay increase may not be awarded unless the employee's
most recent performance review for the period is marked calibrated.

**Why.** An uncalibrated rating is one manager's opinion before moderation.
Paying against it embeds exactly the inconsistency calibration exists to remove.

**On breach.** Hold the increase until the review is calibrated.
**Authority:** Performance Review Guidelines · **Owner:** Chief People Officer
**Severity:** error

---

## A reviewer may not calibrate their own review
**Rule.** The employee recorded as `reviewer_employee_no` on a performance review
must not be the person who calibrates it.

**Why.** Separation of duties. The same person proposing and confirming a rating
is a control that does nothing.

**On breach.** Return the review for calibration by the department head.
**Authority:** Performance Review Guidelines · **Owner:** Chief People Officer
**Severity:** error

---

## Right to work must be verified before the first day
**Rule.** A right-to-work verification must be recorded before an employee's hire
date. Employment may not commence without it.

**Why.** Statutory. An unverified start is a compliance breach from day one, not
a paperwork gap to close later.

**On breach.** Suspend the start date until verification is recorded.
**Authority:** Recruitment and Onboarding SOP · **Owner:** Head of Talent
**Severity:** error

---

## Outstanding ratings are capped at ten per cent of a department
**Rule.** After calibration, no more than ten per cent of the rated employees in
a department may hold a rating of `outstanding`.

**Why.** A rating everybody receives distinguishes nobody, and it inflates the
bonus pool against a fixed budget.

**On breach.** Return to the department for re-calibration.
**Authority:** Performance Review Guidelines · **Owner:** Chief People Officer
**Severity:** warning

---

## A rehire must not reuse a previous employee number
**Rule.** An employee number that has been issued must never be reassigned,
including to the same person on rehire.

**Why.** Service history, payroll history and audit trails are keyed on the
number. Reuse silently merges two employment periods into one.

**On breach.** Issue a new number and link the records as the same person.
**Authority:** Recruitment and Onboarding SOP · **Owner:** Head of People Ops
**Severity:** error
