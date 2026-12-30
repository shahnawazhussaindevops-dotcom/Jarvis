import { redact } from "./sanitizer";

export class HttpError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, message: string, code = "error") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export interface RequestOptions extends RequestInit {
  timeoutMs?: number;
}

export interface TextResponse {
  status: number;
  headers: Headers;
  text: string;
}

export async function requestText(url: string, options: RequestOptions = {}): Promise<TextResponse> {
  const { timeoutMs = 15_000, ...init } = options;
  const res = await fetch(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  const text = await res.text();
  return { status: res.status, headers: res.headers, text };
}

export async function requestJson<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const { status, text } = await requestText(url, options);
  if (status < 200 || status >= 300) {
    const upstreamStatus = status >= 500 ? 502 : status === 401 || status === 403 ? 502 : status;
    throw new HttpError(upstreamStatus, `Upstream responded ${status}: ${redact(text.slice(0, 240))}`, "upstream");
  }
  if (!text) return {} as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new HttpError(502, "Upstream returned a non-JSON response.", "upstream");
  }
}

export function basicAuth(user: string, secret: string): string {
  return `Basic ${Buffer.from(`${user}:${secret}`, "utf8").toString("base64")}`;
}
