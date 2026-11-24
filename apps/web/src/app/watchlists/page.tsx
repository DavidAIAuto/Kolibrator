import { PhasePlaceholder } from "@/components/layout/PhasePlaceholder";

export default function WatchlistsPage() {
  return (
    <PhasePlaceholder
      title="Watchlists"
      description="Track instruments and configure alert rules."
      phase={4}
      planned={[
        "Watchlist CRUD",
        "Rule-based alerts with Redis cooldowns",
        "In-app, email and Telegram delivery",
      ]}
    />
  );
}
