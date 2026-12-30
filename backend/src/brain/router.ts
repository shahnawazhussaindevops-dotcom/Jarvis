/**
 * Dual-path router. Every turn is one of:
 *  - knowledge: explain, research, debug, teach
 *  - request: an action, which goes through the capability registry and the confirm step
 *  - hybrid_onboarding: a newcomer who also asks for access, so both paths run
 */

export type Path = "knowledge" | "request" | "hybrid_onboarding";

const ACTION_VERB = /\b(give|grant|provision|set ?up|create|raise|open|file|submit|trigger|retry|restart|rerun|re-run|scaffold|revoke|approve|add me)\b/i;
const SLASH_ACTION = /^\s*\/(gitlab-access|gitlab-pipeline|gitlab-create|ccb\s+(new|create|raise))\b/i;
const NEWCOMER = /\b(joined|joining|new joiner|new hire|first day|day one|onboard\w*|just started)\b/i;

export interface Route {
  path: Path;
  wantsAction: boolean;
  wantsKnowledge: boolean;
}

export function routeTurn(message: string): Route {
  const wantsAction = SLASH_ACTION.test(message) || ACTION_VERB.test(message);
  const newcomer = NEWCOMER.test(message);
  const question = /\?|^\s*(why|how|what|who|when|where|explain|show|tell|list|is|are|does|do)\b/i.test(message);
  const wantsKnowledge = question || newcomer || !wantsAction;

  // A newcomer who also asks for access gets the knowledge brief and the request together.
  if (wantsAction && newcomer) return { path: "hybrid_onboarding", wantsAction: true, wantsKnowledge: true };
  // An action, even one phrased as a question, runs through the registry. Any explanation rides along.
  if (wantsAction) return { path: "request", wantsAction: true, wantsKnowledge: question };
  return { path: "knowledge", wantsAction: false, wantsKnowledge };
}
