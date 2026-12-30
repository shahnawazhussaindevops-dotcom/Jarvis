/**
 * Keyword recall with BM25 over operational instincts.
 * The seed set below is generic SRE practice. Learned instincts are appended at runtime,
 * kept in process memory, and capped so the index stays small.
 */

const SEED_INSTINCTS: string[] = [
  "When latency rises, check whether request volume fell first. A low denominator makes error percentages noisy.",
  "Separate client-side 4xx responses, including 428, from real 5xx outages before paging anyone.",
  "Compare incident onset with recent deployments and approved change windows before blaming code.",
  "For pods that restart with OOMKilled, compare the memory limit with the observed working set before raising replicas.",
  "Connection pool exhaustion shows as rising wait time with flat CPU. Check pool size against replica count.",
  "Keep log queries inside a short time window with a row cap. Unbounded scans make dashboards slow.",
  "Name one immediate mitigation and one permanent fix. Avoid listing many equal options.",
  "Production-impacting changes belong inside an approved change window, announced in IST.",
  "Keep rollback steps next to the change description so the on-call engineer can find them quickly.",
  "When the owner is unclear, check the service catalog before escalating to a shared channel.",
];

const MAX_LEARNED = 500;
const K1 = 1.5;
const B = 0.75;

interface Doc {
  text: string;
  tokens: string[];
}

function tokenize(input: string): string[] {
  return input
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter((token) => token.length > 2);
}

const docs: Doc[] = SEED_INSTINCTS.map((text) => ({ text, tokens: tokenize(text) }));

export function learn(text: string): void {
  const clean = text.trim().slice(0, 300);
  if (clean.length < 20) return;
  docs.push({ text: clean, tokens: tokenize(clean) });
  if (docs.length > MAX_LEARNED + SEED_INSTINCTS.length) {
    docs.splice(SEED_INSTINCTS.length, 1);
  }
}

export function recall(query: string, k = 3): { text: string; score: number }[] {
  const queryTerms = [...new Set(tokenize(query))];
  if (queryTerms.length === 0 || docs.length === 0) return [];

  const avgLength = docs.reduce((sum, doc) => sum + doc.tokens.length, 0) / docs.length || 1;
  const documentFrequency = new Map<string, number>();
  for (const term of queryTerms) {
    documentFrequency.set(term, docs.filter((doc) => doc.tokens.includes(term)).length);
  }

  return docs
    .map((doc) => {
      let score = 0;
      for (const term of queryTerms) {
        const tf = doc.tokens.filter((token) => token === term).length;
        if (tf === 0) continue;
        const df = documentFrequency.get(term) ?? 0;
        const idf = Math.log(1 + (docs.length - df + 0.5) / (df + 0.5));
        score += (idf * (tf * (K1 + 1))) / (tf + K1 * (1 - B + (B * doc.tokens.length) / avgLength));
      }
      return { text: doc.text, score };
    })
    .filter((entry) => entry.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, k);
}
