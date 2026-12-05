/**
 * Fetch wrapper with bearer auth + one-shot silent refresh.
 * Access token lives in memory only (Zustand); the refresh token is an httpOnly
 * cookie scoped to /api/v1/auth, so it is sent only via `credentials: "include"`.
 */
import type { TokenResponse } from "./api-types";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public code?: string,
  ) {
    super(detail);
  }
}

type TokenAccess = {
  get: () => string | null;
  set: (token: string | null) => void;
};

let tokens: TokenAccess = { get: () => null, set: () => undefined };
export function bindTokenStore(t: TokenAccess): void {
  tokens = t;
}

let refreshInFlight: Promise<string | null> | null = null;

export async function refreshAccessToken(): Promise<string | null> {
  refreshInFlight ??= (async () => {
    try {
      const res = await fetch(`${API_URL}/api/v1/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) {
        tokens.set(null);
        return null;
      }
      const body = (await res.json()) as TokenResponse;
      tokens.set(body.access_token);
      return body.access_token;
    } catch {
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

async function toApiError(res: Response): Promise<ApiError> {
  let detail = res.statusText || "Request failed";
  let code: string | undefined;
  try {
    const body = await res.json();
    if (typeof body.detail === "string") detail = body.detail;
    else if (Array.isArray(body.detail))
      detail = body.detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, "")).join("; ");
    code = body.code;
  } catch {
    /* non-JSON body */
  }
  return new ApiError(res.status, detail, code);
}

export async function apiFetch(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const token = tokens.get();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, headers, credentials: "include" });
  } catch {
    throw new ApiError(0, "Can't connect to KOLIBRATOR right now. Check your internet connection and try again in a moment.");
  }
  if (res.status === 401 && retry && !path.startsWith("/api/v1/auth/")) {
    if (await refreshAccessToken()) return apiFetch(path, init, false);
  }
  if (!res.ok) throw await toApiError(res);
  return res;
}

export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await apiFetch(path, init);
  return (res.status === 204 ? undefined : await res.json()) as T;
}
