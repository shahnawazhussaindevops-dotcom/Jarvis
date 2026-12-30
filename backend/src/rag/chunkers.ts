import { parse } from "yaml";
import type { ChunkInput } from "./engine";
import type { DocType } from "./types";

/**
 * Structure-aware chunkers. A service is one chunk, never a slice of raw characters. Runbooks split on
 * headings and keep fenced code blocks whole.
 */

const NAME_KEYS = ["name", "service", "servicename", "app", "slug"];

type Scalar = string | number | boolean;

function scalar(value: unknown): string {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map(scalar).filter(Boolean).join(", ");
  return "";
}

function findRecords(doc: unknown): Record<string, unknown>[] {
  const isRecord = (item: unknown): item is Record<string, unknown> => Boolean(item) && typeof item === "object" && !Array.isArray(item);
  if (Array.isArray(doc)) return doc.filter(isRecord);
  if (doc && typeof doc === "object") {
    return Object.values(doc as Record<string, unknown>).flatMap((value) => (Array.isArray(value) ? value.filter(isRecord) : []));
  }
  return [];
}

/** One chunk per service in a service catalog. Keys are lowercased into metadata for exact matching. */
export function chunkServiceCatalog(yamlText: string, source: string, updatedAt: string): ChunkInput[] {
  const out: ChunkInput[] = [];
  for (const record of findRecords(parse(yamlText) as unknown)) {
    const name = NAME_KEYS.map((key) => scalar(record[key])).find(Boolean);
    if (!name) continue;
    const meta: Record<string, string> = { service: name };
    const fields: string[] = [];
    for (const [key, value] of Object.entries(record)) {
      const text = scalar(value);
      if (!text) continue;
      meta[key.toLowerCase()] = text;
      fields.push(`${key}: ${text}`);
    }
    out.push({
      id: `svc:${name.toLowerCase()}`,
      docType: "service_catalog",
      source,
      title: name,
      text: `Service ${name}. ${fields.join("; ")}`,
      meta,
      updatedAt,
      confidence: 1,
    });
  }
  return out;
}

/** One chunk per on-call shift entry. */
export function chunkRoster(yamlText: string, source: string, updatedAt: string): ChunkInput[] {
  const out: ChunkInput[] = [];
  const doc = parse(yamlText) as Record<string, unknown> | null;
  if (!doc || typeof doc !== "object") return out;
  for (const [group, value] of Object.entries(doc)) {
    const entries = Array.isArray(value) ? value : [value];
    entries.forEach((entry, index) => {
      const text = rosterText(entry);
      out.push({
        id: `shift:${group.toLowerCase()}:${index}`,
        docType: "oncall_shift" as DocType,
        source,
        title: `${group} shift ${index + 1}`,
        text,
        meta: { team: group.toLowerCase() },
        updatedAt,
        confidence: 1,
      });
    });
  }
  return out;
}

/** A roster line reads as "Monday day shift: Asha Rao". Map entries are flattened, never printed as JSON. */
function rosterText(entry: unknown): string {
  const direct = scalar(entry as Scalar);
  if (direct) return direct;
  if (entry && typeof entry === "object" && !Array.isArray(entry)) {
    return Object.entries(entry as Record<string, unknown>)
      .map(([key, value]) => `${key}: ${scalar(value as Scalar) || JSON.stringify(value)}`)
      .join("; ");
  }
  return JSON.stringify(entry);
}

function slug(input: string): string {
  return input.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}

/** Splits a markdown body into blocks at blank lines, never inside a fenced code block. */
function blocksOf(body: string[], maxChars: number): string[] {
  const blocks: string[] = [];
  let current: string[] = [];
  let size = 0;
  let inFence = false;
  for (const line of body) {
    if (line.trim().startsWith("```")) inFence = !inFence;
    if (!inFence && line.trim() === "" && size > maxChars) {
      blocks.push(current.join("\n").trim());
      current = [];
      size = 0;
      continue;
    }
    current.push(line);
    size += line.length + 1;
  }
  const tail = current.join("\n").trim();
  if (tail) blocks.push(tail);
  return blocks.filter(Boolean);
}

/** Heading-aware runbook chunker. Each chunk carries its section heading as the title. */
export function chunkMarkdown(markdown: string, source: string, docType: DocType, updatedAt: string, maxChars = 1800): ChunkInput[] {
  const sections: { heading: string; body: string[] }[] = [];
  let current = { heading: source, body: [] as string[] };
  let inFence = false;
  for (const line of markdown.split("\n")) {
    if (line.trim().startsWith("```")) inFence = !inFence;
    if (!inFence && /^#{1,3}\s/.test(line)) {
      sections.push(current);
      current = { heading: line.replace(/^#{1,3}\s*/, "").trim(), body: [] };
    } else {
      current.body.push(line);
    }
  }
  sections.push(current);

  const out: ChunkInput[] = [];
  for (const section of sections) {
    const blocks = blocksOf(section.body, maxChars);
    blocks.forEach((text, index) => {
      out.push({
        id: `${docType}:${slug(source)}:${slug(section.heading)}:${index}`,
        docType,
        source,
        title: section.heading,
        text,
        meta: {},
        updatedAt,
        confidence: 1,
      });
    });
  }
  return out;
}
