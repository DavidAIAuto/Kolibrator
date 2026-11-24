import { PhasePlaceholder } from "@/components/layout/PhasePlaceholder";

export default function SettingsPage() {
  return (
    <PhasePlaceholder
      title="Settings"
      description="Account, notifications and integrations."
      phase={4}
      planned={[
        "Notification channels and cooldowns",
        "Telegram pairing",
        "Timezone",
      ]}
    />
  );
}
