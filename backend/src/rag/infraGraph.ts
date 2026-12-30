/**
 * One-hop infrastructure graph. A service links to its owners, cluster, log table and vertical.
 * A question that names any of those nodes ranks the service's card first, and its neighbours second.
 */

const LINK_FIELDS = ["team", "l1owner", "l2owner", "cluster", "clickhousetable", "vertical"] as const;

export class InfraGraph {
  /** node key -> chunk ids that touch the node */
  private readonly nodeToChunks = new Map<string, Set<string>>();
  /** chunk id -> node keys it owns directly (its service name) */
  private readonly ownNodes = new Map<string, string>();
  /** chunk id -> node keys it links to */
  private readonly linkedNodes = new Map<string, Set<string>>();

  private static normalize(value: string): string {
    return value.trim().toLowerCase();
  }

  /** Registers a service-catalog chunk. Other chunk types are ignored. */
  register(chunkId: string, meta: Record<string, string>): void {
    const service = meta.service ? InfraGraph.normalize(meta.service) : "";
    if (!service) return;
    this.unregister(chunkId);
    this.ownNodes.set(chunkId, service);
    this.attach(service, chunkId);

    const linked = new Set<string>();
    for (const field of LINK_FIELDS) {
      const value = meta[field];
      if (!value) continue;
      for (const key of this.nodeKeys(value)) {
        linked.add(key);
        this.attach(key, chunkId);
      }
    }
    this.linkedNodes.set(chunkId, linked);
  }

  unregister(chunkId: string): void {
    const own = this.ownNodes.get(chunkId);
    if (own) this.detach(own, chunkId);
    for (const key of this.linkedNodes.get(chunkId) ?? []) this.detach(key, chunkId);
    this.ownNodes.delete(chunkId);
    this.linkedNodes.delete(chunkId);
  }

  /**
   * Node keys are whole values only. Parts such as "eks" or "prod" are shared by many services, so keying on
   * them would link every cluster to every question and drown the signal.
   */
  private nodeKeys(value: string): string[] {
    const whole = InfraGraph.normalize(value).replace(/\s+/g, "-");
    return whole ? [whole] : [];
  }

  private attach(key: string, chunkId: string): void {
    const set = this.nodeToChunks.get(key) ?? new Set<string>();
    set.add(chunkId);
    this.nodeToChunks.set(key, set);
  }

  private detach(key: string, chunkId: string): void {
    const set = this.nodeToChunks.get(key);
    if (!set) return;
    set.delete(chunkId);
    if (set.size === 0) this.nodeToChunks.delete(key);
  }

  /**
   * Ranks chunks by graph proximity to the nodes a question names.
   * A direct service match scores 1.0 per node; a neighbouring node scores 0.5.
   */
  rank(queryTerms: Iterable<string>, k: number): string[] {
    const matched = new Set<string>();
    for (const term of queryTerms) {
      if (this.nodeToChunks.has(term)) matched.add(term);
    }
    if (matched.size === 0) return [];

    const scores = new Map<string, number>();
    for (const node of matched) {
      for (const chunkId of this.nodeToChunks.get(node) ?? []) {
        const direct = this.ownNodes.get(chunkId) === node;
        scores.set(chunkId, (scores.get(chunkId) ?? 0) + (direct ? 1 : 0.5));
      }
    }
    return [...scores.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, k)
      .map(([id]) => id);
  }
}
