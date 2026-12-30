/**
 * Scrubs credentials from anything that enters the knowledge index or leaves it.
 * Standalone on purpose: the index must scrub even when configuration is missing.
 */

const RULES: { rx: RegExp; replace: string }[] = [
  { rx: /\bglpat-[A-Za-z0-9_-]{12,}/g, replace: "[REDACTED]" },
  { rx: /\bglptt-[A-Za-z0-9_-]{12,}/g, replace: "[REDACTED]" },
  { rx: /\bxox[abprs]-[A-Za-z0-9-]{10,}/g, replace: "[REDACTED]" },
  { rx: /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g, replace: "[REDACTED]" },
  { rx: /\bAIza[0-9A-Za-z_-]{30,}/g, replace: "[REDACTED]" },
  { rx: /\bsk-[A-Za-z0-9_-]{16,}/g, replace: "[REDACTED]" },
  { rx: /\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gi, replace: "Bearer [REDACTED]" },
  { rx: /\b(password|passwd|secret|token|api[_-]?key)(\s*[:=]\s*)[^\s,;"']+/gi, replace: "$1$2[REDACTED]" },
  { rx: /([a-z][a-z0-9+.-]*:\/\/[^\s:@/]+):[^\s@/]+@/gi, replace: "$1:[REDACTED]@" },
];

export function scrub(input: string): string {
  let out = input;
  for (const rule of RULES) {
    out = out.replace(rule.rx, rule.replace);
  }
  return out;
}
