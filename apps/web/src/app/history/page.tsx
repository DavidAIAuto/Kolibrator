import { PhasePlaceholder } from "@/components/layout/PhasePlaceholder";

export default function HistoryPage() {
  return (
    <PhasePlaceholder
      title="Historical Analysis"
      description="Replay any past prediction exactly as it was issued."
      phase={3}
      planned={[
        "Snapshot replay from stored evidence packs",
        "Outcome vs forecast comparison",
      ]}
    />
  );
}
