// Builds the Jarvis Lambda package into lambda-dist/:
//   index.js   the Express API (bundled, handler = index.handler)
//   skills/    the SRE playbooks the API reads at runtime
//   ui/        the pre-rendered Next.js UI, served by the same function
// Zip the folder with `tar -a -c -f lambda-dist.zip -C lambda-dist .` (see the deploy block in the chat).
//
// The UI is built from a scratch copy in lambda-build/. The live frontend/ folder is never modified,
// so a running `next dev` keeps working during the build.
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { execSync } from "child_process";
import esbuild from "esbuild";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const frontendDir = path.join(root, "frontend");
const stage = path.join(root, "lambda-build");
const stageFrontend = path.join(stage, "frontend");
const out = path.join(root, "lambda-dist");

// Folders that belong to a build or to the local install, never to the static export.
const SKIP_TOP = new Set(["node_modules", ".next", ".next-export", "out", "lambda-build"]);
// The /api proxy route cannot be exported statically. In Lambda the Express app serves /api itself.
const SKIP_API = path.join("src", "app", "api");

fs.rmSync(stage, { recursive: true, force: true });
fs.rmSync(out, { recursive: true, force: true });
fs.mkdirSync(stage, { recursive: true });
fs.mkdirSync(out, { recursive: true });

// 1. Copy the frontend source (without node_modules, build output or the API proxy route).
fs.cpSync(frontendDir, stageFrontend, {
  recursive: true,
  filter: (src) => {
    const rel = path.relative(frontendDir, src);
    if (rel === "") return true;
    const top = rel.split(path.sep)[0];
    if (SKIP_TOP.has(top)) return false;
    if (rel === SKIP_API || rel.startsWith(SKIP_API + path.sep)) return false;
    return true;
  },
});
// Reuse the installed packages instead of copying them.
fs.symlinkSync(path.join(frontendDir, "node_modules"), path.join(stageFrontend, "node_modules"), "junction");

// 2. Pre-render the UI as a static export.
execSync(`npm --prefix "${stageFrontend}" run build`, {
  cwd: root,
  stdio: "inherit",
  env: { ...process.env, JARVIS_STATIC_EXPORT: "1", NEXT_TELEMETRY_DISABLED: "1" },
});
// With a custom distDir, Next 15 writes the static export into that folder rather than out/.
fs.cpSync(path.join(stageFrontend, ".next-export"), path.join(out, "ui"), { recursive: true });

// 3. Bundle the backend, including express and serverless-http, into one CommonJS file.
await esbuild.build({
  entryPoints: [path.join(root, "backend", "src", "lambda.ts")],
  bundle: true,
  platform: "node",
  target: "node20",
  format: "cjs",
  // The Node 20 Lambda runtime ships the AWS SDK v3, so it stays out of the bundle.
  external: ["@aws-sdk/*"],
  outfile: path.join(out, "index.js"),
  logLevel: "info",
});

// 4. The playbooks ship beside the bundle. SKILLS_DIR points the API here.
fs.cpSync(path.join(root, "backend", "skills"), path.join(out, "skills"), { recursive: true });

console.log(`[build-jarvis-lambda] package ready in ${out}`);
