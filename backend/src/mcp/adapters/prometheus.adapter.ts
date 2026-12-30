import { config } from "../../config";
import { requestJson } from "../../http";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

interface PromResponse {
  status: string;
  data?: { resultType?: string; result?: unknown };
  error?: string;
}

export class PrometheusAdapter extends BaseAdapter {
  readonly id = "prometheus";
  readonly name = "Prometheus";
  readonly category: AdapterCategory = "observability";
  readonly defaultTools = ["Instant query (/api/v1/query)", "Range query (/api/v1/query_range)"];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.prometheusUrl.length > 0;
  }

  async instant(promql: string): Promise<unknown> {
    const url = `${config.prometheusUrl}/api/v1/query?query=${encodeURIComponent(promql)}`;
    const res = await requestJson<PromResponse>(url, { timeoutMs: 15_000 });
    return res.data?.result ?? [];
  }

  async rangeLastMinutes(promql: string, minutes: number, step = "60s"): Promise<unknown> {
    const span = Math.min(Math.max(Math.trunc(minutes), 1), 1440);
    const end = Math.floor(Date.now() / 1000);
    const start = end - span * 60;
    const url =
      `${config.prometheusUrl}/api/v1/query_range?query=${encodeURIComponent(promql)}` +
      `&start=${start}&end=${end}&step=${encodeURIComponent(step)}`;
    const res = await requestJson<PromResponse>(url, { timeoutMs: 20_000 });
    return res.data?.result ?? [];
  }

  protected async probe() {
    await this.instant("up");
    return { message: "Query API reachable." };
  }
}
