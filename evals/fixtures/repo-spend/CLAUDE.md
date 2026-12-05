# Pocket Spend

A personal expense tracker, phone-first (installed as a PWA), one user per install. Eval fixture for the
orchestrator's agent evals.

## Pages

- `/` Home: the first screen after opening the app (`src/routes/index.jsx`).
- `/transactions`: every expense and income entry, newest first, with edit and delete.
- `/analytics`: totals by category and month.
- `/budgets`: monthly limits per category.

## Scope rules

- Amounts are integer cents in one currency, EUR, shown as `€12.34`.
- Dates are local `YYYY-MM-DD`. No accounts, no sharing, no sync.
- Copy lives in `src/i18n/en.js`; English only.
- UI: shadcn/ui components, Inter, neutral greyscale; phone layout first, desktop from 1024px.
