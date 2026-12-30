// Pass 2 suite: review queue lock-down, reviewed promotion, Slack domains, delta-only ingest with scrubbing,
// skip paths, and storage fallbacks. Runs the real Express app over HTTP against local stubs.
// Run with: npm run test:pass2 (from backend/).
import assert from "node:assert/strict";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import fs from "node:fs";
import zlib from "node:zlib";
import type { AddressInfo } from "node:net";

const BOT_SECRET = "test-bot-secret-0123456789abcdef";
const FAKE_TOKEN = "glpat-FAKE_TEST_VALUE_0001";
const jiraState = { variant: 1 };

function issue(key: string, summary: string, description: string, updated: string) {
  return {
    key,
    fields: {
      summary,
      description: { type: "doc", version: 1, content: [{ type: "paragraph", content: [{ type: "text", text: description }] }] },
      updated,
      resolution: { name: "Done" },
      status: { name: "Done" },
    },
  };
}

function jiraIssues() {
  const retryFix =
    jiraState.variant === 2
      ? "Fix: reset the retry budget on deploy and cap retries at 5."
      : "Fix: reset the retry budget on deploy.";
  return [
    issue(
      "SERVER-38001",
      "lastorder 504 spikes under load",
      `Customers saw 504 on lastorder. Root cause: connection pool exhausted to the order database. Fix: raised the pool max to 40 and added a queue timeout. A log line carried ${FAKE_TOKEN}.`,
      "2026-12-29T10:00:00.000+0530"
    ),
    issue("SERVER-38002", "pos webhook retries doubled", `Webhook retries doubled after a timeout change. Root cause: retry budget not reset. ${retryFix}`, "2026-12-29T11:00:00.000+0530"),
  ];
}

const CCBS = [
  {
    code: "CCB-1001",
    title: "Juno gateway config rollout",
    status: "Approved",
    environment: "Preprod",
    risk: "Medium",
    windowAt: "2026-12-31T10:00:00+05:30",
    windowEndAt: "2026-12-31T11:00:00+05:30",
    systemOwner: "juno.lead@lenskart.com",
    service: [{ team: "Juno Backend", approvers: ["approver.one@lenskart.com"] }],
    rollback: "Revert the gateway config to the previous tag and confirm lastorder returns 2xx.",
  },
  {
    code: "CCB-1002",
    title: "POS webhook timeout change",
    status: "Closed",
    environment: "Preprod",
    risk: "Low",
    windowAt: "2026-12-30T10:00:00+05:30",
    windowEndAt: "2026-12-30T11:00:00+05:30",
    systemOwner: "pos.lead@lenskart.com",
    service: [{ team: "POS Platform", approvers: ["approver.two@lenskart.com"] }],
    rollback: "",
  },
];

function startStub(): Promise<{ server: http.Server; base: string }> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let raw = "";
      req.on("data", (chunk) => (raw += chunk));
      req.on("end", () => {
        const send = (status: number, body: unknown) => {
          res.writeHead(status, { "content-type": "application/json" });
          res.end(JSON.stringify(body));
        };
        const url = req.url ?? "";
        const expectedBasic = `Basic ${Buffer.from("jarvis.bot@lenskart.com:test-jira-token").toString("base64")}`;
        if (url === "/jira/rest/api/3/search/jql" && req.method === "POST") {
          if (req.headers.authorization !== expectedBasic) return send(401, { errorMessages: ["bad auth"] });
          return send(200, { issues: jiraIssues(), isLast: true });
        }
        if (url === "/checkpoint/ccbs" && req.method === "GET") {
          if (req.headers.authorization !== "Bearer test-checkpoint-token") return send(401, { error: "bad token" });
          return send(200, CCBS);
        }
        send(404, { message: "not in stub" });
      });
    });
    server.listen(0, "127.0.0.1", () => resolve({ server, base: `http://127.0.0.1:${(server.address() as AddressInfo).port}` }));
  });
}

