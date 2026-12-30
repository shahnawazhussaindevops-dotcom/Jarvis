import { config } from "../config";
import { iris, newRelic, signoz } from "../mcp/adapters";
import { scrub } from "../rag/sanitizer";
import { readVault } from "../rag/storageSync";

/**
 * Live grounding. Before Jarvis reasons about a Lenskart service, cluster, gateway, log table or deployment, it asks
 * the live sources, read-only, in parallel:
 *   - the environment inventory (topology), labelled "Environment inventory" to users
 *   - for metric questions: error logs, golden signals and HTTP status mix, and traces, labelled "Live telemetry"
 *
 * Each source has its own timeout. Whichever sources answer are merged. When none answers, the caller falls back to
 * the static knowledge base. Source names are internal and never shown to users.
 */

export const SOURCE_TIMEOUT_MS = 2500;

export interface Grounding {
  status: "grounded" | "not_configured" | "unavailable" | "skipped";
  facts: string[];
}

const METRIC_RX = /\b(error|errors|5xx|4xx|latency|slow|p95|p99|spike|rpm|throughput|traffic|outage|alert|incident|rate|restart|restarts|pod|pods)\b|%/i;
const SERVICE_RX = /\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b/i;

/** Rejects if the source does not answer within the limit. The request itself is not cancelled, only ignored. */
export function withTimeout<T>(promise: Promise<T>, ms: number = SOURCE_TIMEOUT_MS): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const limit = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error("The source did not answer in time.")), ms);
  });
  return Promise.race([promise, limit]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

function textOf(result: unknown): string {
  const content = (result as { content?: { type?: string; text?: string }[] } | null)?.content;
  if (!Array.isArray(content)) return JSON.stringify(result ?? "");
  return content
    .filter((part) => part?.type === "text" && typeof part.text === "string")
    .map((part) => part.text)
    .join("\n");
}

/** Query rows as plain lines: "key: value, key: value". Capped so one source cannot flood an answer. */
export function formatRows(rows: unknown[]): string {
  return rows
    .slice(0, 8)
    .map((row) => {
      if (!row || typeof row !== "object") return String(row);
      return Object.entries(row as Record<string, unknown>)
        .map(([key, value]) => `${key}: ${typeof value === "object" ? JSON.stringify(value) : String(value)}`)
        .join(", ");
    })
    .join("\n");
}

/** Turns the vault into "path: value" lines. Only leaves are kept, and depth is capped. */
export function vaultLines(node: unknown, prefix = "", depth = 0, out: string[] = []): string[] {
  if (depth > 6 || out.length > 5000) return out;
  if (node === null || node === undefined) return out;
  if (typeof node !== "object") {
    if (prefix) out.push(`${prefix}: ${String(node)}`);
    return out;
  }
  for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
    vaultLines(value, prefix ? `${prefix}.${key}` : key, depth + 1, out);
  }
  return out;
}

/**
 * Read-only fallback for the environment inventory, used only when the live inventory is not configured or fails.
 * It keeps the vault lines that share words with the question, and says it is a snapshot.
 */
export async function vaultFallback(question: string): Promise<Grounding> {
  const vault = await readVault();
  if (!vault) return { status: "unavailable", facts: [] };
  const words = [...new Set(question.toLowerCase().split(/[^a-z0-9]+/).filter((word) => word.length > 2))];
  const matched = vaultLines(vault)
    .map((line) => ({ line, score: words.filter((word) => line.toLowerCase().includes(word)).length }))
    .filter((entry) => entry.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, 8)
    .map((entry) => entry.line);
  if (matched.length === 0) return { status: "unavailable", facts: [] };
  return { status: "grounded", facts: [scrub(`Snapshot (not live):\n${matched.join("\n")}`).slice(0, 1500)] };
}

export async function groundEnvironment(question: string): Promise<Grounding> {
  if (!iris.isConfigured()) return vaultFallback(question);
  try {
    const result = await withTimeout(iris.topology(question));
    const text = scrub(textOf(result)).trim();
    return { status: "grounded", facts: text ? [text.slice(0, 1500)] : [] };
  } catch {
    return vaultFallback(question);
  }
}

/** New Relic golden signals for one application. Each query has its own limit, so one slow query never hides the rest. */
async function newRelicPlane(service: string): Promise<string[]> {
  const queries: [string, Promise<unknown[]>][] = [
    ["Traffic and latency (last 15 minutes)", newRelic.goldenSignals(service, 15)],
    ["HTTP status mix (last 15 minutes)", newRelic.statusMix(service, 15)],
    ["Error classes (last 15 minutes)", newRelic.errorClasses(service, 15)],
    ["Pod restarts (last hour)", newRelic.podRestarts(service, 60)],
  ];
  const settled = await Promise.allSettled(queries.map(([, query]) => withTimeout(query)));
  return settled.flatMap((result, index) => {
    if (result.status !== "fulfilled" || result.value.length === 0) return [];
    return [`${queries[index][0]}:\n${formatRows(result.value)}`];
  });
}

/**
 * Live telemetry for the named service. Runs the error-log, golden-signal and trace sources in parallel, and merges
 * whichever answer. Skipped when the question is not about metrics or names no service. Not configured when no
 * telemetry source is set. Unavailable when every configured source fails or times out.
 */
export async function groundTelemetry(question: string): Promise<Grounding> {
  if (!METRIC_RX.test(question)) return { status: "skipped", facts: [] };
  const service = question.match(SERVICE_RX)?.[0];
  if (!service) return { status: "skipped", facts: [] };

  const sources: { configured: boolean; run: () => Promise<string[]> }[] = [
    {
      configured: iris.isConfigured(),
      run: async () => [textOf(await iris.errorLogs(service))],
    },
    {
      configured: config.newRelic.apiKey.length > 0,
      run: () => newRelicPlane(service),
    },
    {
      configured: signoz.isConfigured(),
      run: async () => [textOf(await signoz.traceErrors(service))],
    },
  ];
  const live = sources.filter((source) => source.configured);
  if (live.length === 0) return { status: "not_configured", facts: [] };

  const settled = await Promise.allSettled(live.map((source) => withTimeout(source.run())));
  const facts = settled
    .flatMap((result) => (result.status === "fulfilled" ? result.value : []))
    .map((fact) => scrub(fact).trim().slice(0, 1500))
    .filter(Boolean);
  if (facts.length === 0) return { status: "unavailable", facts: [] };
  return { status: "grounded", facts };
}
