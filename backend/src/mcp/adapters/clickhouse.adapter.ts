import { config } from "../../config";
import { HttpError, basicAuth, requestText } from "../../http";
import { redact } from "../../sanitizer";
import { BaseAdapter, type AdapterCategory, type AdapterMode } from "./base";

/** Log sources Jarvis may read. Anything else is refused before a query is built. */
export const LOG_SOURCES = [
  "pos-logs-clickhouse",
  "juno-logs-clickhouse",
  "scm-logs-clickhouse",
  "cosmos-mum-logs-clickhouse",
] as const;

export type LogSource = (typeof LOG_SOURCES)[number];

const IDENT_RX = /^[A-Za-z0-9_]{1,64}$/;
const CONTAINS_RX = /^[\w .:/-]{1,80}$/;

export class ClickHouseAdapter extends BaseAdapter {
  readonly id = "clickhouse";
  readonly name = "ClickHouse";
  readonly category: AdapterCategory = "observability";
  readonly defaultTools = ["Scoped log search (time window, LIMIT up to 100)"];

  mode(): AdapterMode {
    return this.isConfigured() ? "rest" : "unconfigured";
  }

  isConfigured(): boolean {
    return config.clickhouse.url.length > 0;
  }

  /** Sends one statement with readonly=1 so the server enforces read-only, whatever the SQL says. */
  private async run(sql: string): Promise<string> {
    const headers: Record<string, string> = { "Content-Type": "text/plain" };
    if (config.clickhouse.user) {
      headers.Authorization = basicAuth(config.clickhouse.user, config.clickhouse.password);
    }
    const { status, text } = await requestText(`${config.clickhouse.url}/?readonly=1`, {
      method: "POST",
      headers,
      body: sql,
      timeoutMs: 20_000,
    });
    if (status !== 200) {
      throw new HttpError(502, `ClickHouse responded ${status}: ${redact(text.slice(0, 200))}`, "upstream");
    }
    return text;
  }

  /** Narrow, bounded log search. The time window and row cap are always applied. */
  async scopedLogs(source: string, minutes: number, limit: number, contains?: string): Promise<string> {
    if (!(LOG_SOURCES as readonly string[]).includes(source)) {
      throw new HttpError(400, "That log source is not on the allow-list.", "validation");
    }
    const table = config.clickhouse.logTable;
    const timeColumn = config.clickhouse.timeColumn;
    if (!IDENT_RX.test(table) || !IDENT_RX.test(timeColumn)) {
      throw new HttpError(500, "ClickHouse table settings are invalid.", "config");
    }
    const window = Math.min(Math.max(Math.trunc(minutes), 1), 60);
    const rows = Math.min(Math.max(Math.trunc(limit), 1), 100);
    const filter =
      contains && CONTAINS_RX.test(contains)
        ? ` AND positionCaseInsensitive(toString(message), '${contains}') > 0`
        : "";
    const sql =
      `SELECT * FROM \`${source}\`.\`${table}\` ` +
      `WHERE \`${timeColumn}\` >= now() - INTERVAL ${window} MINUTE${filter} ` +
      `ORDER BY \`${timeColumn}\` DESC LIMIT ${rows} FORMAT JSONEachRow`;
    return this.run(sql);
  }

  protected async probe() {
    await this.run("SELECT 1 FORMAT JSONEachRow");
    return { message: "Query endpoint reachable, read-only mode enforced." };
  }
}
