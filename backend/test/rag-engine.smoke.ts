// RAG engine smoke suite. Run with: npm run test:rag (from backend/).
// Test secrets are assembled at runtime, so no token-shaped literal lives in this file.
import assert from "node:assert/strict";
import { RagEngine, estimateTokens } from "../src/rag/engine";
import { chunkMarkdown, chunkServiceCatalog } from "../src/rag/chunkers";
import { recordInstinct } from "../src/rag/instincts";
import { decodeSnapshot, encodeSnapshot, restoreEngine } from "../src/rag/snapshot";
import { scrub } from "../src/rag/sanitizer";

const NOW = Date.parse("2026-12-30T00:00:00Z");
const TS = "2026-12-29T00:00:00Z";

const SERVICES = `
services:
  - name: juno-hto
    vertical: Juno
    team: Juno Backend
    l1Owner: Juno Backend Lead
    l2Owner: Juno Platform
    cluster: juno-hto-preprod-eks
    clickhouseTable: juno-logs-clickhouse
  - name: pos-webservice
    vertical: POS
    team: POS Platform
    l1Owner: POS Platform Lead
    l2Owner: POS SRE
    cluster: pos-prod-eks
    clickhouseTable: pos-logs-clickhouse
  - name: scm-inventory
    vertical: SCM
    team: SCM Team
    l1Owner: SCM Lead
    cluster: scm-prod-eks
    clickhouseTable: scm-logs-clickhouse
`;

const ONBOARDING = `# Day one at Lenskart
## Verticals
POS, Juno, Nexs, SCM, Multiverse and Owndays. Each vertical owns its services and its log table.

## How a change reaches production
Preprod pipelines need a SERVER ticket key. Production releases need an approved Checkpoint change window (CCB) with a rollback step.

## Getting access
Ask for GitLab, SigNoz or AWS access. Each request opens a SERVER ticket and returns a receipt.
`;

const FENCE = "`".repeat(3);
const RUNBOOK = `# Auth errors
## WebServiceException Invalid user Unauthorized
A WebServiceException with "Invalid user: Unauthorized" is a client authentication failure. It shows as 4xx, not a 5xx outage.

${FENCE}
grep "Invalid user" /var/log/app.log
${FENCE}
Check the token issuer before scaling anything.
`;

const LASTORDER_RCA = {
  id: "juno-hto-auth-4xx",
  service: "juno-hto",
  topic: "Juno HTO lastorder auth 4xx",
  symptoms: "WebServiceException Invalid user Unauthorized on /api/HTOService/lastorder raises 4xx",
  rootCause: "Expired service token issued to the Juno HTO client",
  verifiedFix: "Rotate the client token and confirm the issuer clock. This is not a 5xx outage.",
  keywords: ["webserviceexception", "unauthorized", "lastorder", "4xx"],
  confidence: 0.9,
  updatedAt: TS,
};

function build(): RagEngine {
  const engine = new RagEngine();
  for (const chunk of chunkServiceCatalog(SERVICES, "services.yaml", TS)) engine.upsert(chunk);
  for (const chunk of chunkMarkdown(ONBOARDING, "Onboarding guide", "onboarding", TS)) engine.upsert(chunk);
  for (const chunk of chunkMarkdown(RUNBOOK, "Auth runbook", "runbook", TS)) engine.upsert(chunk);
  recordInstinct(engine, LASTORDER_RCA);
  return engine;
}

const tests: { name: string; run: () => void }[] = [];
const test = (name: string, run: () => void) => tests.push({ name, run });

test("1. chunk integrity: services are whole entities, code fences stay intact", () => {
  const services = chunkServiceCatalog(SERVICES, "services.yaml", TS);
  assert.equal(services.length, 3);
  const pos = services.find((chunk) => chunk.id === "svc:pos-webservice");
  assert.ok(pos);
  assert.match(pos.text, /l1Owner: POS Platform Lead/);
  assert.match(pos.text, /clickhouseTable: pos-logs-clickhouse/);
  const runbook = chunkMarkdown(RUNBOOK, "Auth runbook", "runbook", TS).find((chunk) => chunk.text.includes("grep"));
  assert.ok(runbook);
  assert.equal(runbook.text.split(FENCE).length - 1, 2, "the code block must not be split");
});

