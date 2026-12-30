import { HttpError } from "../http";
import { errorMessage } from "../sanitizer";
import { assertReadOnlyMcpTool } from "./guard";

/**
 * JSON-RPC 2025-06-18 over Streamable HTTP. Accepts either a JSON body or an SSE stream,
 * keeps the Mcp-Session-Id handshake, and aborts on timeout.
 */

export interface McpTool {
  name: string;
  description?: string;
}

interface RpcEnvelope {
  id?: number;
  result?: unknown;
  error?: { code: number; message: string };
}

const PROTOCOL_VERSION = "2025-06-18";

function parseSse(raw: string, id: number | undefined): RpcEnvelope {
  for (const event of raw.split(/\r?\n\r?\n/)) {
    const data = event
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trim())
      .join("\n");
    if (!data) continue;
    const message = JSON.parse(data) as RpcEnvelope;
    if (id === undefined || message.id === id) return message;
  }
  throw new HttpError(502, "The MCP stream did not contain a matching response.", "mcp");
}

export class McpHttpClient {
  private sessionId: string | null = null;
  private nextId = 1;
  private initialized = false;

  constructor(
    private readonly label: string,
    private readonly url: string,
    private readonly token: string,
    private readonly timeoutMs = 15_000
  ) {}

  private headers(): Record<string, string> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      "MCP-Protocol-Version": PROTOCOL_VERSION,
    };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    if (this.sessionId) headers["Mcp-Session-Id"] = this.sessionId;
    return headers;
  }

  private async rpc(method: string, params?: unknown, notification = false): Promise<unknown> {
    const id = notification ? undefined : this.nextId++;
    const body = JSON.stringify({ jsonrpc: "2.0", method, ...(params !== undefined ? { params } : {}), ...(id !== undefined ? { id } : {}) });
    let res: Response;
    try {
      res = await fetch(this.url, { method: "POST", headers: this.headers(), body, signal: AbortSignal.timeout(this.timeoutMs) });
    } catch (err) {
      throw new HttpError(504, `${this.label} did not respond: ${errorMessage(err)}`, "mcp");
    }
    const session = res.headers.get("mcp-session-id");
    if (session) this.sessionId = session;
    if (notification) return null;
    if (!res.ok) {
      throw new HttpError(502, `${this.label} responded with HTTP ${res.status}.`, "mcp");
    }
    const raw = await res.text();
    const contentType = res.headers.get("content-type") ?? "";
    const envelope = contentType.includes("text/event-stream") ? parseSse(raw, id) : (JSON.parse(raw) as RpcEnvelope);
    if (envelope.error) {
      throw new HttpError(502, `${this.label}: ${errorMessage(new Error(envelope.error.message))}`, "mcp");
    }
    return envelope.result;
  }

  async initialize(): Promise<void> {
    if (this.initialized) return;
    await this.rpc("initialize", {
      protocolVersion: PROTOCOL_VERSION,
      capabilities: {},
      clientInfo: { name: "jarvis-backend", version: "4.0.0" },
    });
    await this.rpc("notifications/initialized", undefined, true);
    this.initialized = true;
  }

  async listTools(): Promise<McpTool[]> {
    await this.initialize();
    const result = (await this.rpc("tools/list", {})) as { tools?: McpTool[] } | null;
    return result?.tools ?? [];
  }

  async callReadOnlyTool(name: string, args: Record<string, unknown>): Promise<unknown> {
    assertReadOnlyMcpTool(this.label, name);
    await this.initialize();
    return this.rpc("tools/call", { name, arguments: args });
  }
}
