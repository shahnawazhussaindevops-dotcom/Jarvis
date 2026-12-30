import { HttpError } from "../../http";
import { errorMessage } from "../../sanitizer";
import { McpHttpClient } from "../client";
import { isMutatingTool } from "../guard";

export type AdapterCategory = "observability" | "infrastructure" | "code";
export type AdapterMode = "rest" | "mcp" | "unconfigured";

export interface AdapterStatus {
  id: string;
  name: string;
  category: AdapterCategory;
  mode: AdapterMode;
  configured: boolean;
  readOnly: true;
  ok: boolean | null;
  message: string;
  checkedAt: string;
  tools: string[];
}

export interface ProbeResult {
  message: string;
  tools?: string[];
}

/** Shared shape for all 11 integrations: a probe that never throws into the caller. */
export abstract class BaseAdapter {
  abstract readonly id: string;
  abstract readonly name: string;
  abstract readonly category: AdapterCategory;
  abstract readonly defaultTools: string[];
  abstract mode(): AdapterMode;
  abstract isConfigured(): boolean;
  protected abstract probe(): Promise<ProbeResult>;

  async status(): Promise<AdapterStatus> {
    const base = {
      id: this.id,
      name: this.name,
      category: this.category,
      mode: this.mode(),
      readOnly: true as const,
      checkedAt: new Date().toISOString(),
    };
    if (!this.isConfigured()) {
      return {
        ...base,
        configured: false,
        ok: null,
        message: "Not configured in this environment. Add its credentials to enable live reads.",
        tools: this.defaultTools,
      };
    }
    try {
      const result = await this.probe();
      return { ...base, configured: true, ok: true, message: result.message, tools: result.tools ?? this.defaultTools };
    } catch (err) {
      return { ...base, configured: true, ok: false, message: errorMessage(err), tools: this.defaultTools };
    }
  }
}

/** Adapters whose upstream is a remote MCP server, reached over Streamable HTTP. */
export abstract class McpAdapter extends BaseAdapter {
  protected abstract readonly endpoint: string;
  protected abstract readonly token: string;
  private client: McpHttpClient | null = null;

  mode(): AdapterMode {
    return this.isConfigured() ? "mcp" : "unconfigured";
  }

  isConfigured(): boolean {
    return this.endpoint.length > 0;
  }

  protected get mcp(): McpHttpClient {
    if (!this.client) {
      this.client = new McpHttpClient(this.name, this.endpoint, this.token);
    }
    return this.client;
  }

  protected async probe(): Promise<ProbeResult> {
    const tools = await this.mcp.listTools();
    const readOnly = tools.map((tool) => tool.name).filter((name) => !isMutatingTool(name));
    return { message: `Connected. ${readOnly.length} read-only tools available.`, tools: readOnly.slice(0, 8) };
  }

  protected async findTool(pattern: RegExp): Promise<string> {
    const tools = await this.mcp.listTools();
    const match = tools.find((tool) => pattern.test(tool.name) && !isMutatingTool(tool.name));
    if (!match) {
      throw new HttpError(501, `${this.name} does not expose a read-only tool for this request.`, "unsupported");
    }
    return match.name;
  }

  protected callTool(tool: string, args: Record<string, unknown>): Promise<unknown> {
    return this.mcp.callReadOnlyTool(tool, args);
  }
}
