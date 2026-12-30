import type { BaseAdapter } from "./base";
import { IrisAdapter } from "./iris.adapter";
import { NewRelicAdapter } from "./newrelic.adapter";
import { PrometheusAdapter } from "./prometheus.adapter";
import { SignozAdapter } from "./signoz.adapter";
import { ClickHouseAdapter } from "./clickhouse.adapter";
import { GitLabAdapter } from "./gitlab.adapter";
import { CloudflareAdapter } from "./cloudflare.adapter";
import { AkamaiAdapter } from "./akamai.adapter";
import { JiraReadonlyAdapter } from "./jiraReadonly.adapter";
import { CodeScoutAdapter } from "./codeScout.adapter";
import { CodeReviewAdapter } from "./codeReview.adapter";

export const iris = new IrisAdapter();
export const newRelic = new NewRelicAdapter();
export const prometheus = new PrometheusAdapter();
export const signoz = new SignozAdapter();
export const clickhouse = new ClickHouseAdapter();
export const gitlab = new GitLabAdapter();
export const cloudflare = new CloudflareAdapter();
export const akamai = new AkamaiAdapter();
export const jira = new JiraReadonlyAdapter();
export const codeScout = new CodeScoutAdapter();
export const codeReview = new CodeReviewAdapter();

/** Internal adapter registry. Public UI listings must use publicAdapters below. */
export const adapters: BaseAdapter[] = [
  iris,
  newRelic,
  prometheus,
  signoz,
  clickhouse,
  gitlab,
  cloudflare,
  akamai,
  jira,
  codeScout,
  codeReview,
];

/** Only these adapters are safe to enumerate in health, integration, and probe API responses. */
export const publicAdapters: BaseAdapter[] = [
  newRelic,
  prometheus,
  signoz,
  clickhouse,
  gitlab,
  cloudflare,
  akamai,
  jira,
  codeScout,
  codeReview,
];

export function findAdapter(id: string): BaseAdapter | undefined {
  return adapters.find((adapter) => adapter.id === id);
}

export function findPublicAdapter(id: string): BaseAdapter | undefined {
  return publicAdapters.find((adapter) => adapter.id === id);
}
