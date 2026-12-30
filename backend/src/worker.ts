import { config } from "./config";
import { requestJson } from "./http";
import { errorMessage } from "./sanitizer";
import { listCcbs, type CcbRecord } from "./workflows/ccb.service";
import { runRagSync } from "./ingest/ragSync";

/**
 * CCB notifier. Every cycle it looks for change windows that open 10 to 35 minutes from now,
 * then posts a Block Kit reminder to the DataOps, DevOps and Tech Uptime channels.
 * Each window is announced once per channel per process, so a restart can repeat at most one reminder.
 */

const MIN_LEAD_MIN = 10;
const MAX_LEAD_MIN = 35;
const CLOSED = /closed|rejected|cancel|done|completed|failed/i;
const sent = new Set<string>();

const CHANNELS = [
  { name: "DataOps", id: config.slack.ccbChannels.dataops },
  { name: "DevOps", id: config.slack.ccbChannels.devops },
  { name: "Tech Uptime", id: config.slack.ccbChannels.techUptime },
];

function istLabel(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }) + " IST";
}

function dueInWindow(ccb: CcbRecord, now: number): number | null {
  if (CLOSED.test(ccb.status)) return null;
  const start = Date.parse(ccb.windowAt);
  if (Number.isNaN(start)) return null;
  const leadMin = Math.round((start - now) / 60_000);
  return leadMin >= MIN_LEAD_MIN && leadMin <= MAX_LEAD_MIN ? leadMin : null;
}

function blocksFor(ccb: CcbRecord, leadMin: number) {
  const services = ccb.services.map((service) => service.team).join(", ") || "not listed";
  return [
    {
      type: "header",
      text: { type: "plain_text", text: `Change window in T-${leadMin}m`, emoji: false },
    },
    {
      type: "section",
      fields: [
        { type: "mrkdwn", text: `*Change*\n${ccb.code}` },
        { type: "mrkdwn", text: `*Environment*\n${ccb.environment || "n/a"}` },
        { type: "mrkdwn", text: `*Window (IST)*\n${istLabel(ccb.windowAt)}` },
        { type: "mrkdwn", text: `*Risk*\n${ccb.risk || "n/a"}` },
        { type: "mrkdwn", text: `*Teams*\n${services}` },
        { type: "mrkdwn", text: `*Owner*\n${ccb.systemOwner || "n/a"}` },
      ],
    },
    {
      type: "section",
      text: { type: "mrkdwn", text: `${ccb.title}` },
    },
    ...(ccb.link
      ? [
          {
            type: "actions",
            elements: [{ type: "button", text: { type: "plain_text", text: "Open in Checkpoint", emoji: false }, url: ccb.link }],
          },
        ]
      : []),
  ];
}

async function post(channel: { name: string; id: string }, ccb: CcbRecord, leadMin: number): Promise<void> {
  const key = `${channel.id}:${ccb.code}:${ccb.windowAt}`;
  if (sent.has(key)) return;
  const res = await requestJson<{ ok?: boolean; error?: string }>("https://slack.com/api/chat.postMessage", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${config.slack.botToken}`,
      "Content-Type": "application/json; charset=utf-8",
    },
    body: JSON.stringify({
      channel: channel.id,
      text: `Change ${ccb.code} opens in ${leadMin} minutes.`,
      blocks: blocksFor(ccb, leadMin),
    }),
    timeoutMs: 15_000,
  });
  if (!res.ok) {
    throw new Error(`Slack rejected the message to ${channel.name}: ${res.error ?? "unknown error"}`);
  }
  sent.add(key);
}

export async function runCycle(): Promise<{ checked: number; notified: number }> {
  const listing = await listCcbs();
  if (!listing.configured) {
    return { checked: 0, notified: 0 };
  }
  const now = Date.now();
  let notified = 0;
  for (const ccb of listing.ccbs) {
    const leadMin = dueInWindow(ccb, now);
    if (leadMin === null) continue;
    for (const channel of CHANNELS) {
      try {
        await post(channel, ccb, leadMin);
        notified += 1;
      } catch (err) {
        console.error(`[jarvis-worker] ${errorMessage(err)}`);
      }
    }
  }
  return { checked: listing.ccbs.length, notified };
}

async function loop(): Promise<void> {
  if (!config.slack.botToken) {
    console.log("[jarvis-worker] Slack is not configured. The worker is idle until SLACK_BOT_TOKEN is set.");
  }
  let lastIngest = 0;
  while (true) {
    try {
      const result = await runCycle();
      console.log(`[jarvis-worker] cycle complete: checked ${result.checked}, notified ${result.notified}`);
    } catch (err) {
      console.error(`[jarvis-worker] cycle failed: ${errorMessage(err)}`);
    }
    // Knowledge ingest runs on its own, slower interval. Each source is skipped when its credentials are not set.
    if (Date.now() - lastIngest >= config.ingestIntervalMs) {
      lastIngest = Date.now();
      try {
        const sync = await runRagSync();
        console.log(
          `[jarvis-worker] knowledge sync: jira ${sync.jira.status} (+${sync.jira.added} ~${sync.jira.updated} =${sync.jira.unchanged}), checkpoint ${sync.checkpoint.status} (+${sync.checkpoint.added} ~${sync.checkpoint.updated} =${sync.checkpoint.unchanged})`
        );
      } catch (err) {
        console.error(`[jarvis-worker] knowledge sync failed: ${errorMessage(err)}`);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, config.workerIntervalMs));
  }
}

if (require.main === module) {
  void loop();
}
