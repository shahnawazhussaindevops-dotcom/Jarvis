// Live telemetry suite. The trace source (SigNoz) is deliberately NOT configured here, so this proves the
// New Relic and inventory planes answer on their own. Runs in its own process because configuration is read once.
// Run with: npm run test:telemetry (from backend/).
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import type { AddressInfo } from "node:net";

const flags = { failTelemetry: false, slowErrorClasses: true };
const seen = { graphql: 0 };

function startStub(): Promise<{ server: http.Server; base: string }> {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let raw = "";
      req.on("data", (chunk) => (raw += chunk));
      req.on("end", () => {
        const send = (status: number, body: unknown) => {
          res.writeHead(status, { "content-type": "application/json" });
          res.end(typeof body === "string" ? body : JSON.stringify(body));
        };
        const url = req.url ?? "";
        if (url === "/mcp") {
          const msg = raw ? JSON.parse(raw) : {};
          if (msg.method === undefined || msg.method === "notifications/initialized") {
            res.writeHead(202);
            return res.end();
          }
          const reply = (result: unknown) => send(200, { jsonrpc: "2.0", id: msg.id, result });
          if (msg.method === "initialize") return reply({ protocolVersion: "2025-06-18", capabilities: {}, serverInfo: { name: "inventory", version: "1" } });
          if (msg.method === "tools/list") return reply({ tools: [{ name: "get_topology" }, { name: "query_error_logs" }] });
          if (msg.method === "tools/call") {
            if (msg.params?.name === "query_error_logs") {
              if (flags.failTelemetry) return send(500, "log store unavailable");
              return reply({ content: [{ type: "text", text: "juno-hto-preprod-eks error logs: 14 lines in 15 minutes, all 503 from the order database pool. A sample line carried glpat-FAKE_TEST_VALUE_0001." }] });
            }
            return reply({ content: [{ type: "text", text: "juno-hto-preprod-eks: 3 nodes, behind the Juno gateway." }] });
          }
          return reply({});
        }
        if (url === "/graphql") {
          seen.graphql += 1;
          if (flags.failTelemetry) return send(500, "upstream down");
          const nrql = String(JSON.parse(raw || "{}").variables?.nrql ?? "");
          if (nrql.includes("TransactionError")) {
            if (flags.slowErrorClasses) {
              // Answers after the per-source limit has passed, so the answer must not wait for it.
              setTimeout(() => send(200, { data: { actor: { account: { nrql: { results: [{ count: 9, "error.class": "PoolTimeout" }] } } } } }), 4000);
              return;
            }
            return send(200, { data: { actor: { account: { nrql: { results: [{ count: 9, "error.class": "PoolTimeout" }] } } } } });
          }
          if (nrql.includes("httpResponseCode")) {
            return send(200, { data: { actor: { account: { nrql: { results: [{ fourxx: 3, status428: 0, fivexx: 41 }] } } } } });
          }
          if (nrql.includes("K8sContainerSample")) {
            return send(200, { data: { actor: { account: { nrql: { results: [{ "max.restartCount": 2, podName: "juno-hto-7d9f" }] } } } } });
          }
          return send(200, { data: { actor: { account: { nrql: { results: [{ rpm: 120.5, errorPct: 1.2, avgSeconds: 0.4 }] } } } } });
        }
        send(404, { message: "not in stub" });
      });
    });
    server.listen(0, "127.0.0.1", () => resolve({ server, base: `http://127.0.0.1:${(server.address() as AddressInfo).port}` }));
  });
}

