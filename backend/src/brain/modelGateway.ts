import { config } from "../config";
import { requestJson } from "../http";

/**
 * Provider-agnostic model gateway. Two tiers: "fast" for lookups and slot-filling, "deep" for multi-signal
 * reasoning. Providers are chosen by configuration. When no key is set, complete() returns null and the caller
 * uses its deterministic, data-grounded answer.
 *
 * Internal names are used only in configuration and code. Users never see provider or model names.
 */

export type Tier = "fast" | "deep";
export interface GatewayMessage {
  role: "user" | "assistant";
  text: string;
}
export interface GatewayRequest {
  system: string;
  messages: GatewayMessage[];
  tier?: Tier;
  maxTokens?: number;
  /** Optional reasoning ceiling for models that support a configurable thinking budget. */
  thinkingBudget?: number;
}

export type Post = (url: string, body: unknown, headers: Record<string, string>) => Promise<unknown>;

interface Provider {
  readonly id: "hydrogen" | "anthropic";
  available(): boolean;
  complete(request: GatewayRequest, model: string, post: Post): Promise<string>;
}

const defaultPost: Post = (url, body, headers) =>
  requestJson<unknown>(url, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body), timeoutMs: 45_000 });

const hydrogen: Provider = {
  id: "hydrogen",
  available: () => config.gemini.apiKey.length > 0,
  async complete(request, model, post) {
    const data = (await post(
      `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent`,
      {
        systemInstruction: { parts: [{ text: request.system }] },
        contents: request.messages.map((message) => ({
          role: message.role === "assistant" ? "model" : "user",
          parts: [{ text: message.text }],
        })),
        generationConfig: {
          temperature: 0.2,
          maxOutputTokens: request.maxTokens ?? 1200,
          ...(model.startsWith("gemini-2.5") && request.thinkingBudget && request.thinkingBudget > 0
            ? { thinkingConfig: { thinkingBudget: Math.min(request.thinkingBudget, 4096) } }
            : {}),
        },
      },
      { "x-goog-api-key": config.gemini.apiKey }
    )) as { candidates?: { content?: { parts?: { text?: string }[] } }[] };
    return (data.candidates?.[0]?.content?.parts ?? []).map((part) => part.text ?? "").join("").trim();
  },
};

const anthropic: Provider = {
  id: "anthropic",
  available: () => config.anthropic.apiKey.length > 0,
  async complete(request, model, post) {
    const data = (await post(
      "https://api.anthropic.com/v1/messages",
      {
        model,
        max_tokens: request.maxTokens ?? 1200,
        temperature: 0.2,
        system: request.system,
        messages: request.messages.map((message) => ({ role: message.role, content: message.text })),
      },
      { "x-api-key": config.anthropic.apiKey, "anthropic-version": "2023-06-01" }
    )) as { content?: { type?: string; text?: string }[] };
    return (data.content ?? [])
      .filter((block) => block.type === "text")
      .map((block) => block.text ?? "")
      .join("")
      .trim();
  },
};

const PROVIDERS: Provider[] = [hydrogen, anthropic];

/** The provider the gateway will use, honouring MODEL_PROVIDER. Null when none is configured. */
export function activeProvider(): Provider | null {
  const preference = config.modelProvider.toLowerCase();
  const candidates = preference === "auto" ? PROVIDERS : PROVIDERS.filter((provider) => provider.id === preference);
  return candidates.find((provider) => provider.available()) ?? null;
}

export function modelFor(provider: Provider, tier: Tier): string {
  if (provider.id === "hydrogen") {
    // The deep model is opt-in. An unset deep model never makes a deep request disappear or fail;
    // it safely uses the already configured fast model instead.
    return tier === "deep" && config.gemini.deepModel ? config.gemini.deepModel : config.gemini.model;
  }
  return tier === "deep" ? config.anthropic.deepModel || config.anthropic.model : config.anthropic.model;
}

/** Runs one model turn. Returns null when no provider is configured or the call fails. */
export async function complete(request: GatewayRequest, post: Post = defaultPost): Promise<{ text: string; provider: string; model: string } | null> {
  const provider = activeProvider();
  if (!provider) return null;
  const model = modelFor(provider, request.tier ?? "fast");
  try {
    const text = await provider.complete(request, model, post);
    return text ? { text, provider: provider.id, model } : null;
  } catch {
    return null;
  }
}
