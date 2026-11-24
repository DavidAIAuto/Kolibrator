import { cn } from "@/lib/utils";

export function Segmented<T extends string>({ options, value, onChange }: { options: readonly T[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="inline-flex rounded-md border border-border bg-canvas p-0.5">
      {options.map((o) => (
        <button
          key={o}
          onClick={() => onChange(o)}
          className={cn("num rounded px-3 py-1 text-xs transition-colors", o === value ? "bg-brand text-black" : "text-muted hover:text-fg")}
        >
          {o}
        </button>
      ))}
    </div>
  );
}