async function main(): Promise<void> {
  const { server, base } = await startStub();
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "jarvis-telemetry-"));
  process.env.IRIS_MCP_URL = `${base}/mcp`;
  process.env.NEW_RELIC_API_KEY = "test-newrelic-key";
  process.env.NEW_RELIC_GRAPHQL_URL = `${base}/graphql`;
  process.env.NEW_RELIC_ACCOUNT_ID = "146881";
  process.env.KNOWLEDGE_SYNC_ENABLED = "0";
  process.env.KNOWLEDGE_LOCAL_DIR = tmp;
  process.env.APP_ENV = "local";
  delete process.env.SIGNOZ_MCP_URL;
  delete process.env.GITLAB_AUTOMATION_TOKEN;
  delete process.env.GITLAB_TOKEN;
  delete process.env.GEMINI_API_KEY;
  delete process.env.ANTHROPIC_API_KEY;

  const { handleTurn } = await import("../src/brain/brain");
  const { signoz } = await import("../src/mcp/adapters");
  const { groundTelemetry, withTimeout } = await import("../src/brain/grounding");
  assert.equal(signoz.isConfigured(), false, "the trace source must be unset for this suite");

  const who = { email: "shah.hussain@lenskart.com", name: "Shah Hussain", source: "dev" };
  const ask = (message: string) => handleTurn({ message, history: [], who, threadKey: "web", offlineOnly: false });
  const tests: { name: string; run: () => Promise<void> }[] = [];
  const test = (name: string, run: () => Promise<void>) => tests.push({ name, run });

  test("1. the inventory and New Relic planes answer on their own when the trace source is unset", async () => {
    const answer = await ask("Why is juno-hto-preprod-eks showing a 6.18% error rate on /api/HTOService/lastorder?");
    assert.equal(answer.path, "knowledge");
    assert.match(answer.reply, /Live telemetry:/);
    assert.match(answer.reply, /error logs: 14 lines/, "the error-log plane must answer");
    assert.match(answer.reply, /Traffic and latency \(last 15 minutes\):/, "the New Relic golden signals must answer");
    assert.match(answer.reply, /rpm: 120\.5/);
    assert.match(answer.reply, /Environment inventory:/);
  });

  test("2. a slow source does not hold the answer: the limit is applied per source and the rest still come back", async () => {
    const started = Date.now();
    const answer = await ask("Is juno-hto-preprod-eks throwing 5xx errors and pod restarts right now?");
    const elapsed = Date.now() - started;
    assert.match(answer.reply, /Traffic and latency/, "the fast New Relic query must still arrive");
    assert.doesNotMatch(answer.reply, /PoolTimeout/, "the slow error-class query is cut off at its limit, not awaited");
    assert.ok(elapsed < 3800, `answer took ${elapsed} ms; the slow source must be limited to about 2.5 s`);
  });

  test("3. a question that names no service skips the live planes, and the answer says so only in the knowledge base form", async () => {
    const before = seen.graphql;
    const answer = await ask("Why are errors going up on the lastorder endpoint?");
    assert.doesNotMatch(answer.reply, /Live telemetry:/);
    assert.equal(seen.graphql, before, "no telemetry query may run without a named service");
  });

  test("4. non-metric questions never call the telemetry planes", async () => {
    const before = seen.graphql;
    const answer = await ask("What is the onboarding process for a new joiner?");
    assert.doesNotMatch(answer.reply, /Live telemetry:/);
    assert.equal(seen.graphql, before);
  });

  test("5. when every live plane fails, the answer falls back to the static knowledge base", async () => {
    flags.failTelemetry = true;
    try {
      const answer = await ask("Why is juno-hto-preprod-eks showing a 6.18% error rate on /api/HTOService/lastorder?");
      assert.match(answer.reply, /Here is what I can verify from the knowledge base:/);
      assert.doesNotMatch(answer.reply, /Live telemetry:/, "a failed plane must never be shown as live data");
    } finally {
      flags.failTelemetry = false;
    }
  });

  test("6. the per-source limit itself: a source that never answers is rejected at the limit", async () => {
    const never = new Promise<never>(() => {});
    const started = Date.now();
    await assert.rejects(withTimeout(never, 300));
    assert.ok(Date.now() - started < 1000);
  });

  test("7. telemetry is scrubbed: a credential inside a source result is redacted before it reaches the answer", async () => {
    const grounding = await groundTelemetry("Why is juno-hto-preprod-eks slow with errors?");
    const joined = grounding.facts.join("\n");
    assert.doesNotMatch(joined, /glpat-/);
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
  server.close();
  fs.rmSync(tmp, { recursive: true, force: true });
  process.exit(failures.length > 0 ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
