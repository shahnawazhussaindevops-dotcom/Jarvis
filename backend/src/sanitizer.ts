import { config } from "./config";

/**
 * Removes credentials from anything that leaves the backend: logs, error payloads and model replies.
 * Two layers: exact values of configured secrets, then well-known token shapes.
 */

const TOKEN_SHAPES: RegExp[] = [
  /\bglpat-[A-Za-z0-9_-]{12,}/g,
  /\bglptt-[A-Za-z0-9_-]{12,}/g,
  /\bxox[abprs]-[A-Za-z0-9-]{10,}/g,
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g,
  /\bAIza[0-9A-Za-z_-]{30,}/g,
  /\bsk-[A-Za-z0-9_-]{16,}/g,
];

function configuredSecrets(): string[] {
  return [
    config.gitlab.token,
    config.pipelines.gitlabAccess.token,
    config.pipelines.signozAccess.token,
    config.pipelines.awsAccess.token,
    config.jira.apiToken,
    config.checkpoint.botToken,
    config.slack.botToken,
    config.gemini.apiKey,
    config.newRelic.apiKey,
    config.clickhouse.password,
    config.cloudflare.apiToken,
    config.mcp.irisToken,
    config.mcp.signozToken,
    config.mcp.akamaiToken,
    config.google.clientSecret,
    config.sessionSecret,
  ].filter((value) => value.length >= 8);
}

export function redact(input: string): string {
  let out = input;
  for (const secret of configuredSecrets()) {
    out = out.split(secret).join("[REDACTED]");
  }
  for (const rx of TOKEN_SHAPES) {
    out = out.replace(rx, "[REDACTED]");
  }
  return out;
}

export function sanitizeDeep<T>(value: T): T {
  if (typeof value === "string") return redact(value) as unknown as T;
  if (Array.isArray(value)) return value.map((item) => sanitizeDeep(item)) as unknown as T;
  if (value !== null && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      out[key] = sanitizeDeep(item);
    }
    return out as unknown as T;
  }
  return value;
}

export function errorMessage(err: unknown): string {
  return redact(err instanceof Error ? err.message : String(err));
}
