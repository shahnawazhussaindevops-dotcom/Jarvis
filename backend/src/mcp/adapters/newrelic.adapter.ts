import { config } from "../../config";
import { HttpError, requestJson } from "../../http";
import { appName } from "../../validation";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

interface NerdGraphNrql {
  data?: { actor?: { account?: { nrql?: { results?: unknown[] } } } };
  errors?: { message: string }[];
}

export class NewRelicAdapter extends BaseAdapter {
  readonly id = "newrelic";
  readonly name = "New Relic";
  readonly category: AdapterCategory = "observability";
  readonly defaultTools = [
    "Golden signals (RPM, error %, P95/P99)",
    "HTTP status mix (4xx and 428 apart from 5xx)",
    "TransactionError classes",
    "Pod restarts, CPU and memory",
    "Active AI incidents",
  ];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.newRelic.apiKey.length > 0;
  }

  /** Runs read-only NRQL through NerdGraph on the configured account. */
  async nrql(query: string, timeoutMs = 20_000): Promise<unknown[]> {
    const body = {
      query:
        "query($accountId: Int!, $nrql: Nrql!) { actor { account(id: $accountId) { nrql(query: $nrql) { results } } } }",
      variables: { accountId: config.newRelic.accountId, nrql: query },
    };
    const res = await requestJson<NerdGraphNrql>(config.newRelic.endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json", "API-Key": config.newRelic.apiKey },
      body: JSON.stringify(body),
      timeoutMs,
    });
    if (res.errors?.length) {
      throw new HttpError(502, res.errors[0].message, "upstream");
    }
    return res.data?.actor?.account?.nrql?.results ?? [];
  }

  goldenSignals(application: string, minutes: number): Promise<unknown[]> {
    const app = appName(application);
    const window = Math.min(Math.max(Math.trunc(minutes), 1), 1440);
    return this.nrql(
      `SELECT rate(count(*), 1 minute) AS rpm, percentage(count(*), WHERE error IS true) AS errorPct, average(duration) AS avgSeconds, percentile(duration, 95, 99) AS p95p99 FROM Transaction WHERE appName = '${app}' SINCE ${window} minutes ago`
    );
  }

  /** HTTP status mix for one application: 4xx, the 428 precondition codes, and 5xx, kept apart on purpose. */
  statusMix(application: string, minutes: number, timeoutMs?: number): Promise<unknown[]> {
    const app = appName(application);
    const window = Math.min(Math.max(Math.trunc(minutes), 1), 1440);
    return this.nrql(
      `SELECT filter(count(*), WHERE httpResponseCode LIKE '4%') AS fourxx, filter(count(*), WHERE httpResponseCode = '428') AS status428, filter(count(*), WHERE httpResponseCode LIKE '5%') AS fivexx FROM Transaction WHERE appName = '${app}' SINCE ${window} minutes ago`,
      timeoutMs
    );
  }

  /** The most common error classes for one application. */
  errorClasses(application: string, minutes: number, timeoutMs?: number): Promise<unknown[]> {
    const app = appName(application);
    const window = Math.min(Math.max(Math.trunc(minutes), 1), 1440);
    return this.nrql(
      `SELECT count(*) FROM TransactionError WHERE appName = '${app}' SINCE ${window} minutes ago FACET error.class LIMIT 5`,
      timeoutMs
    );
  }

  /** Container restarts for pods whose names start with the application name. */
  podRestarts(application: string, minutes: number, timeoutMs?: number): Promise<unknown[]> {
    const app = appName(application);
    const window = Math.min(Math.max(Math.trunc(minutes), 1), 1440);
    return this.nrql(
      `SELECT max(restartCount) FROM K8sContainerSample WHERE podName LIKE '${app}%' FACET podName SINCE ${window} minutes ago LIMIT 5`,
      timeoutMs
    );
  }

  protected async probe() {
    await this.nrql("SELECT count(*) FROM Transaction SINCE 5 minutes ago LIMIT 1");
    return { message: "NerdGraph reachable for the configured account." };
  }
}
