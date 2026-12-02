import type { NextConfig } from "next";

// The console talks to the FastAPI backend through same-origin rewrites. API_URL is read at build time
// (docker compose passes http://api:8710); local `next dev` defaults to the host API.
const API_URL = process.env.API_URL || "http://localhost:8710";

const config: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  experimental: { proxyTimeout: 300_000 },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${API_URL}/api/:path*` },
      { source: "/media/:path*", destination: `${API_URL}/media/:path*` },
      { source: "/health", destination: `${API_URL}/health` },
    ];
  },
};

export default config;
