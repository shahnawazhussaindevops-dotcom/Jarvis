import { config } from "../../config";
import { HttpError, requestJson } from "../../http";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

const API = "https://api.cloudflare.com/client/v4";

interface VerifyResponse {
  success: boolean;
  result?: { status?: string };
}

interface GraphQlResponse {
  data?: unknown;
  errors?: { message: string }[];
}

export class CloudflareAdapter extends BaseAdapter {
  readonly id = "cloudflare";
  readonly name = "Cloudflare";
  readonly category: AdapterCategory = "infrastructure";
  readonly defaultTools = ["Token verification", "Firewall block and challenge summary"];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.cloudflare.apiToken.length > 0;
  }

  private headers(): Record<string, string> {
    return { Authorization: `Bearer ${config.cloudflare.apiToken}`, "Content-Type": "application/json" };
  }

  /** Edge WAF blocks and challenges over a recent window. Needs CLOUDFLARE_ZONE_ID and a zone-read token. */
  async blockedSummary(minutes: number): Promise<unknown> {
    if (!config.cloudflare.zoneId) {
      throw new HttpError(503, "CLOUDFLARE_ZONE_ID is not configured.", "unconfigured");
    }
    const window = Math.min(Math.max(Math.trunc(minutes), 5), 1440);
    const end = new Date();
    const start = new Date(end.getTime() - window * 60_000);
    const query =
      "query($zone: String!, $start: Time!, $end: Time!) { viewer { zones(filter: { zoneTag: $zone }) { " +
      "firewallEventsAdaptiveGroups(limit: 10, filter: { datetime_geq: $start, datetime_leq: $end, action_in: [\"block\", \"challenge\"] }) { count dimensions { action } } } } }";
    const res = await requestJson<GraphQlResponse>(`${API}/graphql`, {
      method: "POST",
      headers: this.headers(),
      body: JSON.stringify({
        query,
        variables: { zone: config.cloudflare.zoneId, start: start.toISOString(), end: end.toISOString() },
      }),
      timeoutMs: 20_000,
    });
    if (res.errors?.length) {
      throw new HttpError(502, res.errors[0].message, "upstream");
    }
    return res.data;
  }

  protected async probe() {
    const res = await requestJson<VerifyResponse>(`${API}/user/tokens/verify`, { headers: this.headers(), timeoutMs: 10_000 });
    if (!res.success || res.result?.status !== "active") {
      throw new HttpError(502, "The Cloudflare token is not active.", "upstream");
    }
    return { message: "Token verified (read-only use)." };
  }
}
