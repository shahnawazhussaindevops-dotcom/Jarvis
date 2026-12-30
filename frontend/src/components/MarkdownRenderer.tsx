import Link from "next/link";
import { Fragment, type ReactNode } from "react";
import { DiagramView } from "@/components/DiagramView";

/**
 * Renders the Markdown subset Jarvis produces: headings, lists, bold, inline code, links and fenced blocks.
 * Builds React nodes directly and never uses dangerouslySetInnerHTML, so model output cannot inject markup.
 */

type Block =
  | { kind: "heading"; level: number; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "ul" | "ol"; items: string[] }
  | { kind: "code"; lang: string; source: string };

function parseBlocks(input: string): Block[] {
  const lines = input.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    const fence = line.match(/^```\s*([\w-]*)\s*$/);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        body.push(lines[i]);
        i++;
      }
      i++; // closing fence, or end of input
      blocks.push({ kind: "code", lang: fence[1].toLowerCase(), source: body.join("\n") });
      continue;
    }

    if (!line.trim()) {
      i++;
      continue;
    }

    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      blocks.push({ kind: "heading", level: heading[1].length, text: heading[2].trim() });
      i++;
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
        i++;
      }
      blocks.push({ kind: "ul", items });
      continue;
    }

    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ""));
        i++;
      }
      blocks.push({ kind: "ol", items });
      continue;
    }

    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*[-*]\s|\s*\d+[.)]\s)/.test(lines[i])) {
      para.push(lines[i].trim());
      i++;
    }
    blocks.push({ kind: "paragraph", text: para.join(" ") });
  }
  return blocks;
}

const INLINE = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\s]+\))/g;

function inline(text: string): ReactNode[] {
  return text.split(INLINE).map((part, index) => {
    if (!part) return null;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={index} className="font-semibold text-foreground">{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={index} className="rounded-md bg-muted px-1.5 py-0.5 font-mono text-[0.88em] text-foreground">
          {part.slice(1, -1)}
        </code>
      );
    }
    const link = part.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
    if (link) {
      const [, label, href] = link;
      const cls = "font-medium text-secondary underline decoration-secondary/40 underline-offset-4 transition-colors duration-200 hover:decoration-secondary focus-ring rounded-sm";
      if (href.startsWith("/")) {
        return (
          <Link key={index} href={href} className={cls}>
            {label}
          </Link>
        );
      }
      if (/^https?:\/\//.test(href)) {
        return (
          <a key={index} href={href} target="_blank" rel="noopener noreferrer" className={cls}>
            {label}
          </a>
        );
      }
      return <Fragment key={index}>{label}</Fragment>;
    }
    return <Fragment key={index}>{part}</Fragment>;
  });
}

export function MarkdownRenderer({ source }: { source: string }) {
  const blocks = parseBlocks(source);
  return (
    <div className="space-y-3.5 text-[16px] leading-[1.6] text-foreground">
      {blocks.map((block, index) => {
        switch (block.kind) {
          case "heading": {
            const size = block.level <= 2 ? "text-lg md:text-xl" : "text-base";
            return (
              <h3 key={index} className={`font-display font-semibold tracking-tight text-foreground ${size} pt-1`}>
                {inline(block.text)}
              </h3>
            );
          }
          case "ul":
            return (
              <ul key={index} className="list-disc space-y-1.5 pl-5 marker:text-accent">
                {block.items.map((item, j) => (
                  <li key={j}>{inline(item)}</li>
                ))}
              </ul>
            );
          case "ol":
            return (
              <ol key={index} className="list-decimal space-y-1.5 pl-5 marker:font-semibold marker:text-accent">
                {block.items.map((item, j) => (
                  <li key={j}>{inline(item)}</li>
                ))}
              </ol>
            );
          case "code":
            if (block.lang === "diagram") return <DiagramView key={index} source={block.source} />;
            return (
              <pre key={index} className="scroll-thin overflow-x-auto rounded-xl border border-border bg-muted p-4 font-mono text-[13px] leading-6">
                <code>{block.source}</code>
              </pre>
            );
          case "paragraph":
            return <p key={index}>{inline(block.text)}</p>;
        }
      })}
    </div>
  );
}
