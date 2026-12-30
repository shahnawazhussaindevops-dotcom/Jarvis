/**
 * Deterministic signal extraction. Specialist agents read the gathered facts and pull out the numbers
 * a human would want first: error rates, latency, durations, counts and the service names around them.
 * Distilling here keeps the synthesis prompt short and keeps the answer anchored to real values.
 */

const PERCENT_RX = /\b(\d{1,3}(?:\.\d{1,2})?)\s*%/g;
const LATENCY_RX = /\b(p95|p99|p50|avg|average|latency|response time)\D{0,12}(\d{1,5}(?:\.\d{1,2})?)\s*(ms|s|seconds?)\b/i;
const DURATION_RX = /\b(\d{1,6}(?:\.\d{1,2})?)\s*(ms|s|seconds?|minutes?|hours?)\b/i;
const RATE_RX = /\b(rpm|rps|qps|throughput|requests?)\D{0,10}(\d{1,7}(?:\.\d{1,2})?)\b/i;
const SERVICE_RX = /\b([a-z][a-z0-9]*(?:-[a-z0-9]+){1,5})\b/g;

function push(out: string[], seen: Set<string>, line: string): void {
  const key = line.toLowerCase();
  if (seen.has(key)) return;
  seen.add(key);
  out.push(line);
}

/** Up to `max` short signal lines, in the order they appear in the facts. */
export function extractSignals(facts: string[], max = 10): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const fact of facts) {
    if (out.length >= max) break;
    const percents = [...fact.matchAll(PERCENT_RX)].slice(0, 2);
    for (const match of percents) {
      push(out, seen, `Observed rate: ${match[1]}%`);
      if (out.length >= max) break;
    }
    const latency = fact.match(LATENCY_RX);
    if (latency) push(out, seen, `Observed latency: ${latency[1].toLowerCase()} ${latency[2]}${latency[3].toLowerCase()}`);
    const rate = fact.match(RATE_RX);
    if (rate) push(out, seen, `Observed load: ${rate[1].toLowerCase()} ${rate[2]}`);
    const services = [...fact.matchAll(SERVICE_RX)].slice(0, 2);
    for (const match of services) {
      push(out, seen, `Service in scope: ${match[1]}`);
      if (out.length >= max) break;
    }
    if (out.length >= max) break;
    const duration = fact.match(DURATION_RX);
    if (duration && /restart|window|duration|uptime|age/i.test(fact)) {
      push(out, seen, `Observed duration: ${duration[1]}${duration[2].toLowerCase()}`);
    }
  }
  return out.slice(0, max);
}
