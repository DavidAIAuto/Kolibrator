import {
  Bot,
  CandlestickChart,
  Gauge,
  History,
  LayoutDashboard,
  LineChart,
  ListChecks,
  Radio,
  Settings,
  Target,
  Trophy,
  Wallet,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  group: "Intelligence" | "Research" | "Portfolio" | "System";
}

export const NAV: NavItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard, group: "Intelligence" },
  { href: "/forex", label: "Forex", icon: CandlestickChart, group: "Intelligence" },
  { href: "/stocks", label: "Stocks", icon: LineChart, group: "Intelligence" },
  { href: "/sports", label: "Sports", icon: Trophy, group: "Intelligence" },
  { href: "/live", label: "Live goals", icon: Radio, group: "Intelligence" },
  { href: "/assistant", label: "AI Assistant", icon: Bot, group: "Research" },
  { href: "/predictions", label: "Predictions", icon: Target, group: "Research" },
  { href: "/history", label: "Historical Analysis", icon: History, group: "Research" },
  { href: "/watchlists", label: "Watchlists", icon: ListChecks, group: "Portfolio" },
  { href: "/paper-trading", label: "Paper Trading", icon: Wallet, group: "Portfolio" },
  { href: "/performance", label: "Performance", icon: Gauge, group: "Portfolio" },
  { href: "/settings", label: "Settings", icon: Settings, group: "System" },
];

export const NAV_GROUPS = ["Intelligence", "Research", "Portfolio", "System"] as const;
