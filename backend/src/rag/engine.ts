import { createHash } from "node:crypto";
import { Bm25Index, HashingEmbedder, VectorIndex, cosine, type VectorAdapter } from "./indexes";
import { InfraGraph } from "./infraGraph";
import { scrub } from "./sanitizer";
import { analyse, analyseQuery, termSet, type QueryIntent } from "./tokenizer";
import type { Channel, Chunk, DocType, RetrievalHit, RetrieveOptions, RetrieveResult } from "./types";

/**
 * Hybrid retrieval: lexical (BM25), semantic (vector) and one-hop graph, fused with reciprocal rank fusion.
 * Scores are then weighted by confidence and freshness, exact identifier matches are boosted, near-duplicates
 * are dropped, and the packed context stays inside a fixed token budget.
 */

export type ChunkInput = Omit<Chunk, "hash">;
export type UpsertResult = "added" | "updated" | "unchanged";

const RRF_K = 60;
const CHANNEL_WEIGHT: Record<Channel, number> = { bm25: 1, vector: 0.8, graph: 1 };
const POOL = 50;
const DEFAULT_K = 5;
const DEFAULT_BUDGET = 750;
const MAX_BUDGET = 800;
const DUPLICATE_JACCARD = 0.9;
const FRESHNESS_FLOOR = 0.8;
const FRESHNESS_HALF_LIFE_DAYS = 365;
const DAY_MS = 86_400_000;
const MAX_TEXT_CHARS = 400;

export function estimateTokens(text: string): number {
  return Math.ceil(text.length / 4);
}

function freshnessOf(updatedAt: string, now: number): number {
  const then = Date.parse(updatedAt);
  if (Number.isNaN(then)) return 1;
  const ageDays = Math.max(0, (now - then) / DAY_MS);
  return Math.max(FRESHNESS_FLOOR, Math.exp(-ageDays / FRESHNESS_HALF_LIFE_DAYS));
}

function formatLine(chunk: Chunk): string {
  const body = chunk.text.replace(/\s+/g, " ").trim().slice(0, MAX_TEXT_CHARS);
  return `[${chunk.source}] ${chunk.title}: ${body}`;
}

function jaccard(a: Set<string>, b: Set<string>): number {
  let shared = 0;
  for (const term of a) if (b.has(term)) shared++;
  const union = a.size + b.size - shared;
  return union === 0 ? 0 : shared / union;
}

export class RagEngine {
  private readonly chunks = new Map<string, Chunk>();
  private readonly bm25 = new Bm25Index();
  private readonly vectors: VectorIndex;
  private readonly graph = new InfraGraph();

  constructor(embedder: VectorAdapter = new HashingEmbedder()) {
    this.vectors = new VectorIndex(embedder);
  }

  /**
   * Scrubs credentials, then adds or updates a chunk. Unchanged content (same hash) is skipped,
   * so repeated syncs cost nothing.
   */
  upsert(input: ChunkInput): UpsertResult {
    const clean: ChunkInput = {
      ...input,
      source: scrub(input.source),
      title: scrub(input.title),
      text: scrub(input.text),
      meta: Object.fromEntries(Object.entries(input.meta).map(([key, value]) => [key.toLowerCase(), scrub(value)])),
    };
    const hash = createHash("sha256")
      .update(JSON.stringify([clean.title, clean.text, clean.meta, clean.confidence, clean.docType]))
      .digest("hex")
      .slice(0, 16);
    const existing = this.chunks.get(clean.id);
    if (existing && existing.hash === hash && !existing.supersededBy) return "unchanged";

    const chunk: Chunk = { ...clean, hash, supersededBy: existing?.supersededBy ? existing.supersededBy : undefined };
    if (!chunk.supersededBy) delete chunk.supersededBy;
    this.chunks.set(chunk.id, chunk);

    const indexText = [chunk.title, chunk.source, chunk.text, ...Object.values(chunk.meta)].join(" ");
    this.bm25.add(chunk.id, analyse(indexText).terms);
    this.vectors.set(chunk.id, this.vectors.embed(indexText));
    this.graph.register(chunk.id, chunk.meta);
    return existing ? "updated" : "added";
  }

  remove(id: string): boolean {
    if (!this.chunks.delete(id)) return false;
    this.bm25.remove(id);
    this.vectors.remove(id);
    this.graph.unregister(id);
    return true;
  }

