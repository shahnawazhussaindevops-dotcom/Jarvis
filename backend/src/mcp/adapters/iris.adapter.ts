import { config } from "../../config";
import { McpAdapter, type AdapterCategory } from "./base";

export class IrisAdapter extends McpAdapter {
  readonly id = "iris";
  // Shown to users under a neutral label. The id stays internal.
  readonly name = "Environment inventory";
  readonly category: AdapterCategory = "infrastructure";
  readonly defaultTools = ["topology lookup", "service dependency graph"];
  protected readonly endpoint = config.mcp.iris;
  protected readonly token = config.mcp.irisToken;

  /** Topology questions: clusters, VPC and NAT layout, service dependencies. Read-only tools only. */
  async topology(query: string): Promise<unknown> {
    const tool = await this.findTool(/search|query|describe|get|list|topology/i);
    return this.callTool(tool, { query });
  }

  /** Recent error log lines for one service, from the log store behind the inventory. Read-only tools only. */
  async errorLogs(service: string): Promise<unknown> {
    // Whole words only: "topology" contains "log", and a topology answer must never be read as error logs.
    const tool = await this.findTool(/(^|[_-])(logs?|clickhouse|errors?)($|[_-])/i);
    return this.callTool(tool, { service, level: "error", window: "15m" });
  }

  /** Free questions, used when no model key is configured. Returns the answer text only. */
  async ask(question: string): Promise<string> {
    const tool = await this.findTool(/ask|answer|chat|question|complete|generate/i);
    const result = await this.callTool(tool, { question });
    return toText(result);
  }
}

/** Pulls the readable text out of an MCP tool result, capped so one answer cannot flood a reply. */
function toText(result: unknown): string {
  const content = (result as { content?: { type?: string; text?: string }[] } | null)?.content;
  const text = Array.isArray(content)
    ? content.filter((part) => part?.type === "text" && typeof part.text === "string").map((part) => part.text).join("\n").trim()
    : JSON.stringify(result ?? "");
  return text.slice(0, 6000);
}