test("2. exact symbols + semantics: the failing-endpoint question surfaces the service card and the RCA in the top 2", () => {
  const engine = build();
  const result = engine.retrieve(
    "Why is /api/HTOService/lastorder throwing WebServiceException Invalid user: Unauthorized on juno-hto-preprod-eks?",
    { now: NOW }
  );
  const topTwo = result.hits.slice(0, 2).map((hit) => hit.chunk.id);
  assert.ok(topTwo.includes("svc:juno-hto"), `top 2 was ${topTwo.join(", ")}`);
  assert.ok(topTwo.includes("instinct:juno-hto-auth-4xx"), `top 2 was ${topTwo.join(", ")}`);
});

test("3. semantic newcomer question reaches the onboarding guide in the top 3", () => {
  const engine = build();
  const result = engine.retrieve(
    "I joined Lenskart backend today, how do deployments go to prod and how do I get repo and log access?",
    { now: NOW }
  );
  const top3 = result.hits.slice(0, 3).map((hit) => hit.chunk.docType);
  assert.ok(top3.includes("onboarding"), `top 3 doc types were ${top3.join(", ")}`);
});

test("4. graph parameter auto-fill: owner and log table for a service come from its one-hop card", () => {
  const engine = build();
  const result = engine.retrieve("Who is the L1 owner and ClickHouse log table for pos-webservice?", { now: NOW });
  assert.equal(result.hits[0]?.chunk.id, "svc:pos-webservice");
  assert.match(result.context, /POS Platform Lead/);
  assert.match(result.context, /pos-logs-clickhouse/);
});

test("5. token budget: packed context stays under 800 tokens even with 50+ matching documents", () => {
  const engine = build();
  for (let i = 0; i < 60; i++) {
    engine.upsert({
      id: `svc:filler-${i}`,
      docType: "service_catalog",
      source: "services.yaml",
      title: `filler-${i}`,
      text: `Service filler-${i}. team: Platform ${i}; deployment owner service on a long descriptive line ${"detail ".repeat(40)}`,
      meta: { service: `filler-${i}`, team: `platform-${i}` },
      updatedAt: TS,
      confidence: 1,
    });
  }
  const result = engine.retrieve("deployment owner service", { k: 20, now: NOW });
  assert.ok(result.tokens <= 800, `tokens ${result.tokens}`);
  assert.ok(estimateTokens(result.context) <= 800, `context estimate ${estimateTokens(result.context)}`);
  assert.ok(result.hits.length > 0);
});

test("6. contradiction superseding: a newer verified rule replaces the older one and the old rule never returns", () => {
  const engine = build();
  const update = recordInstinct(engine, {
    ...LASTORDER_RCA,
    id: "juno-hto-auth-4xx-v2",
    verifiedFix: "Rotate the client token. The issuer now uses the regional signing key, so check that key first.",
    updatedAt: "2026-12-30T00:00:00Z",
    confidence: 0.9,
  });
  assert.ok(update.superseded.includes("instinct:juno-hto-auth-4xx"), `superseded: ${update.superseded.join(", ")}`);
  const result = engine.retrieve("WebServiceException Invalid user Unauthorized lastorder", { now: NOW });
  assert.ok(!result.hits.some((hit) => hit.chunk.id === "instinct:juno-hto-auth-4xx"), "old rule must not be retrieved");
  assert.ok(result.hits.some((hit) => hit.chunk.id === "instinct:juno-hto-auth-4xx-v2"));
});