async function main(): Promise<void> {
  const { server, base } = await startStub();
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "jarvis-pass2-"));
  process.env.APP_ENV = "local";
  process.env.BRAIN_BOT_SECRET = BOT_SECRET;
  process.env.JIRA_BASE_URL = `${base}/jira`;
  process.env.JIRA_EMAIL = "jarvis.bot@lenskart.com";
  process.env.JIRA_API_TOKEN = "test-jira-token";
  process.env.CHECKPOINT_API_URL = `${base}/checkpoint`;
  process.env.CHECKPOINT_BOT_TOKEN = "test-checkpoint-token";
  process.env.CHECKPOINT_WEB_URL = "https://checkpoint.example.test";
  process.env.KNOWLEDGE_LOCAL_DIR = tmp;
  for (const name of ["GITLAB_AUTOMATION_TOKEN", "GITLAB_TOKEN", "IRIS_MCP_URL", "SIGNOZ_MCP_URL", "NEW_RELIC_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"]) {
    delete process.env[name];
  }

  const { app } = await import("../src/app");
  const { config } = await import("../src/config");
  const { setObjectStoreForTests, SNAPSHOT_KEY, VAULT_KEY, localStore, readVault, sha256 } = await import("../src/rag/storageSync");
  const { decodeSnapshot } = await import("../src/rag/snapshot");
  const { knowledgeEngine } = await import("../src/brain/knowledge");
  const { teamGuidance } = await import("../src/brain/knowledge");
  const { syncJira, distil, adfToText } = await import("../src/ingest/jiraIngestor");
  const { syncCheckpoint } = await import("../src/ingest/ccbIngestor");
  const { parseLesson } = await import("../src/brain/promotion");
  const { RagEngine } = await import("../src/rag/engine");

  // An in-memory object store. It counts writes, so the tests can prove what was and was not uploaded.
  const objects = new Map<string, { body: Buffer; sha256: string }>();
  const writes: string[] = [];
  setObjectStoreForTests({
    kind: "local",
    location: "memory://tests",
    async head(key) {
      const hit = objects.get(key);
      return hit ? { sha256: hit.sha256 } : null;
    },
    async get(key) {
      return objects.get(key)?.body ?? null;
    },
    async put(key, body, digest) {
      writes.push(key);
      objects.set(key, { body, sha256: digest });
    },
  });

  const appServer = await new Promise<http.Server>((resolve) => {
    const started = app.listen(0, "127.0.0.1", () => resolve(started));
  });
  const api = `http://127.0.0.1:${(appServer.address() as AddressInfo).port}/api`;

  async function call(pathname: string, init: { method?: string; body?: unknown; cookie?: string; secret?: boolean } = {}) {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (init.cookie) headers.cookie = `jarvis_session=${init.cookie}`;
    if (init.secret) headers["x-jarvis-bot-secret"] = BOT_SECRET;
    const res = await fetch(`${api}${pathname}`, {
      method: init.method ?? "GET",
      headers,
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    });
    const text = await res.text();
    let json: any = null;
    try {
      json = JSON.parse(text);
    } catch {
      json = text;
    }
    return { status: res.status, json, setCookie: res.headers.get("set-cookie") ?? "" };
  }

  async function login(email: string): Promise<string> {
    const res = await call("/auth/dev-login", { method: "POST", body: { email } });
    assert.equal(res.status, 200, `dev login failed for ${email}`);
    const token = res.setCookie.match(/jarvis_session=([^;]+)/)?.[1];
    assert.ok(token, "a session cookie must be issued");
    return token;
  }

  const ADMIN = "shah.hussain@lenskart.com";
  const NON_ADMIN = "jarvis.dev@lenskart.com";
  const adminCookie = await login(ADMIN);
  const nonAdminCookie = await login(NON_ADMIN);

  const tests: { name: string; run: () => Promise<void> }[] = [];
  const test = (name: string, run: () => Promise<void>) => tests.push({ name, run });
  let lessonAId = "";

  test("1. the review queue is locked to the platform team: no session 401, a signed-in non-admin 403, an admin 200", async () => {
    assert.equal((await call("/brain/gaps")).status, 401);
    const denied = await call("/brain/gaps", { cookie: nonAdminCookie });
    assert.equal(denied.status, 403);
    assert.doesNotMatch(JSON.stringify(denied.json), /items/, "a non-admin must learn nothing from the queue");
    const allowed = await call("/brain/gaps", { cookie: adminCookie });
    assert.equal(allowed.status, 200);
    assert.ok(Array.isArray(allowed.json.items));
  });

  test("2. the knowledge sync is for the bot or a platform admin only", async () => {
    assert.equal((await call("/rag/sync", { method: "POST" })).status, 403);
    assert.equal((await call("/rag/sync", { method: "POST", cookie: nonAdminCookie })).status, 403);
  });

  test("3. the Slack entry point accepts both company domains and refuses anyone else", async () => {
    const inDomain = await call("/brain/slack", {
      method: "POST",
      secret: true,
      body: { message: "Why is juno-hto-preprod-eks showing 5xx errors?", user_email: "someone.in@lenskart.in", user_name: "Someone", channel_id: "C1", thread_ts: "1767000000.000100" },
    });
    assert.equal(inDomain.status, 200, `lenskart.in must be accepted: ${JSON.stringify(inDomain.json)}`);
    assert.equal(typeof inDomain.json.reply, "string");

    const dotCom = await call("/brain/slack", { method: "POST", secret: true, body: { message: "hello there", email: "someone@lenskart.com" } });
    assert.equal(dotCom.status, 200, "lenskart.com must be accepted");

    const outsider = await call("/brain/slack", { method: "POST", secret: true, body: { message: "hello there", user_email: "someone@gmail.com" } });
    assert.equal(outsider.status, 400, "a public mail domain must be refused");
  });

  test("4. a lesson is promoted by an admin, then recalled, and a contradicting lesson supersedes it", async () => {
    await call("/brain/feedback", {
      method: "POST",
      cookie: adminCookie,
      body: { helpful: false, question: "Why do lastorder calls return 504 under load?", reply: "Check the pool.", channel: "web" },
    });
    const queue = await call("/brain/gaps", { cookie: adminCookie });
    const item = queue.json.items.find((entry: any) => String(entry.detail).includes("lastorder calls return 504 under load"));
    assert.ok(item, "the not-helpful answer must reach the queue");
    assert.equal(item.status, "open");
    assert.match(item.id, /^[a-f0-9]{16}$/);

    const lesson = {
      topic: "lastorder 504 under load",
      service: "juno-hto",
      symptoms: "lastorder endpoint returns 504 under load during peak traffic",
      rootCause: "connection pool to the order database is exhausted",
      verifiedFix: "raise the pool max to 40 and add a queue timeout",
      keywords: ["lastorder", "pool", "504"],
      confidence: 0.85,
    };

    const denied = await call(`/brain/gaps/${item.id}/promote`, { method: "POST", cookie: nonAdminCookie, body: lesson });
    assert.equal(denied.status, 403, "a non-admin must not promote");

    const promoted = await call(`/brain/gaps/${item.id}/promote`, { method: "POST", cookie: adminCookie, body: lesson });
    assert.equal(promoted.status, 200, JSON.stringify(promoted.json));
    assert.equal(promoted.json.saved, true);
    lessonAId = promoted.json.instinctId;
    assert.match(lessonAId, /^instinct:/);

    const engine = await knowledgeEngine(true);
    const hits = engine.retrieve("lastorder 504 under load connection pool exhausted", { k: 5 }).hits;
    assert.ok(hits.slice(0, 3).some((hit) => hit.chunk.id === lessonAId), "the promoted lesson must be recalled in the top three");

    const again = await call(`/brain/gaps/${item.id}/promote`, { method: "POST", cookie: adminCookie, body: lesson });
    assert.equal(again.status, 409, "a queue item can only be promoted once");

    await call("/brain/feedback", {
      method: "POST",
      cookie: adminCookie,
      body: { helpful: false, question: "Why does lastorder return 504 when the pool is full?", reply: "Raise the pool.", channel: "web" },
    });
    const queue2 = await call("/brain/gaps", { cookie: adminCookie });
    const item2 = queue2.json.items.find((entry: any) => String(entry.detail).includes("when the pool is full"));
    assert.ok(item2);
    const contradicting = { ...lesson, verifiedFix: "raise the pool max to 60 and add a queue timeout", confidence: 0.9 };
    const superseding = await call(`/brain/gaps/${item2.id}/promote`, { method: "POST", cookie: adminCookie, body: contradicting });
    assert.equal(superseding.status, 200);
    assert.ok(superseding.json.superseded.includes(lessonAId), `the older lesson must be superseded: ${JSON.stringify(superseding.json)}`);

    const after = (await knowledgeEngine(true)).retrieve("lastorder 504 under load connection pool exhausted", { k: 5 }).hits;
    assert.ok(!after.some((hit) => hit.chunk.id === lessonAId), "a superseded lesson must never be recalled");
    assert.ok(after.some((hit) => hit.chunk.id === superseding.json.instinctId), "the newer lesson must be recalled");

    const queue3 = await call("/brain/gaps", { cookie: adminCookie });
    const done = queue3.json.items.find((entry: any) => entry.id === item.id);
    assert.equal(done.status, "promoted");
    assert.equal(done.reviewedBy, ADMIN, "the reviewer and the time are recorded against the item");
    assert.ok(done.reviewedAt);
  });

  test("5. the promoted lessons survive a save: the snapshot holds them and no superseded one", async () => {
    const stored = objects.get(SNAPSHOT_KEY);
    assert.ok(stored, "the snapshot must be saved");
    const chunks = decodeSnapshot(stored.body);
    assert.ok(chunks.some((chunk) => chunk.docType === "instinct" && chunk.text.includes("60")), "the newer lesson is saved");
    assert.ok(!chunks.some((chunk) => chunk.id === lessonAId), "the superseded lesson is not saved");
  });

  test("6. the lesson is validated and scrubbed: a short topic is refused, a credential in a field is redacted, confidence is clamped", async () => {
    assert.throws(() => parseLesson({ topic: "x", service: "juno-hto", symptoms: "abc def ghi", rootCause: "abc def ghi", verifiedFix: "abc def ghi" }));
    const clean = parseLesson({
      topic: "pool issue",
      service: "juno-hto",
      symptoms: `symptoms with ${FAKE_TOKEN} inside`,
      rootCause: "pool exhausted",
      verifiedFix: "raise the pool",
      keywords: [FAKE_TOKEN, "pool"],
      confidence: 3,
    });
    assert.doesNotMatch(clean.symptoms, /glpat-/);
    assert.ok(clean.keywords.every((keyword) => !keyword.includes("glpat-")));
    assert.equal(clean.confidence, 0.98);
  });

  test("7. the ingest pass: the first run adds the Jira and Checkpoint records and saves the snapshot", async () => {
    const res = await call("/rag/sync", { method: "POST", secret: true });
    assert.equal(res.status, 200, JSON.stringify(res.json));
    assert.equal(res.json.jira.status, "ok");
    assert.equal(res.json.jira.added, 2);
    assert.equal(res.json.checkpoint.status, "ok");
    assert.ok(res.json.checkpoint.added >= 4, "two change records and two team summaries");
    assert.equal(res.json.snapshot.uploaded, true);
  });

  test("8. the second pass re-indexes nothing and uploads nothing: deltas only, and an unchanged snapshot is skipped", async () => {
    const before = writes.length;
    const res = await call("/rag/sync", { method: "POST", secret: true });
    assert.equal(res.json.jira.added, 0);
    assert.equal(res.json.jira.updated, 0);
    assert.equal(res.json.jira.unchanged, 2);
    assert.equal(res.json.checkpoint.added, 0);
    assert.equal(res.json.checkpoint.updated, 0);
    assert.equal(res.json.snapshot.uploaded, false, "an unchanged index must not be uploaded again");
    assert.equal(writes.length, before, "no object may be written on an unchanged pass");
  });

  test("9. a changed Jira issue is the only thing re-indexed", async () => {
    jiraState.variant = 2;
    try {
      const res = await call("/rag/sync", { method: "POST", secret: true });
      assert.equal(res.json.jira.updated, 1);
      assert.equal(res.json.jira.unchanged, 1);
      assert.equal(res.json.jira.added, 0);
    } finally {
      jiraState.variant = 1;
    }
  });

  test("10. credentials never reach the index or the saved snapshot", async () => {
    const engine = await knowledgeEngine(true);
    const chunk = engine.get("jira:SERVER-38001");
    assert.ok(chunk, "the Jira chunk must be indexed");
    assert.match(chunk.text, /Root cause: connection pool exhausted/);
    assert.doesNotMatch(chunk.text, /glpat-/);
    const leaky = distil(issue("SERVER-9", "leaky", `Token ${FAKE_TOKEN} was pasted. Root cause: stale key. Fix: rotate it.`, "2026-12-29T10:00:00.000+0530"));
    assert.match(leaky.text, /\[REDACTED\]/, "a token in the first line is redacted before it is stored");
    assert.doesNotMatch(leaky.text, /glpat-/);
    const snapshotText = zlib.gunzipSync(objects.get(SNAPSHOT_KEY)!.body).toString("utf8");
    assert.doesNotMatch(snapshotText, /glpat-FAKE_TEST_VALUE_0001/, "the saved snapshot must hold no credential");
  });

  test("11. the distiller reads Atlassian text and labelled lines, and the Checkpoint summary lists approvers and rollback", async () => {
    assert.equal(adfToText({ type: "text", text: "plain" }), "plain");
    const distilled = distil(issue("SERVER-1", "sample", "First line. Root cause: cache stampede. Fix: add jitter.", "2026-12-29T10:00:00.000+0530"));
    assert.match(distilled.text, /Problem: sample/);
    assert.match(distilled.text, /Root cause: cache stampede/);
    assert.match(distilled.text, /Fix: add jitter/);

    const guidance = await teamGuidance("Juno Backend");
    assert.ok(guidance, "the team must have guidance from the change history");
    assert.ok(guidance.approvers.includes("approver.one@lenskart.com"));
    assert.ok(guidance.rollbacks[0].includes("Revert the gateway config"));
    assert.equal(await teamGuidance("No Such Team"), null);
  });

  test("12. each ingest source is skipped, with its reason, when its credentials are not set", async () => {
    const engine = new RagEngine();
    const savedJira = config.jira.apiToken;
    const savedBot = config.checkpoint.botToken;
    config.jira.apiToken = "";
    config.checkpoint.botToken = "";
    try {
      const jira = await syncJira(engine, { jiraSince: "" });
      assert.equal(jira.status, "skipped");
      assert.match(jira.reason ?? "", /not configured/);
      const checkpoint = await syncCheckpoint(engine);
      assert.equal(checkpoint.status, "skipped");
    } finally {
      config.jira.apiToken = savedJira;
      config.checkpoint.botToken = savedBot;
    }
  });

  test("13. the local store is a faithful round trip, and the infrastructure vault is read only", async () => {
    const dir = path.join(tmp, "roundtrip");
    const local = localStore(dir);
    const body = Buffer.from("hello knowledge", "utf8");
    const digest = sha256(body);
    await local.put("probe.bin", body, digest);
    assert.equal((await local.head("probe.bin"))?.sha256, digest);
    assert.deepEqual(await local.get("probe.bin"), body);
    assert.equal(await local.get("missing.bin"), null);

    const vault = { lastorder: { gateway: "juno-gw", cluster: "juno-hto-preprod-eks" } };
    objects.set(VAULT_KEY, { body: zlib.gzipSync(Buffer.from(JSON.stringify(vault))), sha256: "x" });
    const writesBefore = writes.length;
    const read = (await readVault()) as typeof vault | null;
    assert.equal(read?.lastorder.gateway, "juno-gw");
    assert.equal(writes.length, writesBefore, "the vault must never be written by Jarvis");

    // The inventory is not configured in this suite, so the vault stands in, and says it is a snapshot.
    const { groundEnvironment } = await import("../src/brain/grounding");
    const fallback = await groundEnvironment("what gateway serves lastorder?");
    assert.equal(fallback.status, "grounded");
    assert.match(fallback.facts[0], /Snapshot \(not live\)/);
    assert.match(fallback.facts[0], /juno-gw/);
  });

  test("14. the Slack feedback endpoint accepts the bot's own field names", async () => {
    const res = await call("/brain/slack/feedback", {
      method: "POST",
      secret: true,
      body: { helpful: true, question: "How do I get GitLab access?", reply: "Use the access request.", user_email: "someone@lenskart.in" },
    });
    assert.equal(res.status, 200);
  });

  let passed = 0;
  const failures: string[] = [];
  for (const { name, run } of tests) {
    try {
      await run();
      passed++;
      console.log(`PASS ${name}`);
    } catch (err) {
      failures.push(name);
      console.log(`FAIL ${name}\n     ${err instanceof Error ? err.message : String(err)}`);
    }
  }
  console.log(`\n${passed}/${tests.length} passed`);
  appServer.close();
  server.close();
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(failures.length > 0 ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
