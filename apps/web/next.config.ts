import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV !== "production";

// On Vercel the API address must be set explicitly: the localhost fallback would make
// every visitor's browser call its own computer ("can't connect" on sign-in). Failing the
// build makes the missing setting obvious in the deployment log.
if (process.env.VERCEL && !process.env.NEXT_PUBLIC_API_URL) {
  throw new Error(
    "NEXT_PUBLIC_API_URL is not set. In Vercel → Project → Settings → Environment Variables, " +
      "set it to your API's public https:// address, then redeploy.",
  );
}
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// Content Security Policy: scripts and styles only from this origin (dev needs eval for
// fast refresh), network calls only to this origin and the KOLIBRATOR API.
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  `connect-src 'self' ${API_URL}${isDev ? " ws: http://localhost:*" : ""}`,
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
].join("; ");

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