test("7. secret scrubbing: credentials are redacted in storage and in retrieval output", () => {
  const engine = new RagEngine();
  const secrets = [
    "glpat-" + "a".repeat(20),
    "xoxb-" + "1234567890-abcdefghij",
    "AKIA" + "B".repeat(16),
    "sk-" + "c".repeat(24),
  ];
  engine.upsert({
    id: "runbook:leaky",
    docType: "runbook",
    source: "Ops notes",
    title: "Connection notes",
    text: `Use token ${secrets[0]} with ${secrets[1]} and key ${secrets[2]}. Also ${secrets[3]} and password=hunter2hunter2 for the broker.`,
    meta: {},
    updatedAt: TS,
    confidence: 1,
  });
  const stored = engine.get("runbook:leaky");
  assert.ok(stored);
  for (const secret of secrets) {
    assert.ok(!stored.text.includes(secret), "raw secret stored");
  }
  assert.ok(!stored.text.includes("hunter2hunter2"), "raw password stored");
  assert.match(stored.text, /\[REDACTED\]/);
  const result = engine.retrieve("connection notes token broker password", { now: NOW });
  assert.ok(!result.context.includes(secrets[0]));
  assert.equal(scrub("Bearer " + "abcdefghijklmnop123"), "Bearer [REDACTED]");
  assert.equal(scrub("https://svc-user:topsecretpw@broker.internal/x"), "https://svc-user:[REDACTED]@broker.internal/x");
});

test("8. idempotent sync: unchanged content is skipped, changed content is updated", () => {
  const engine = build();
  const [first] = chunkServiceCatalog(SERVICES, "services.yaml", TS);
  assert.equal(engine.upsert(first), "unchanged");
  assert.equal(engine.upsert({ ...first, text: first.text + " Updated." }), "updated");
});

test("9. snapshot round trip: a restored index answers the same and keeps superseded rules out", () => {
  const engine = build();
  recordInstinct(engine, { ...LASTORDER_RCA, id: "juno-hto-auth-4xx-v2", verifiedFix: "Rotate the client token and check the regional key." });
  const bytes = encodeSnapshot(engine);
  const decoded = decodeSnapshot(bytes);
  assert.ok(!decoded.some((chunk) => chunk.id === "instinct:juno-hto-auth-4xx"), "superseded rule must not be snapshotted");
  const restored = restoreEngine(bytes);
  const before = engine.retrieve("Who is the L1 owner and ClickHouse log table for pos-webservice?", { now: NOW });
  const after = restored.retrieve("Who is the L1 owner and ClickHouse log table for pos-webservice?", { now: NOW });
  assert.equal(after.hits[0]?.chunk.id, before.hits[0]?.chunk.id);
});

test("10. latency: retrieval stays under 40 ms on average at this corpus size", () => {
  const engine = build();
  for (let i = 0; i < 300; i++) {
    engine.upsert({
      id: `doc:${i}`,
      docType: "runbook",
      source: "Runbook",
      title: `Runbook ${i}`,
      text: `Routine note ${i} about pods, pools and logs for service-${i % 25}.`,
      meta: { service: `service-${i % 25}` },
      updatedAt: TS,
      confidence: 1,
    });
  }
  const query = "Why is juno-hto-preprod-eks showing errors on lastorder?";
  engine.retrieve(query, { now: NOW });
  const runs = 100;
  let total = 0;
  for (let i = 0; i < runs; i++) total += engine.retrieve(query, { now: NOW }).latencyMs;
  const average = total / runs;
  console.log(`   average retrieval latency: ${average.toFixed(2)} ms over ${runs} runs`);
  assert.ok(average < 40, `average ${average} ms`);
});

let passed = 0;
const failures: string[] = [];
for (const { name, run } of tests) {
  try {
    run();
    passed++;
    console.log(`PASS ${name}`);
  } catch (err) {
    failures.push(name);
    console.log(`FAIL ${name}\n     ${err instanceof Error ? err.message : String(err)}`);
  }
}
console.log(`\n${passed}/${tests.length} passed`);
if (failures.length > 0) process.exit(1);
