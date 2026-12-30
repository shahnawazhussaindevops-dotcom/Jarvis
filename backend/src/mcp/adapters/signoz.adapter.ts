import { config } from "../../config";
import { McpAdapter, type AdapterCategory } from "./base";

export class SignozAdapter extends McpAdapter {
  readonly id = "signoz";
  readonly name = "SigNoz";
  readonly category: AdapterCategory = "observability";
  readonly defaultTools = ["Trace search", "Service map latency", "Span error inspection"];
  protected readonly endpoint = config.mcp.signoz;
  protected readonly token = config.mcp.signozToken;

  /** Span and error inspection for one service, read-only. */
  async traceErrors(service: string): Promise<unknown> {
    const tool = await this.findTool(/trace|span|error|search|query|list/i);
    return this.callTool(tool, { service });
  }
}
