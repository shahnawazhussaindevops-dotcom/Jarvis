import { fileURLToPath } from "node:url";

// The Lambda build pre-renders the UI into out/. It writes to its own distDir so it never
// touches the .next folder that a running `next dev` server uses.
const isStaticExport = process.env.JARVIS_STATIC_EXPORT === "1";
// Vercel supplies its own Next.js runtime. Keep the standalone bundle for EKS and Lambda, but do not
// force standalone output when Vercel is building the same frontend.
const isVercel = process.env.VERCEL === "1";

/** @type {import('next').NextConfig} */
const nextConfig = {
  // Standalone output keeps the EKS image small: .next/standalone plus static assets.
  output: isStaticExport ? "export" : isVercel ? undefined : "standalone",
  distDir: isStaticExport ? ".next-export" : ".next",
  // Pin file tracing to this package so an unrelated lockfile higher up the tree is ignored.
  outputFileTracingRoot: fileURLToPath(new URL(".", import.meta.url)),
  reactStrictMode: true,
  poweredByHeader: false,
  // The dev-tools badge sits bottom-left by default, over the sidebar Collapse control. Move it out of the way.
  devIndicators: { position: "bottom-right" },
  // Lint runs in CI through `npm run typecheck`. Next's own lint pass is skipped so builds stay deterministic.
  eslint: { ignoreDuringBuilds: true },
};

export default nextConfig;
