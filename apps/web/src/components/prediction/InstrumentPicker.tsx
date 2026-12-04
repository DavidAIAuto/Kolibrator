"use client";

import { ChevronsUpDown, Loader2, Search } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import type { InstrumentOut } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/**
 * Searchable instrument combobox. Empty query → the core watchlist; typing searches the
 * full listing server-side (thousands of stocks, ~290 FX pairs), debounced.
 */
export function InstrumentPicker({
  domain,
  value,
  onChange,
  placeholder,
}: {
  domain: "STOCK" | "FOREX";
  value: string;
  onChange: (symbol: string) => void;
  placeholder: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [active, setActive] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listId = useId();

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query.trim()), 200);
    return () => clearTimeout(t);
  }, [query]);

  const path = open
    ? `/api/v1/instruments?domain=${domain}&limit=50${debounced ? `&q=${encodeURIComponent(debounced)}` : ""}`
    : null;
  const { data, loading } = useApi<InstrumentOut[]>(path);
  const items = data ?? [];

  useEffect(() => {
    setActive(0);
  }, [debounced]);

  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  function choose(symbol: string) {
    onChange(symbol);
    setOpen(false);
    setQuery("");
  }

  function onKey(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setActive((i) => Math.min(i + 1, Math.max(items.length - 1, 0)));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (items[active]) choose(items[active].symbol);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  }

  return (
    <div ref={boxRef} className="relative w-full sm:w-80">
      <div className="flex h-9 items-center gap-2 rounded-md border border-border bg-canvas px-2 focus-within:ring-2 focus-within:ring-brand/60">
        <Search className="h-3.5 w-3.5 shrink-0 text-muted" />
        <input
          ref={inputRef}
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && items[active] ? `${listId}-${active}` : undefined}
          aria-label={placeholder}
          value={open ? query : value}
          placeholder={placeholder}
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            setQuery(e.target.value);
            setOpen(true);
          }}
          onKeyDown={onKey}
          className="num h-full min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted/60"
        />
        {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin text-muted" /> : <ChevronsUpDown className="h-3.5 w-3.5 text-muted" />}
      </div>
      {open && (
        <ul
          id={listId}
          role="listbox"
          className="absolute z-50 mt-1 max-h-80 w-full overflow-y-auto rounded-md border border-border bg-surface py-1 shadow-xl"
        >
          {!debounced && <li className="px-3 py-1 text-[10px] uppercase tracking-wider text-muted/70">Watchlist · type to search all</li>}
          {items.map((it, i) => (
            <li
              key={it.symbol}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={it.symbol === value}
              onMouseDown={(e) => {
                e.preventDefault();
                choose(it.symbol);
              }}
              onMouseEnter={() => setActive(i)}
              className={cn(
                "flex cursor-pointer items-baseline gap-2 px-3 py-1.5 text-sm",
                i === active && "bg-surface-hover",
                it.symbol === value && "text-brand",
              )}
            >
              <span className="num shrink-0 font-medium">{it.symbol}</span>
              <span className="truncate text-xs text-muted">{it.display_name}</span>
            </li>
          ))}
          {!loading && items.length === 0 && <li className="px-3 py-2 text-sm text-muted">No match for “{debounced}”.</li>}
        </ul>
      )}
    </div>
  );
}
