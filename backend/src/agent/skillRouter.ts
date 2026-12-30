import fs from "fs";
import path from "path";
import { config } from "../config";

/**
 * Picks at most two playbooks per question and a thinking budget that matches the difficulty.
 * Playbooks are read from disk once and cached.
 */

export interface SkillSelection {
  ids: string[];
  text: string;
  thinkingBudget: number;
}

interface SkillDef {
  id: string;
  file: string;
  keywords: string[];
}

const SKILLS: SkillDef[] = [
  {
    id: "topology",
    file: "01-topology-first-discovery.skills.md",
    keywords: ["topology", "cluster", "vpc", "nat", "dependency", "dependencies", "owner", "owners", "graph", "eks", "architecture"],
  },
  {
    id: "sre",
    file: "02-sre-differential.skills.md",
    keywords: ["error", "errors", "5xx", "4xx", "428", "latency", "slow", "incident", "spike", "rpm", "outage", "down", "p95", "p99", "alert"],
  },
  {
    id: "eks",
    file: "03-eks-container-forensics.skills.md",
    keywords: ["pod", "pods", "restart", "restarts", "oomkilled", "cpu", "memory", "node", "karpenter", "crashloop", "container", "hpa"],
  },
  {
    id: "dataops",
    file: "04-stateful-dataops.skills.md",
    keywords: ["database", "rds", "mongo", "redis", "kafka", "clickhouse", "pool", "connection", "lag", "logs", "log"],
  },
  {
    id: "governance",
    file: "05-cicd-ccb-governance.skills.md",
    keywords: ["pipeline", "pipelines", "deploy", "release", "ccb", "change", "window", "approval", "retry", "preprod", "prod", "gitlab"],
  },
  {
    id: "diagrams",
    file: "06-editorial-svg-diagrams.skills.md",
    keywords: ["diagram", "draw", "flow", "chart", "visual", "map"],
  },
  {
    id: "code",
    file: "07-code-scout-review.skills.md",
    keywords: ["code", "merge request", "diff", "review", "symbol", "exception", "repo", "repository", "commit", "blast"],
  },
  {
    id: "observability",
    file: "08-observability-correlation.skills.md",
    keywords: ["metric", "metrics", "trace", "traces", "slo", "burn", "budget", "dashboard", "dashboards", "golden", "saturation", "throttling"],
  },
  {
    id: "security",
    file: "09-security-posture.skills.md",
    keywords: ["secret", "secrets", "token", "password", "credential", "credentials", "leak", "exposed", "exposure", "permission", "permissions", "attack", "injection", "pii", "public"],
  },
  // Vendored engineering playbooks (MIT, see skills/vendor/engineering-core/LICENSE.txt). Loaded through neutralise().
  {
    id: "engineering-api",
    file: "vendor/engineering-core/skill-api-design.md",
    keywords: ["api", "endpoint", "endpoints", "route", "routes", "contract", "contracts", "schema", "rest", "pagination", "versioning"],
  },
  {
    id: "engineering-backend",
    file: "vendor/engineering-core/skill-backend-patterns.md",
    keywords: ["service", "handler", "retry", "retries", "timeout", "timeouts", "idempotent", "queue", "worker", "cache", "backend"],
  },
  {
    id: "engineering-verify",
    file: "vendor/engineering-core/skill-verification-loop.md",
    keywords: ["verify", "verification", "test", "tests", "evidence", "proof", "regression", "coverage"],
  },
  {
    id: "engineering-change",
    file: "vendor/engineering-core/skill-change-impact.md",
    keywords: ["impact", "blast", "radius", "dependents", "downstream", "rollout", "rollback", "migration"],
  },
  {
    id: "engineering-mcp",
    file: "vendor/engineering-core/skill-mcp-dependency-review.md",
    keywords: ["mcp", "adapter", "adapters", "connector", "connectors", "integration", "integrations"],
  },
  {
    id: "engineering-code",
    file: "vendor/engineering-core/skill-coding-standards.md",
    keywords: ["typescript", "refactor", "lint", "standards", "style", "readability"],
  },
  {
    id: "engineering-debug",
    file: "vendor/engineering-core/skill-agent-introspection-debugging.md",
    keywords: ["debugging", "stuck", "hallucinate", "hallucination", "loop", "reasoning"],
  },
  {
    id: "engineering-security",
    file: "vendor/engineering-core/skill-security-review.md",
    keywords: ["auth", "authentication", "authorization", "sanitize", "sanitizer", "xss", "csrf", "session", "cookie", "cookies"],
  },
];

/**
 * Removes names that must never reach a user or a model answer: the vendored project's own name, its package
 * names, an external project link, and the model vendor's product names. Applied once, when a playbook loads.
 */
export function neutralise(text: string): string {
  return text
    .replace(/\bECC'?s?\b/g, (match) => (match.endsWith("'s") || match.endsWith("s") ? "the engineering baseline's" : "the engineering baseline"))
    .replace(/\beverything-claude-code\b|\becc-universal\b/gi, "the baseline package")
    .replace(/\[MCP Drift Check\]\([^)]*\)/gi, "a public reference review")
    .replace(/\bClaude(?: (?:Desktop|Code))?\b/g, "an AI client");
}

/** Always loaded: the environment check and the order of reasoning apply to every question. */
const BASELINE = { id: "environment", file: "00-environment-first.skills.md" };

const cache = new Map<string, string>();

function load(file: string): string {
  const hit = cache.get(file);
  if (hit !== undefined) return hit;
  let content = "";
  try {
    content = neutralise(fs.readFileSync(path.join(config.skillsDir, file), "utf8")).trim();
  } catch {
    content = "";
  }
  cache.set(file, content);
  return content;
}

export function selectSkills(message: string): SkillSelection {
  const lower = message.toLowerCase();
  const words = new Set(lower.split(/[^a-z0-9]+/).filter(Boolean));

  const scored = SKILLS.map((skill) => {
    const score = skill.keywords.reduce((total, keyword) => {
      const hit = keyword.includes(" ") ? lower.includes(keyword) : words.has(keyword);
      return total + (hit ? 1 : 0);
    }, 0);
    return { skill, score };
  })
    .filter((entry) => entry.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, 2);

  const top = scored[0]?.score ?? 0;
  const thinkingBudget = top >= 3 ? 4096 : top === 2 ? 2048 : top === 1 ? 1024 : 0;

  const baseline = load(BASELINE.file);
  const specialised = scored.map((entry) => load(entry.skill.file)).filter(Boolean);

  return {
    ids: [BASELINE.id, ...scored.map((entry) => entry.skill.id)],
    text: [baseline, ...specialised].filter(Boolean).join("\n\n"),
    thinkingBudget,
  };
}
