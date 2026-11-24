"use client";

import { Loader2 } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { useAuth } from "@/stores/auth";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";

const PUBLIC_ROUTES = ["/login", "/register"];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { status, bootstrap } = useAuth();
  const [navOpen, setNavOpen] = useState(false);
  const isPublic = PUBLIC_ROUTES.includes(pathname);

  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  useEffect(() => {
    if (status === "anonymous" && !isPublic) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
    if (status === "authenticated" && isPublic) router.replace("/");
  }, [status, isPublic, pathname, router]);

  if (isPublic) return <>{children}</>;

  if (status !== "authenticated") {
    return (
      <div className="grid min-h-screen place-items-center text-muted">
        <Loader2 className="h-5 w-5 animate-spin" aria-label="Loading session" />
      </div>
    );
  }

  return (
    <div className="flex min-h-screen">
      <Sidebar open={navOpen} onNavigate={() => setNavOpen(false)} />
      {navOpen && (
        <div className="fixed inset-0 z-30 bg-black/60 lg:hidden" onClick={() => setNavOpen(false)} aria-hidden />
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onMenu={() => setNavOpen(true)} />
        <main className="flex-1 p-4 lg:p-6">{children}</main>
      </div>
    </div>
  );
}
