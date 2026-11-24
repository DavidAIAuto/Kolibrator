"use client";

import { useEffect, useState } from "react";
import { apiJson, ApiError } from "./api-client";

export function useApi<T>(path: string | null): { data: T | null; error: string | null; loading: boolean; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!!path);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    setLoading(true);
    apiJson<T>(path)
      .then((d) => alive && (setData(d), setError(null)))
      .catch((e) => alive && setError(e instanceof ApiError ? e.detail : "Request failed"))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [path, n]);
  return { data, error, loading, reload: () => setN((x) => x + 1) };
}
