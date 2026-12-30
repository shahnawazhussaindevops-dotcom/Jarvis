import path from "path";

/**
 * The only module in the backend that reads process.env.
 * Every other module imports the typed `config` object below.
 */

function read(name: string, fallback = ""): string {
  const raw = process.env[name];
  if (raw === undefined) return fallback;
  const value = raw.trim();
  return value === "" ? fallback : value;
}

function readBool(name: string, fallback: boolean): boolean {
  const raw = read(name);
  if (raw === "") return fallback;
  return ["1", "true", "yes", "on"].includes(raw.toLowerCase());
}

function readInt(name: string, fallback: number): number {
  const n = Number(read(name));
  return Number.isInteger(n) && n > 0 ? n : fallback;
}

function readList(name: string, fallback: string): string[] {
  return read(name, fallback)
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function trimSlash(value: string): string {
  return value.replace(/\/+$/, "");
}

const appEnv = read("APP_ENV", "local");
const isProduction = appEnv === "production" || appEnv === "prod";
const sessionSecret = read("SESSION_SECRET");

if (isProduction && sessionSecret.length < 32) {
  throw new Error("SESSION_SECRET must be at least 32 characters when APP_ENV is production.");
}

const publicBaseUrl = trimSlash(read("PUBLIC_BASE_URL", "http://localhost:3000"));

export const config = {
  appEnv,
  isProduction,
  // A dedicated variable, so a generic PORT left over in a shell cannot move the API onto the frontend's port.
  port: readInt("BACKEND_PORT", 4000),
  publicBaseUrl,
  sessionSecret: sessionSecret || "local-dev-only-secret-change-me",
  cookieSecure: readBool("COOKIE_SECURE", isProduction),
  // Dev login is never available in production, regardless of the flag.
  devLogin: !isProduction && readBool("DEV_LOGIN", appEnv === "local"),
  // Read-only sample sign-in, allowed in every environment when switched on. It never reads internal systems.
  demoLogin: readBool("DEMO_LOGIN", false),
  // Identity used by the one-click dev sign-in. Must be a company address.
  devLoginEmail: read("DEV_LOGIN_EMAIL", "jarvis.dev@lenskart.com"),
  allowedEmailDomains: readList("ALLOWED_EMAIL_DOMAINS", "lenskart.com,lenskart.in").map((d) => d.toLowerCase()),
  // Platform team. Only these addresses can read the review queue or promote a reviewed lesson into the index.
  platformAdminEmails: readList(
    "PLATFORM_ADMIN_EMAILS",
    "dhruv.sharma@lenskart.com,shah.hussain@lenskart.com,pratiti.basu@lenskart.com,hemanth.b@lenskart.com,tarun.kush@lenskart.com"
  ).map((e) => e.toLowerCase()),

  google: {
    clientId: read("GOOGLE_CLIENT_ID"),
    clientSecret: read("GOOGLE_CLIENT_SECRET"),
    redirectUri: read("GOOGLE_REDIRECT_URI", `${publicBaseUrl}/api/auth/google/callback`),
  },

  // Model gateway. "hydrogen" is the internal name of the Gemini-backed model; it is never shown to users.
  gemini: {
    apiKey: read("GEMINI_API_KEY"),
    model: read("GEMINI_MODEL", "gemini-2.5-flash"),
    // Empty by default: the deep tier stays dormant and uses the fast model until provisioned.
    deepModel: read("GEMINI_DEEP_MODEL"),
  },
  anthropic: {
    apiKey: read("ANTHROPIC_API_KEY"),
    model: read("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
    deepModel: read("ANTHROPIC_DEEP_MODEL", "claude-opus-4-1"),
  },
  // "auto" uses the first provider with a key; "hydrogen" or "anthropic" forces one.
  modelProvider: read("MODEL_PROVIDER", "auto"),
  // The brain (routing, knowledge, governed actions). Off only when set to false.
  brainEnabled: readBool("BRAIN_ENABLED", true),
  // Shared secret the Slack bot sends with every brain call. Empty means the Slack entry point stays off.
  brainBotSecret: read("BRAIN_BOT_SECRET"),
  // Optional append-only JSONL ledger. Unset means memory only (Lambda: point this at /tmp to keep a session copy).
  auditLedgerPath: read("AUDIT_LEDGER_PATH"),

  gitlab: {
    base: trimSlash(read("GITLAB_BASE", "https://gitlab.lenskart.com")),
    token: read("GITLAB_AUTOMATION_TOKEN") || read("GITLAB_TOKEN"),
    jarvisProject: read("GITLAB_PROJECT", "tech_infra/jarvis"),
    jarvisRef: read("GITLAB_BRANCH", "main"),
  },

  pipelines: {
    gitlabAccess: {
      project: read("GITLAB_ACCESS_PROJECT", "tech_infra/gitlab-access-automation"),
      ref: read("GITLAB_ACCESS_REF", "main"),
      token: read("GITLAB_ACCESS_TRIGGER_TOKEN"),
    },
    signozAccess: {
      project: read("SIGNOZ_ACCESS_PIPELINE_PROJECT", "tech_infra/signoz-access-automation"),
      ref: read("SIGNOZ_ACCESS_REF", "main"),
      token: read("SIGNOZ_ACCESS_TRIGGER_TOKEN"),
    },
    awsAccess: {
      project: read("AWS_ACCESS_PIPELINE_PROJECT", "tech_infra/aws-access-automation"),
      ref: read("AWS_ACCESS_REF", "main"),
      token: read("AWS_ACCESS_TRIGGER_TOKEN"),
    },
  },

  jira: {
    baseUrl: trimSlash(read("JIRA_BASE_URL", "https://valyoo.atlassian.net")),
    email: read("JIRA_EMAIL"),
    apiToken: read("JIRA_API_TOKEN"),
    techInfraProject: read("JIRA_TECH_INFRA_PROJECT", "SERVER"),
    allowedProjects: readList("ALLOWED_DEVOPS_JIRA_PROJECTS", "SERVER,DEVOPS,SREN,INFRA,SRE,NOC,PLAT,DO").map((p) =>
      p.toUpperCase()
    ),
  },

  checkpoint: {
    apiUrl: trimSlash(read("CHECKPOINT_API_URL")),
    webUrl: trimSlash(read("CHECKPOINT_WEB_URL")),
    botToken: read("CHECKPOINT_BOT_TOKEN"),
    actingUser: read("CHECKPOINT_ACTING_USER", "jarvis@lenskart.com"),
  },

  slack: {
    botToken: read("SLACK_BOT_TOKEN"),
    ccbChannels: {
      dataops: read("CCB_CHANNEL_DATAOPS", "C0B58J85XMG"),
      devops: read("CCB_CHANNEL_DEVOPS", "C0B3HTKCCJV"),
      techUptime: read("CCB_CHANNEL_TECH_UPTIME", "C0B2E2MV9U1"),
    },
  },

  workerIntervalMs: readInt("WORKER_INTERVAL_MS", 5 * 60 * 1000),

  // Knowledge storage. With credentials present the snapshot lives in S3; otherwise it stays on local disk.
  knowledge: {
    bucket: read("JARVIS_KNOWLEDGE_BUCKET", "jarvis-lenskart-knowledge-964059510816"),
    region: read("AWS_REGION", "ap-south-1"),
    // Local copy. Lambda writes under /tmp, local development under data/.
    localDir: read("KNOWLEDGE_LOCAL_DIR") || (process.env.AWS_LAMBDA_FUNCTION_NAME ? "/tmp" : path.resolve(__dirname, "..", "data")),
    // Set to "0" to keep the index in memory only.
    syncEnabled: readBool("KNOWLEDGE_SYNC_ENABLED", true),
  },
  // How often the worker runs the Jira and Checkpoint ingestors.
  ingestIntervalMs: readInt("INGEST_INTERVAL_MS", 60 * 60 * 1000),

  prometheusUrl: trimSlash(read("PROMETHEUS_URL")),

  newRelic: {
    apiKey: read("NEW_RELIC_API_KEY"),
    accountId: readInt("NEW_RELIC_ACCOUNT_ID", 146881),
    endpoint: read("NEW_RELIC_GRAPHQL_URL", "https://api.newrelic.com/graphql"),
  },

  clickhouse: {
    url: trimSlash(read("CLICKHOUSE_URL")),
    user: read("CLICKHOUSE_USER"),
    password: read("CLICKHOUSE_PASSWORD"),
    logTable: read("CLICKHOUSE_LOG_TABLE", "logs"),
    timeColumn: read("CLICKHOUSE_TIME_COLUMN", "timestamp"),
  },

  cloudflare: {
    apiToken: read("CLOUDFLARE_API_TOKEN"),
    zoneId: read("CLOUDFLARE_ZONE_ID"),
  },

  mcp: {
    iris: read("IRIS_MCP_URL"),
    irisToken: read("IRIS_MCP_TOKEN"),
    signoz: read("SIGNOZ_MCP_URL"),
    signozToken: read("SIGNOZ_API_KEY"),
    akamai: read("AKAMAI_MCP_URL"),
    akamaiToken: read("AKAMAI_MCP_TOKEN"),
    codeScout: read("CODE_SCOUT_MCP_URL"),
    codeReview: read("CODE_REVIEW_MCP_URL"),
  },

  // SKILLS_DIR and UI_DIR let the Lambda bundle point at files shipped beside it.
  skillsDir: read("SKILLS_DIR") || path.resolve(__dirname, "..", "skills"),
  uiDir: read("UI_DIR"),
};
