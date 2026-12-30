import { HttpError } from "../http";

/**
 * Every MCP tool call passes through here. Anything that looks like a write is refused,
 * even if the remote server advertises it. Creation of Jira tickets is a governed workflow,
 * never a tool call.
 */
export const MUTATING_TOOL_GUARD =
  /^(create|delete|remove|terminate|restart|reboot|update|patch|trigger|scale|kill|drop|put|post|assign|approve|reject|close|write)([_-]|$)/i;

export function isMutatingTool(toolName: string): boolean {
  return MUTATING_TOOL_GUARD.test(toolName.trim());
}

export function assertReadOnlyMcpTool(mcpId: string, toolName: string): void {
  if (isMutatingTool(toolName)) {
    throw new HttpError(403, `The read-only guard blocked "${toolName}" on ${mcpId}.`, "read_only_guard");
  }
}
