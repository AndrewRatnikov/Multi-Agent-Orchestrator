// Inline add form on Home. Expense only; income is added on /transactions.
export function QuickAdd() {
  return (
    <section aria-labelledby="quick-add">
      <h2 id="quick-add">Quick add</h2>
      {/* RepeatLastChips: the last 3 distinct entries, one tap adds them again for today */}
      <form>
        <input name="amount" inputMode="decimal" />
        <select name="category" />
        <input name="description" />
        <input name="date" type="date" />
        <button type="submit">Save</button>
      </form>
    </section>
  );
}
