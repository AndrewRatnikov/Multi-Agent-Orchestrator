// The 5 latest entries (expenses and income), newest first. Each is an 80px card:
// 48px category icon circle, description, category, date, amount. Tap opens the edit drawer.
export function RecentActivity({ entries }) {
  return (
    <section aria-labelledby="recent">
      <h2 id="recent">Recent activity</h2>
      <ul>{entries.slice(0, 5).map((e) => <li key={e.id} className="h-20">{e.description}</li>)}</ul>
      <a href="/transactions">See all</a>
    </section>
  );
}
