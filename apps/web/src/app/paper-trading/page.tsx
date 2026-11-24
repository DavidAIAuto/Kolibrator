import { PhasePlaceholder } from "@/components/layout/PhasePlaceholder";

export default function PaperTradingPage() {
  return (
    <PhasePlaceholder
      title="Paper Trading & Betting"
      description="Simulated execution against internal ledgers only."
      phase={5}
      planned={[
        "FX / stock order ticket with spread, slippage and SL/TP",
        "Equity curve",
        "Quarter-Kelly virtual sports bets with CLV tracking",
      ]}
    />
  );
}
