import { config } from "../../config";
import { HttpError, requestJson, requestText } from "../../http";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

function api(path: string): string {
  return `${config.gitlab.base}/api/v4${path}`;
}

function token(): string {
  if (!config.gitlab.token) {
    throw new HttpError(503, "GitLab token is not configured on this environment.", "unconfigured");
  }
  return config.gitlab.token;
}

export async function gitlabGet<T>(path: string): Promise<T> {
  return requestJson<T>(api(path), { headers: { "PRIVATE-TOKEN": token() }, timeoutMs: 15_000 });
}

export async function gitlabPost<T>(path: string, body: unknown): Promise<T> {
  return requestJson<T>(api(path), {
    method: "POST",
    headers: { "PRIVATE-TOKEN": token(), "Content-Type": "application/json" },
    body: JSON.stringify(body),
    timeoutMs: 20_000,
  });
}

const FILE_TTL_MS = 5 * 60 * 1000;
const fileCache = new Map<string, { at: number; value: string }>();

/** Reads a file from the source-of-truth repo, cached for five minutes. */
export async function readSourceFile(file: string): Promise<string> {
  const key = `${config.gitlab.jarvisProject}:${config.gitlab.jarvisRef}:${file}`;
  const hit = fileCache.get(key);
  if (hit && Date.now() - hit.at < FILE_TTL_MS) return hit.value;
  const { status, text } = await requestText(
    api(
      `/projects/${encodeURIComponent(config.gitlab.jarvisProject)}/repository/files/${encodeURIComponent(file)}/raw?ref=${encodeURIComponent(config.gitlab.jarvisRef)}`
    ),
    { headers: { "PRIVATE-TOKEN": token() }, timeoutMs: 15_000 }
  );
  if (status !== 200) {
    throw new HttpError(status === 404 ? 404 : 502, `${file} could not be read (HTTP ${status}).`, "upstream");
  }
  fileCache.set(key, { at: Date.now(), value: text });
  return text;
}

export class GitLabAdapter extends BaseAdapter {
  readonly id = "gitlab";
  readonly name = "GitLab";
  readonly category: AdapterCategory = "code";
  readonly defaultTools = ["Commits and pipelines (read)", "Job logs (read)", "Source-of-truth YAML reader"];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.gitlab.token.length > 0;
  }

  protected async probe() {
    await gitlabGet(`/projects/${encodeURIComponent(config.gitlab.jarvisProject)}`);
    return { message: "Source-of-truth project reachable." };
  }
}
