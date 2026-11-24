"use client";

import { Bell, LogOut, Menu } from "lucide-react";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/stores/auth";

export function TopBar({ onMenu }: { onMenu: () => void }) {
  const { user, logout } = useAuth();
  const router = useRouter();
  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-canvas/80 px-4 backdrop-blur">
      <Button variant="ghost" size="icon" className="lg:hidden" onClick={onMenu} aria-label="Open navigation">
        <Menu className="h-5 w-5" />
      </Button>
      <div className="flex-1" />
      {/* Live alert feed arrives with Phase 4 WebSocket alerts */}
      <Button variant="ghost" size="icon" aria-label="Notifications" title="Alerts arrive in Phase 4">
        <Bell className="h-4 w-4" />
      </Button>
      <span className="hidden text-xs text-muted sm:inline">{user?.email}</span>
      <Button
        variant="ghost"
        size="icon"
        aria-label="Sign out"
        onClick={async () => {
          await logout();
          router.replace("/login");
        }}
      >
        <LogOut className="h-4 w-4" />
      </Button>
    </header>
  );
}
