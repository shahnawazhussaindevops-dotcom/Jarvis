import { config } from "../../config";
import { McpAdapter, type AdapterCategory } from "./base";

export class AkamaiAdapter extends McpAdapter {
  readonly id = "akamai";
  readonly name = "Akamai";
  readonly category: AdapterCategory = "infrastructure";
  readonly defaultTools = ["Edge error diagnostics", "Origin latency"];
  protected readonly endpoint = config.mcp.akamai;
  protected readonly token = config.mcp.akamaiToken;

  /** CDN edge error and origin latency check for one hostname, read-only. */
  async edgeErrors(hostname: string): Promise<unknown> {
    const tool = await this.findTool(/error|latency|diagnos|report|get|list|query/i);
    return this.callTool(tool, { hostname });
  }
}
