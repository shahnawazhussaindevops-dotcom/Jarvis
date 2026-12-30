import { config } from "../../config";
import { McpAdapter, type AdapterCategory } from "./base";

export class CodeScoutAdapter extends McpAdapter {
  readonly id = "code-scout";
  readonly name = "Code Scout";
  readonly category: AdapterCategory = "code";
  readonly defaultTools = ["Cross-repo symbol search", "Route and exception locator", "Blast-radius mapping"];
  protected readonly endpoint = config.mcp.codeScout;
  protected readonly token = "";

  /** Finds where a symbol, route or exception is defined and called, across repositories. */
  async locate(symbol: string): Promise<unknown> {
    const tool = await this.findTool(/search|find|locate|symbol|query/i);
    return this.callTool(tool, { query: symbol });
  }
}
