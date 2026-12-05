"use client";

import { Loader2 } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useAuth } from "@/stores/auth";
import { Logo } from "./Logo";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";

const PUBLIC_ROUTES = ["/login", "/register"];
// Open to everyone: signed-in users see them inside the app, visitors get a public header.
const OPEN_ROUTES = ["/live"];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { status, bootstrap } = useAuth();
  const [navOpen, setNavOpen] = useState(false);
  const isPublic = PUBLIC_ROUTES.includes(pathname);
  const isOpen = OPEN_ROUTES.includes(pathname);

  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  useEffect(() => {
    if (status === "anonymous" && !isPublic && !isOpen) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
    if (status === "authenticated" && isPublic) router.replace("/");
  }, [status, isPublic, isOpen, pathname, router]);

  if (isPublic) return <>{children}</>;

  if (isOpen && status !== "authenticated") {
    return (
      <div className="min-h-screen">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-canvas/80 px-4 backdrop-blur">
          <Logo className="h-14" />
          <div className="flex-1" />
          <Link href={`/login?next=${encodeURIComponent(pathname)}`} className="rounded-md border border-border px-3 py-1.5 text-sm hover:bg-surface-hover">
            Sign in
          </Link>
          <Link href="/register" className="rounded-md bg-brand px-3 py-1.5 text-sm font-medium text-black hover:bg-brand/90">
            Create account
          </Link>
        </header>
        <main className="mx-auto max-w-6xl p-4 lg:p-6">{children}</main>
      </div>
    );
  }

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