  /** Marks an older chunk as replaced. It stays stored for audit but never reaches retrieval. */
  supersede(oldId: string, newId: string): boolean {
    const old = this.chunks.get(oldId);
    if (!old || !this.chunks.has(newId)) return false;
    this.chunks.set(oldId, { ...old, supersededBy: newId });
    return true;
  }

  get(id: string): Chunk | undefined {
    return this.chunks.get(id);
  }

  activeChunks(): Chunk[] {
    return [...this.chunks.values()].filter((chunk) => !chunk.supersededBy);
  }

  /** Cosine similarity of two stored chunks. */
  similarity(idA: string, idB: string): number {
    const a = this.vectors.get(idA);
    const b = this.vectors.get(idB);
    return a && b ? cosine(a, b) : 0;
  }

  stats(): { chunks: number; active: number; superseded: number; indexed: number } {
    const active = this.activeChunks().length;
    return { chunks: this.chunks.size, active, superseded: this.chunks.size - active, indexed: this.bm25.size };
  }

  /**
   * Exact-identifier boost: a service or verified lesson that contains the query's identifiers (ticket keys,
   * exception classes, endpoints, cluster names) is ranked up. Intent boost: a newcomer question favours the
   * onboarding guide, an incident question favours lessons and runbooks, an ownership question favours the catalog.
   */
  private boostFor(chunk: Chunk, plan: ReturnType<typeof analyseQuery>): number {
    let boost = 1;
    if (plan.compounds.size > 0 && (chunk.docType === "service_catalog" || chunk.docType === "instinct")) {
      const haystack = `${chunk.title} ${chunk.text} ${Object.values(chunk.meta).join(" ")}`.toLowerCase();
      const exact = [...plan.compounds].some((compound) => haystack.includes(compound));
      if (exact && (chunk.docType === "service_catalog" || chunk.confidence >= 0.85)) boost *= 1.25;
    }
    const intentTargets: Record<QueryIntent, DocType[]> = {
      newcomer: ["onboarding"],
      incident: ["instinct", "runbook", "rca"],
      ownership: ["service_catalog", "oncall_shift"],
    };
    for (const intent of plan.intents) {
      if (intentTargets[intent].includes(chunk.docType)) boost *= intent === "newcomer" ? 1.5 : 1.3;
    }
    return boost;
  }

  retrieve(query: string, options: RetrieveOptions = {}): RetrieveResult {
    const started = performance.now();
    const k = options.k ?? DEFAULT_K;
    const budget = Math.min(options.budgetTokens ?? DEFAULT_BUDGET, MAX_BUDGET);
    const now = options.now ?? Date.now();
    const plan = analyseQuery(query);

    const lists: Record<Channel, string[]> = {
      bm25: this.bm25.search(plan.terms, POOL),
      vector: this.vectors.search(this.vectors.embed(plan.expandedText), POOL),
      graph: this.graph.rank(plan.terms.keys(), POOL),
    };

    const fused = new Map<string, { score: number; channels: Set<Channel> }>();
    for (const channel of Object.keys(lists) as Channel[]) {
      lists[channel].forEach((id, rank) => {
        const chunk = this.chunks.get(id);
        if (!chunk || chunk.supersededBy) return;
        const entry = fused.get(id) ?? { score: 0, channels: new Set<Channel>() };
        entry.score += CHANNEL_WEIGHT[channel] / (RRF_K + rank + 1);
        entry.channels.add(channel);
        fused.set(id, entry);
      });
    }

    const ranked: RetrievalHit[] = [];
    for (const [id, entry] of fused) {
      const chunk = this.chunks.get(id);
      if (!chunk) continue;
      ranked.push({
        chunk,
        score: entry.score * chunk.confidence * freshnessOf(chunk.updatedAt, now) * this.boostFor(chunk, plan),
        channels: [...entry.channels],
      });
    }
    ranked.sort((a, b) => b.score - a.score);

    const selected: RetrievalHit[] = [];
    const selectedTerms: Set<string>[] = [];
    const lines: string[] = [];
    let used = 0;
    for (const hit of ranked) {
      if (selected.length >= k) break;
      const line = formatLine(hit.chunk);
      const cost = estimateTokens(line);
      if (used + cost > budget) continue;
      const terms = termSet(`${hit.chunk.title} ${hit.chunk.text}`);
      if (selectedTerms.some((existing) => jaccard(existing, terms) > DUPLICATE_JACCARD)) continue;
      selected.push(hit);
      selectedTerms.push(terms);
      lines.push(line);
      used += cost;
    }

    return {
      hits: selected,
      context: lines.join("\n"),
      tokens: used,
      latencyMs: performance.now() - started,
    };
  }
}
