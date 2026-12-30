import { analyse, type TermWeights } from "./tokenizer";

/**
 * Lexical (BM25) and semantic indexes, both in memory. The semantic side sits behind VectorAdapter,
 * so a model-backed embedder can replace the local one without touching retrieval code.
 */

// ---------- Lexical ----------

const K1 = 1.2;
const B = 0.75;

export class Bm25Index {
  private readonly docs = new Map<string, { tf: TermWeights; length: number }>();
  private readonly postings = new Map<string, Set<string>>();
  private totalLength = 0;

  get size(): number {
    return this.docs.size;
  }

  add(id: string, terms: TermWeights): void {
    this.remove(id);
    let length = 0;
    for (const weight of terms.values()) length += weight;
    this.docs.set(id, { tf: terms, length });
    this.totalLength += length;
    for (const term of terms.keys()) {
      const set = this.postings.get(term) ?? new Set<string>();
      set.add(id);
      this.postings.set(term, set);
    }
  }

  remove(id: string): void {
    const doc = this.docs.get(id);
    if (!doc) return;
    this.totalLength -= doc.length;
    for (const term of doc.tf.keys()) {
      const set = this.postings.get(term);
      if (!set) continue;
      set.delete(id);
      if (set.size === 0) this.postings.delete(term);
    }
    this.docs.delete(id);
  }

  /** Ranked ids for the query terms, best first. */
  search(query: TermWeights, k: number): string[] {
    const n = this.docs.size;
    if (n === 0) return [];
    const avg = this.totalLength / n || 1;
    const scores = new Map<string, number>();
    for (const [term, queryWeight] of query) {
      const ids = this.postings.get(term);
      if (!ids) continue;
      const df = ids.size;
      const idf = Math.log(1 + (n - df + 0.5) / (df + 0.5));
      for (const id of ids) {
        const doc = this.docs.get(id);
        if (!doc) continue;
        const tf = doc.tf.get(term) ?? 0;
        const norm = tf * (K1 + 1) / (tf + K1 * (1 - B + B * (doc.length / avg)));
        scores.set(id, (scores.get(id) ?? 0) + queryWeight * idf * norm);
      }
    }
    return [...scores.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, k)
      .map(([id]) => id);
  }
}

// ---------- Semantic ----------

export interface VectorAdapter {
  readonly dimensions: number;
  embed(text: string): number[];
}

function fnv1a(input: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

/**
 * Local embedder with no external calls and no model download. Features are the analysed terms plus
 * character trigrams (so "newcomer" and "newcomers" meet), hashed into a fixed number of dimensions.
 */
export class HashingEmbedder implements VectorAdapter {
  readonly dimensions: number;

  constructor(dimensions = 512) {
    this.dimensions = dimensions;
  }

  embed(text: string): number[] {
    const vector = new Array<number>(this.dimensions).fill(0);
    const { terms } = analyse(text);
    const add = (feature: string, weight: number) => {
      const hash = fnv1a(feature);
      const index = hash % this.dimensions;
      const sign = (hash >>> 16) & 1 ? 1 : -1;
      vector[index] += sign * weight;
    };
    for (const [term, weight] of terms) {
      add(term, weight);
      // Trigrams only for longer terms and at low weight, so short common fragments cannot dominate similarity.
      if (term.length >= 6) {
        const padded = `#${term}#`;
        for (let i = 0; i + 3 <= padded.length; i++) add(padded.slice(i, i + 3), 0.12);
      }
    }
    let norm = 0;
    for (const value of vector) norm += value * value;
    norm = Math.sqrt(norm) || 1;
    return vector.map((value) => value / norm);
  }
}

export function cosine(a: number[], b: number[]): number {
  let dot = 0;
  for (let i = 0; i < a.length; i++) dot += a[i] * b[i];
  return dot;
}

export class VectorIndex {
  private readonly vectors = new Map<string, number[]>();

  constructor(private readonly embedder: VectorAdapter) {}

  get size(): number {
    return this.vectors.size;
  }

  embed(text: string): number[] {
    return this.embedder.embed(text);
  }

  set(id: string, vector: number[]): void {
    this.vectors.set(id, vector);
  }

  remove(id: string): void {
    this.vectors.delete(id);
  }

  get(id: string): number[] | undefined {
    return this.vectors.get(id);
  }

  search(query: number[], k: number): string[] {
    const scored: [string, number][] = [];
    for (const [id, vector] of this.vectors) {
      const score = cosine(query, vector);
      if (score > 0) scored.push([id, score]);
    }
    return scored.sort((a, b) => b[1] - a[1]).slice(0, k).map(([id]) => id);
  }
}
