"use client";

import { useMemo, useState } from "react";
import { Badge } from "@/components/ui";

/**
 * Renders the diagram JSON Jarvis returns as live inline SVG.
 * Layout is a left-to-right layered graph. Edges carry a slow dash flow that stops under reduced motion.
 */

interface DiagramNode {
  id: string;
  label: string;
}

interface DiagramEdge {
  from: string;
  to: string;
  label?: string;
}

interface DiagramSpec {
  nodes: DiagramNode[];
  edges: DiagramEdge[];
}

const MAX_NODES = 12;
const NODE_W = 176;
const NODE_H = 56;
const COL_GAP = 84;
const ROW_GAP = 26;
const PAD = 16;

function parseSpec(source: string): DiagramSpec | null {
  try {
    const data = JSON.parse(source) as Partial<DiagramSpec>;
    if (!Array.isArray(data.nodes) || !Array.isArray(data.edges)) return null;
    const nodes = data.nodes
      .filter((n): n is DiagramNode => typeof n?.id === "string" && typeof n?.label === "string")
      .slice(0, MAX_NODES);
    const ids = new Set(nodes.map((n) => n.id));
    const edges = data.edges.filter(
      (e): e is DiagramEdge => typeof e?.from === "string" && typeof e?.to === "string" && ids.has(e.from) && ids.has(e.to)
    );
    return nodes.length ? { nodes, edges } : null;
  } catch {
    return null;
  }
}

function layout(spec: DiagramSpec) {
  const level = new Map<string, number>();
  spec.nodes.forEach((n) => level.set(n.id, 0));
  // Longest-path layering. The bounded loop keeps cyclic input from running forever.
  for (let pass = 0; pass < spec.nodes.length; pass++) {
    for (const edge of spec.edges) {
      const next = (level.get(edge.from) ?? 0) + 1;
      if (next > (level.get(edge.to) ?? 0)) level.set(edge.to, next);
    }
  }

  const columns = new Map<number, DiagramNode[]>();
  for (const node of spec.nodes) {
    const col = level.get(node.id) ?? 0;
    columns.set(col, [...(columns.get(col) ?? []), node]);
  }

  const colCount = Math.max(...columns.keys()) + 1;
  const rowCount = Math.max(...[...columns.values()].map((c) => c.length));
  const width = colCount * NODE_W + (colCount - 1) * COL_GAP + PAD * 2;
  const height = rowCount * NODE_H + (rowCount - 1) * ROW_GAP + PAD * 2;

  const position = new Map<string, { x: number; y: number }>();
  for (const [col, nodes] of columns) {
    const offset = ((rowCount - nodes.length) * (NODE_H + ROW_GAP)) / 2;
    nodes.forEach((node, row) => {
      position.set(node.id, {
        x: PAD + col * (NODE_W + COL_GAP),
        y: PAD + offset + row * (NODE_H + ROW_GAP),
      });
    });
  }
  return { width, height, position };
}

function clip(text: string, max = 26): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

export function DiagramView({ source }: { source: string }) {
  const [view, setView] = useState<"diagram" | "source">("diagram");
  const spec = useMemo(() => parseSpec(source), [source]);
  const drawing = useMemo(() => (spec ? layout(spec) : null), [spec]);

  return (
    <figure className="my-4 overflow-hidden rounded-2xl border border-border bg-card shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <Badge tone="brand">Diagram</Badge>
        <div role="group" aria-label="Diagram view" className="inline-flex rounded-xl border border-border p-0.5">
          {(["diagram", "source"] as const).map((mode) => (
            <button
              key={mode}
              type="button"
              aria-pressed={view === mode}
              onClick={() => setView(mode)}
              className={`focus-ring hit rounded-lg px-3 py-1 font-display text-sm font-semibold transition-colors duration-200 ${
                view === mode ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {mode === "diagram" ? "Diagram" : "Source"}
            </button>
          ))}
        </div>
      </div>

      {view === "source" || !spec || !drawing ? (
        <pre className="scroll-thin overflow-x-auto p-4 font-mono text-[13px] leading-6 text-foreground">
          <code>{source}</code>
        </pre>
      ) : (
        <div className="scroll-thin overflow-x-auto p-3">
          <svg
            role="img"
            aria-label="Request path diagram"
            viewBox={`0 0 ${drawing.width} ${drawing.height}`}
            width={drawing.width}
            height={drawing.height}
            className="mx-auto block max-w-none"
          >
            <defs>
              <marker id="jarvis-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" style={{ fill: "rgb(var(--accent))" }} />
              </marker>
            </defs>

            {spec.edges.map((edge, index) => {
              const a = drawing.position.get(edge.from);
              const b = drawing.position.get(edge.to);
              if (!a || !b) return null;
              const x1 = a.x + NODE_W;
              const y1 = a.y + NODE_H / 2;
              const x2 = b.x;
              const y2 = b.y + NODE_H / 2;
              const mid = (x1 + x2) / 2;
              return (
                <g key={`${edge.from}-${edge.to}-${index}`}>
                  <path
                    d={`M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`}
                    fill="none"
                    strokeWidth={1.75}
                    strokeDasharray="6 6"
                    markerEnd="url(#jarvis-arrow)"
                    className="animate-scan-dash"
                    style={{ stroke: "rgb(var(--accent))" }}
                  />
                  {edge.label ? (
                    <text x={mid} y={(y1 + y2) / 2 - 7} textAnchor="middle" fontSize="11" style={{ fill: "rgb(var(--muted-foreground))" }} className="font-sans">
                      {clip(edge.label, 22)}
                    </text>
                  ) : null}
                </g>
              );
            })}

            {spec.nodes.map((node) => {
              const p = drawing.position.get(node.id);
              if (!p) return null;
              return (
                <g key={node.id} transform={`translate(${p.x} ${p.y})`}>
                  <title>{node.label}</title>
                  <rect width={NODE_W} height={NODE_H} rx={14} strokeWidth={1.25} style={{ fill: "rgb(var(--card))", stroke: "rgb(var(--primary))" }} />
                  <rect width={4} height={NODE_H - 16} x={0} y={8} rx={2} style={{ fill: "rgb(var(--accent))" }} />
                  <text x={NODE_W / 2 + 2} y={NODE_H / 2 + 5} textAnchor="middle" fontSize="13.5" fontWeight={600} style={{ fill: "rgb(var(--foreground))" }} className="font-display">
                    {clip(node.label)}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      )}
    </figure>
  );
}
