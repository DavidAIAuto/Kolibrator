import { cn } from "@/lib/utils";

/** KOLIBRATOR mark: a K whose upper arm tapers like a hummingbird's beak. Same geometry as app/icon.svg. */
export function LogoMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={cn("h-7 w-7 shrink-0", className)} aria-hidden>
      <rect width="64" height="64" rx="14" className="fill-brand" />
      <g className="fill-canvas">
        <rect x="15" y="13" width="10" height="38" rx="1.5" />
        <path d="M25 23.5 L55 9 L25 39.5 Z" />
        <path d="M27 35 L35 28 L51.5 51 L40.5 51 Z" />
      </g>
    </svg>
  );
}

export function Logo({ className, markClassName }: { className?: string; markClassName?: string }) {
  return (
    <div className={cn("flex items-center gap-2", className)}>
      <LogoMark className={markClassName} />
      <span className="text-sm font-semibold tracking-[0.18em]">KOLIBRATOR</span>
    </div>
  );
}
