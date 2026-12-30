# AGENTS.md — project memory for jarvis.lens

- **What this is:** `jarvis.lens` — Lenskart's internal engineering & infrastructure AI workspace, sibling to Checkpoint (`tech_infra/checkpoint`).
- **Frontend:** Next.js 15 App Router (`frontend/`, React 19), Swiss enterprise design system (`design-system/jarvis-lens/MASTER.md`), Three.js optical gyro-lens (`ThreeLensCore.tsx`). Frontend never holds secrets.
- **Backend:** TypeScript low-token SRE cognitive engine (`server/`), bundled via `esbuild` for both AWS Lambda (`dist-lambda/index.js` on `lk-jarvis-web-ui`) and EKS (`dist-eks/server.js` for `lk-tech-infra-02-eks`, `ap-south-1`, account `964059510816`).
- **Invariants:** Single unified `Jarvis` model in UI (no model dropdown), no starter prompt button clutter, confirm dialog with `Cancel` focused before destructive actions, zero internal connector or repository name leakage in responses.