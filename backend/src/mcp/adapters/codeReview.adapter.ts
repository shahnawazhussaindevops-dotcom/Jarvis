import { config } from "../../config";
import { McpAdapter, type AdapterCategory } from "./base";

export class CodeReviewAdapter extends McpAdapter {
  readonly id = "code-review";
  readonly name = "Code Review";
  readonly category: AdapterCategory = "code";
  readonly defaultTools = ["Merge request diff analysis", "Reliability hazard checks", "Secret leak checks"];
  protected readonly endpoint = config.mcp.codeReview;
  protected readonly token = "";

  /** Reviews one merge request for reliability hazards (pools, timeouts, log levels, secrets). */
  async reviewMergeRequest(reference: string): Promise<unknown> {
    const tool = await this.findTool(/review|diff|analy|merge|get/i);
    return this.callTool(tool, { reference });
  }
}
