"use client";

import { create } from "zustand";
import { apiJson, bindTokenStore, refreshAccessToken } from "@/lib/api-client";
import type { LoginRequest, RegisterRequest, TokenResponse, UserPublic } from "@/lib/api-types";

type Status = "unknown" | "authenticated" | "anonymous";

// Non-sensitive hint that this browser holds a refresh cookie. Lets anonymous visitors skip
// the silent refresh, which would otherwise 401 and show up as a console error.
const SESSION_HINT = "kolibrator.session";
const hint = {
  has: () => typeof window !== "undefined" && window.localStorage.getItem(SESSION_HINT) === "1",
  set: (on: boolean) => {
    if (typeof window === "undefined") return;
    if (on) window.localStorage.setItem(SESSION_HINT, "1");
    else window.localStorage.removeItem(SESSION_HINT);
  },
};

interface AuthState {
  accessToken: string | null;
  user: UserPublic | null;
  status: Status;
  bootstrap: () => Promise<void>;
  login: (body: LoginRequest) => Promise<void>;
  register: (body: RegisterRequest) => Promise<void>;
  logout: () => Promise<void>;
  setTimezone: (tz: string) => void;
}

export const useAuth = create<AuthState>((set, get) => ({
  accessToken: null,
  user: null,
  status: "unknown",

  setTimezone: (tz) => {
    const u = get().user;
    if (u) set({ user: { ...u, timezone: tz } });
  },

  // On page load: exchange the httpOnly refresh cookie for an access token.
  bootstrap: async () => {
    if (get().status === "authenticated") return;
    if (!hint.has()) {
      set({ status: "anonymous", user: null });
      return;
    }
    const token = await refreshAccessToken();
    if (!token) {
      hint.set(false);
      set({ status: "anonymous", user: null });
      return;
    }
    try {
      const user = await apiJson<UserPublic>("/api/v1/auth/me");
      set({ user, status: "authenticated" });
    } catch {
      hint.set(false);
      set({ status: "anonymous", user: null, accessToken: null });
    }
  },

  login: async (body) => {
    const tok = await apiJson<TokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    });
    set({ accessToken: tok.access_token });
    hint.set(true);
    const user = await apiJson<UserPublic>("/api/v1/auth/me");
    set({ user, status: "authenticated" });
  },

  register: async (body) => {
    await apiJson<UserPublic>("/api/v1/auth/register", {
      method: "POST",
      body: JSON.stringify(body),
    });
    await get().login({ email: body.email, password: body.password });
  },

  logout: async () => {
    try {
      await apiJson<void>("/api/v1/auth/logout", { method: "POST" });
    } finally {
      hint.set(false);
      set({ accessToken: null, user: null, status: "anonymous" });
    }
  },
}));

bindTokenStore({
  get: () => useAuth.getState().accessToken,
  set: (t) => useAuth.setState({ accessToken: t }),
});
