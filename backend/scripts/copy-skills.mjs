// Verifies that the playbooks the runtime reads from ../skills exist before the build is accepted.
// The compiled service resolves skills relative to dist/, so nothing needs copying.
import { existsSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const skillsDir = join(root, "skills");

if (!existsSync(skillsDir)) {
  console.error(`[copy-skills] missing directory: ${skillsDir}`);
  process.exit(1);
}

const playbooks = readdirSync(skillsDir).filter((file) => file.endsWith(".skills.md"));
if (playbooks.length < 7) {
  console.error(`[copy-skills] expected 7 playbooks, found ${playbooks.length}`);
  process.exit(1);
}

console.log(`[copy-skills] ${playbooks.length} playbooks verified in ${skillsDir}`);
