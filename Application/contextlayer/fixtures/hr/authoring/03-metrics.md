# Metrics — People & Culture

Numbers the business runs on. Each names what it means in business terms and how
it is computed. A ratio names its numerator and denominator separately, because
a ratio whose halves are not stated cannot be audited.

Add each in **Atlas → Author → Metric**. The formula field previews live against
the source, so you will see the number before you save it.

---

## Headcount
**Means.** How many people are employed on a given date.
**Type:** simple · **Unit:** count · **Grain:** month
**Formula.** `COUNT(employees WHERE termination_date IS NULL OR termination_date >= period_end)`
**Dimensions:** department, location, employment_type
**Measures:** Employee

---

## Voluntary Attrition Rate
**Means.** The share of the workforce who chose to leave in the period.
**Type:** ratio · **Unit:** percent · **Grain:** quarter
**Numerator.** `COUNT(employees with a termination_date in the period, voluntary)`
**Denominator.** `AVG(headcount over the period)`
**Dimensions:** department, location
**Measures:** Employee

---

## Regretted Attrition Rate
**Means.** The share of leavers the organisation would have preferred to keep.
**Type:** ratio · **Unit:** percent · **Grain:** quarter
**Numerator.** `COUNT(voluntary leavers whose last calibrated rating is meets or better)`
**Denominator.** `COUNT(voluntary leavers in the period)`
**Dimensions:** department
**Measures:** Employee

---

## Average Compa-Ratio
**Means.** How the organisation pays relative to the midpoint of its own ranges.
**Type:** simple · **Unit:** ratio · **Grain:** month
**Formula.** `AVG(base_salary / grade_midpoint)`
**Dimensions:** grade, department, location
**Measures:** Pay Grade

---

## Absence Rate
**Means.** The share of available working days lost to absence.
**Type:** ratio · **Unit:** percent · **Grain:** month
**Numerator.** `SUM(days_taken WHERE absence_type is not annual_leave)`
**Denominator.** `SUM(working_days_available)`
**Dimensions:** absence_type, department
**Measures:** Employee

---

## Manager Span of Control
**Means.** How many people a manager directly manages, on average.
**Type:** simple · **Unit:** count · **Grain:** month
**Formula.** `COUNT(employees) / COUNT(DISTINCT manager_employee_no)`
**Dimensions:** department, location
**Measures:** Employee
