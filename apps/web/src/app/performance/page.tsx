import { PhasePlaceholder } from "@/components/layout/PhasePlaceholder";

export default function PerformancePage() {
  return (
    <PhasePlaceholder
      title="Prediction Performance"
      description="Out-of-sample calibration and accuracy."
      phase={3}
      planned={[
        "Reliability diagram and ECE",
        "Brier (multi-class sum, range 0–2), log loss, directional accuracy",
        "Slicing by domain, horizon, model version and regime",
      ]}
    />
  );
}
