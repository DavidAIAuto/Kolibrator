"use client";

import { create } from "zustand";
import { apiJson, bindTokenStore, refreshAccessToken } from "@/lib/api-client";
import type { LoginRequest, RegisterRequest, TokenResponse, UserPublic } from "@/lib/api-types";

type Status = "unknown" | "authenticated" | "anonymous";

interface AuthState {
  accessToken: string | null;
  user: UserPublic | null;
  status: Status;
  bootstrap: () => Promise<void>;
  login: (body: LoginRequest) => Promise<void>;
  register: (body: RegisterRequest) => Promise<void>;
  logout: () => Promise<void>;
}

export const useAuth = create<AuthState>((set, get) => ({
  accessToken: null,
  user: null,
  status: "unknown",

  // On page load: exchange the httpOnly refresh cookie for an access token.
  bootstrap: async () => {
    if (get().status === "authenticated") return;
    const token = await refreshAccessToken();
    if (!token) {
      set({ status: "anonymous", user: null });
      return;
    }
    try {
      const user = await apiJson<UserPublic>("/api/v1/auth/me");
      set({ user, status: "authenticated" });
    } catch {
      set({ status: "anonymous", user: null, accessToken: null });
    }
  },

  login: async (body) => {
    const tok = await apiJson<TokenResponse>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    });
    set({ accessToken: tok.access_token });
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
      set({ accessToken: null, user: null, status: "anonymous" });
    }
  },
}));

bindTokenStore({
  get: () => useAuth.getState().accessToken,
  set: (t) => useAuth.setState({ accessToken: t }),
});
