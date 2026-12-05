// Home (`/`). Sections render top to bottom on phone; desktop is a 3-column grid (main spans 2).
import { InstallHintCard, BackupReminderBanner } from '../components/Banners.jsx';
import { HeroCard } from '../components/HeroCard.jsx';
import { BudgetWatch } from '../components/BudgetWatch.jsx';
import { UpcomingRecurring } from '../components/UpcomingRecurring.jsx';
import { QuickAdd } from '../components/QuickAdd.jsx';
import { RecentActivity } from '../components/RecentActivity.jsx';

export default function Home({ summary, budgets, recurring, recent }) {
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <InstallHintCard />
      <BackupReminderBanner />
      {/* side column: Left to spend + per day (or Income / Expenses / Net without a budget), pace line */}
      <HeroCard summary={summary} />
      {/* up to 5 categories with a progress bar against their limit */}
      <BudgetWatch budgets={budgets} />
      {/* recurring entries due today and in the next 7 days, each with Add / Skip */}
      <UpcomingRecurring items={recurring} />
      {/* main column: Repeat last chips + amount, category select, description, date, Save */}
      <QuickAdd />
      {/* the 5 latest entries as 80px cards with a 48px category icon; tap opens the edit drawer */}
      <RecentActivity entries={recent} />
    </div>
  );
}
