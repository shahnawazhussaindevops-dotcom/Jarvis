/**
 * Technical tokenizer. Standard word tokenizers destroy operational identifiers, so this one:
 *  - keeps compound identifiers whole (juno-hto-preprod-eks, SERVER-38908, /api/HTOService/lastorder), weight 2
 *  - also indexes their parts (juno, hto, preprod, eks, api, htoservice, lastorder), weight 1
 *  - splits camelCase (WebServiceException -> web, service, exception)
 */

const STOP = new Set([
  "the", "and", "for", "are", "was", "were", "with", "that", "this", "from", "have", "has", "had", "not",
  "can", "you", "but", "all", "any", "our", "your", "into", "about", "what", "why", "how", "who", "when",
  "where", "does", "did", "will", "would", "should", "could", "there", "their", "them", "they", "then",
  "than", "just", "also", "its", "out", "one", "two", "get", "got", "let", "may", "per",
]);

/** Natural-language synonyms, so a plain question reaches the right document. Weight 0.5. */
const SYNONYMS: Record<string, string[]> = {
  newcomer: ["joined", "joiner", "onboarding", "day", "first", "start", "getting", "started", "new"],
  joined: ["newcomer", "onboarding"],
  onboarding: ["newcomer", "joined", "day"],
  access: ["permission", "grant", "role", "membership"],
  deploy: ["deployment", "deployments", "release", "rollout", "pipeline"],
  deployments: ["deploy", "release", "pipeline"],
  prod: ["production"],
  production: ["prod"],
  preprod: ["staging", "pre-production"],
  owner: ["owners", "owns", "team", "l1", "l2"],
  owners: ["owner", "owns", "team"],
  error: ["errors", "exception", "failing", "failure", "failures"],
  errors: ["error", "exception"],
  logs: ["log", "clickhouse", "logging"],
  log: ["logs", "clickhouse"],
};

export type TermWeights = Map<string, number>;

export interface AnalysedQuery {
  terms: TermWeights;
  /** Compound identifiers found in the input. Used for exact-match boosts. */
  compounds: Set<string>;
  /** The input with synonyms appended, for the semantic channel. */
  expandedText: string;
  /** Question types detected from wording. Used to prefer the matching kind of document. */
  intents: Set<QueryIntent>;
}

export type QueryIntent = "newcomer" | "incident" | "ownership";

const INTENT_RULES: [QueryIntent, RegExp][] = [
  ["newcomer", /\b(joined|joining|join|new joiner|new hire|first day|day one|onboard\w*|getting started|just started|new to)\b/i],
  ["incident", /\b(errors?|exceptions?|4xx|5xx|failing|failure|throwing|spike|outage|latency)\b/i],
  ["ownership", /\b(owners?|owns|on-?call|shift|who is|escalat\w*)\b/i],
];

export function detectIntents(input: string): Set<QueryIntent> {
  const found = new Set<QueryIntent>();
  for (const [intent, rx] of INTENT_RULES) if (rx.test(input)) found.add(intent);
  return found;
}

function addTerm(out: TermWeights, term: string, weight: number): void {
  if (term.length < 2 || STOP.has(term)) return;
  out.set(term, (out.get(term) ?? 0) + weight);
}

/** Tokenizes text into weighted terms. */
export function analyse(input: string): { terms: TermWeights; compounds: Set<string> } {
  const terms: TermWeights = new Map();
  const compounds = new Set<string>();
  for (const raw of input.split(/[\s,;:()"'`<>[\]{}|=!?]+/)) {
    const cleaned = raw.replace(/^[.'"]+|[.'"]+$/g, "");
    if (!cleaned) continue;
    const lower = cleaned.toLowerCase().replace(/^\/+|\/+$/g, "");
    const isCompound = /[-/._]/.test(cleaned) || /[a-z][A-Z]/.test(cleaned);
    if (isCompound && lower.length >= 2) {
      addTerm(terms, lower, 2);
      compounds.add(lower);
    }
    const parts = cleaned.replace(/([a-z0-9])([A-Z])/g, "$1 $2").toLowerCase().split(/[^a-z0-9]+/);
    for (const part of parts) addTerm(terms, part, 1);
  }
  return { terms, compounds };
}

/** Full query analysis: weighted terms, compounds, and synonym expansion at half weight. */
export function analyseQuery(input: string): AnalysedQuery {
  const base = analyse(input);
  const terms: TermWeights = new Map(base.terms);
  const extra: string[] = [];
  for (const term of base.terms.keys()) {
    for (const synonym of SYNONYMS[term] ?? []) {
      if (!terms.has(synonym)) {
        addTerm(terms, synonym, 0.5);
        extra.push(synonym);
      }
    }
  }
  return { terms, compounds: base.compounds, expandedText: [input, ...extra].join(" "), intents: detectIntents(input) };
}

/** The set of distinct terms in a text, for duplicate detection. */
export function termSet(input: string): Set<string> {
  return new Set(analyse(input).terms.keys());
}
