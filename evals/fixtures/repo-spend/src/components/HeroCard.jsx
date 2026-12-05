// With a budget: Left to spend this month + per day, then the pace line.
// Without a budget: Income / Expenses / Net for the month and a "Set up a budget" link.
export function HeroCard({ summary }) { return <section>{summary.leftToSpend}</section>; }
