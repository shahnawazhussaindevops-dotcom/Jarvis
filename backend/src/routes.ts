import crypto from "crypto";
import { Router, type NextFunction, type Request, type Response } from "express";
import {
  OAUTH_STATE_COOKIE,
  clearSession,
  currentUser,
  issueSession,
  parseCookies,
  isPlatformAdmin,
  readSession,
  requireSession,
  serializeCookie,
} from "./auth";
import { runChat, type ChatTurn } from "./agent/orchestrator";
import { handleTurn } from "./brain/brain";
import { gapReport, recordFeedback } from "./brain/feedback";
import { parseLesson, promoteLesson } from "./brain/promotion";
import { runRagSync } from "./ingest/ragSync";
import { config } from "./config";
import { chatLimiter } from "./rateLimit";
import { HttpError, requestJson } from "./http";
import { publicAdapters, findPublicAdapter } from "./mcp/adapters";
import { getIssue, searchIssues } from "./mcp/adapters/jiraReadonly.adapter";
import { errorMessage } from "./sanitizer";
import { companyEmail, isAllowedEmail, jiraKey, optionalText } from "./validation";
import { listReceipts } from "./workflows/receipts";
import { parseAccess, submitAccess } from "./workflows/access.service";
import { createTicket, parseTicket } from "./workflows/jira.service";
import { parseRetry, parseScaffold, scaffoldRepo, triggerPreprod } from "./workflows/gitlabCi.service";
import { listCcbs, parseCcb, raiseCcb } from "./workflows/ccb.service";
import { owners, roster } from "./workflows/oncall.service";

export const router = Router();

// Demo sessions can sign in, read their own session and ask Ask Jarvis. Every other route is refused.
const DEMO_PATHS = /^\/(auth\/|health$|chat$)/;
router.use((req, _res, next) => {
  const user = readSession(req);
  if (user?.source === "demo" && !DEMO_PATHS.test(req.path)) {
    next(new HttpError(403, "The demo covers Ask Jarvis only. Company sign-in unlocks the rest.", "demo_limited"));
    return;
  }
  next();
});

type Handler = (req: Request, res: Response) => Promise<void> | void;

/** Forwards async errors to the error middleware in index.ts. */
function route(handler: Handler) {
  return (req: Request, res: Response, next: NextFunction) => {
    Promise.resolve(handler(req, res)).catch(next);
  };
}

function body(req: Request): Record<string, unknown> {
  return (req.body && typeof req.body === "object" ? req.body : {}) as Record<string, unknown>;
}

function queryText(req: Request, name: string): string {
  const value = req.query[name];
  return typeof value === "string" ? value.trim().slice(0, 120) : "";
}

function turns(value: unknown): ChatTurn[] {
  if (!Array.isArray(value)) return [];
  return value.slice(-12).flatMap((item): ChatTurn[] => {
    if (!item || typeof item !== "object") return [];
    const record = item as Record<string, unknown>;
    if (typeof record.content !== "string") return [];
    return [{ role: record.role === "assistant" ? "assistant" : "user", content: record.content.slice(0, 4000) }];
  });
}

// Health and configuration. These routes are public and reveal nothing sensitive.

router.get("/health", (_req, res) => {
  res.json({
    ok: true,
    service: "jarvis-backend",
    version: "4.0.0",
    appEnv: config.appEnv,
    devLogin: config.devLogin,
    uptimeSec: Math.round(process.uptime()),
    integrations: publicAdapters.map((adapter) => ({ id: adapter.id, name: adapter.name, mode: adapter.mode() })),
  });
});

router.get("/auth/config", (_req, res) => {
  res.json({
    devLogin: config.devLogin,
    demoLogin: config.demoLogin,
    google: config.google.clientId.length > 0,
    allowedDomains: config.allowedEmailDomains,
  });
});

router.post(
  "/auth/demo-login",
  route((_req, res) => {
    if (!config.demoLogin) {
      throw new HttpError(404, "Not found.", "not_found");
    }
    const user = { email: "guest@demo.jarvis", name: "Guest (demo)", source: "demo" as const };
    issueSession(res, user);
    res.json({ user: { ...user, exp: Date.now() + 8 * 60 * 60 * 1000 } });
  })
);

// Sessions

router.post(
  "/auth/dev-login",
  route((req, res) => {
    if (!config.devLogin) {
      throw new HttpError(404, "Not found.", "not_found");
    }
    // One-click sign-in: the identity comes from config unless a caller supplies a company address.
    const email = companyEmail(optionalText(body(req).email, 254) || config.devLoginEmail);
    const name = optionalText(body(req).name, 80) || email.split("@")[0];
    issueSession(res, { email, name, source: "dev" });
    res.json({ user: { email, name, source: "dev" } });
  })
);

router.get(
  "/auth/google/start",
  route((_req, res) => {
    if (!config.google.clientId) {
      throw new HttpError(503, "Google sign-in is not configured on this environment.", "unconfigured");
    }
    const state = crypto.randomBytes(16).toString("base64url");
    const params = new URLSearchParams({
      client_id: config.google.clientId,
      redirect_uri: config.google.redirectUri,
      response_type: "code",
      scope: "openid email profile",
      state,
      prompt: "select_account",
    });
    res.append("Set-Cookie", serializeCookie(OAUTH_STATE_COOKIE, state, 600));
    res.redirect(302, `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`);
  })
);

router.get(
  "/auth/google/callback",
  route(async (req, res) => {
    const fail = (code: string) => {
      res.redirect(302, `/login?error=${code}`);
    };
    const state = typeof req.query.state === "string" ? req.query.state : "";
    const expected = parseCookies(req.headers.cookie)[OAUTH_STATE_COOKIE];
    res.append("Set-Cookie", serializeCookie(OAUTH_STATE_COOKIE, "", 0));
    if (!state || state !== expected) return fail("state");
    const code = typeof req.query.code === "string" ? req.query.code : "";
    if (!code) return fail("code");

    const token = await requestJson<{ id_token?: string }>("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        code,
        client_id: config.google.clientId,
        client_secret: config.google.clientSecret,
        redirect_uri: config.google.redirectUri,
        grant_type: "authorization_code",
      }).toString(),
      timeoutMs: 15_000,
    });
    if (!token.id_token) return fail("token");

    const info = await requestJson<{ email?: string; email_verified?: string; name?: string; aud?: string }>(
      `https://oauth2.googleapis.com/tokeninfo?id_token=${encodeURIComponent(token.id_token)}`,
      { timeoutMs: 15_000 }
    );
    const email = (info.email ?? "").toLowerCase();
    if (info.aud !== config.google.clientId || info.email_verified !== "true" || !isAllowedEmail(email)) {
      return fail("domain");
    }
    issueSession(res, { email, name: info.name ?? email, source: "google" });
    res.redirect(302, "/");
  })
);

router.post(
  "/auth/logout",
  route((_req, res) => {
    clearSession(res);
    res.json({ ok: true });
  })
);

router.get("/auth/me", requireSession, route((req, res) => {
  res.json({ user: currentUser(req) });
}));

// Ask Jarvis

router.post(
  "/chat",
  requireSession,
  route(async (req, res) => {
    if (!chatLimiter.allow(currentUser(req).email)) {
      throw new HttpError(429, "Too many questions in a minute. Wait a moment and try again.", "rate_limited");
    }
    const message = optionalText(body(req).message, 4000);
    if (message.length < 2) {
      throw new HttpError(400, "Ask a question first.", "validation");
    }
    // Demo sessions get the offline checklist only: no internal reads and no model call.
    const who = currentUser(req);
    const offlineOnly = who.source === "demo";
    if (config.brainEnabled) {
      const turn = await handleTurn({
        message,
        history: turns(body(req).history).map((item) => ({ role: item.role, text: item.content })),
        who: { email: who.email, name: who.name, source: who.source },
        threadKey: "web",
        offlineOnly,
      });
      res.json({
        reply: turn.reply,
        // Action replies carry no checklist label, so the interface does not call them an offline checklist.
        mode: turn.mode === "live" ? "live" : turn.mode === "offline" ? "offline" : undefined,
        handoffs: [],
        checked: [],
        skills: turn.skillIds ?? [],
        thinkingBudget: turn.thinkingBudget ?? 0,
        latencyMs: turn.latencyMs ?? 0,
        trace: turn.trace ?? [],
        agents: turn.agents ?? [],
        tokens: turn.tokens ?? null,
      });
      return;
    }
    res.json(await runChat({ message, history: turns(body(req).history), offlineOnly }));
  })
);

// Brain entry points: the Slack bot (shared secret) and the web feedback loop (session).

/** The Slack bot proves itself with a shared secret. Both sides are hashed before the constant-time compare, so length cannot leak. */
function botAuthorised(req: Request): boolean {
  const expected = config.brainBotSecret;
  if (!expected) return false;
  const given = req.get("x-jarvis-bot-secret") ?? "";
  const digest = (value: string) => crypto.createHash("sha256").update(value).digest();
  return crypto.timingSafeEqual(digest(given), digest(expected));
}

function requireBot(req: Request): void {
  // With no secret configured the Slack entry point does not exist at all.
  if (!config.brainBotSecret) throw new HttpError(404, "Not found.", "not_found");
  if (!botAuthorised(req)) throw new HttpError(401, "The bot secret is not valid.", "unauthorised");
}

/** A Slack conversation id, reduced to safe characters. Each thread keeps its own pending actions. */
function slackThread(channel: unknown, thread: unknown): string {
  const clean = (value: unknown) => (typeof value === "string" ? value.replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 60) : "");
  const key = [clean(channel), clean(thread)].filter(Boolean).join(":");
  return key ? `slack:${key}` : "slack:direct";
}

/** The Slack bot's own field names are accepted as well as the short ones. */
function slackIdentity(payload: Record<string, unknown>): { email: string; name: string } {
  const email = companyEmail(payload.user_email ?? payload.email);
  const name = optionalText(payload.user_name ?? payload.name, 80) || email;
  return { email, name };
}

router.post("/brain/slack", route(async (req, res) => {
  requireBot(req);
  const payload = body(req);
  const { email, name } = slackIdentity(payload);
  if (!chatLimiter.allow(email)) {
    throw new HttpError(429, "Too many questions in a minute. Wait a moment and try again.", "rate_limited");
  }
  const message = optionalText(payload.message, 4000);
  if (message.length < 2) throw new HttpError(400, "Ask a question first.", "validation");
  const turn = await handleTurn({
    message,
    history: [],
    who: { email, name, source: "slack" },
    threadKey: slackThread(payload.channel_id, payload.thread_ts ?? payload.threadKey),
    offlineOnly: false,
  });
  res.json({ reply: turn.reply, path: turn.path, mode: turn.mode });
}));

function feedbackInput(payload: Record<string, unknown>, channel: string) {
  if (typeof payload.helpful !== "boolean") throw new HttpError(400, "Say whether the answer was helpful.", "validation");
  const question = optionalText(payload.question, 500);
  if (question.length < 2) throw new HttpError(400, "Include the question that was answered.", "validation");
  return { helpful: payload.helpful, question, reply: optionalText(payload.reply, 1000), channel };
}

router.post("/brain/feedback", requireSession, route((req, res) => {
  recordFeedback(currentUser(req).email, feedbackInput(body(req), "web"));
  res.json({ ok: true });
}));

router.post("/brain/slack/feedback", route((req, res) => {
  requireBot(req);
  const payload = body(req);
  recordFeedback(slackIdentity(payload).email, feedbackInput(payload, "slack"));
  res.json({ ok: true });
}));

/** The platform team only. Anyone else signed in gets 403, whatever they ask for. */
function platformAdminOnly(req: Request): void {
  const user = currentUser(req);
  if (!isPlatformAdmin(user.email)) {
    throw new HttpError(403, "The review queue is for the platform team.", "forbidden");
  }
}

/** The review queue for the platform team: capability gaps and answers marked not helpful. */
router.get("/brain/gaps", requireSession, route((req, res) => {
  platformAdminOnly(req);
  res.json({ items: gapReport() });
}));

/** Promotes one reviewed lesson into the index. The queue item is then marked promoted by the ledger. */
router.post("/brain/gaps/:id/promote", requireSession, route(async (req, res) => {
  platformAdminOnly(req);
  const id = String(req.params.id ?? "");
  if (!/^[a-f0-9]{16}$/.test(id)) throw new HttpError(400, "That review item reference is not valid.", "validation");
  const lesson = parseLesson(body(req));
  const result = await promoteLesson(id, lesson, currentUser(req).email);
  res.json({ ok: true, ...result });
}));

/**
 * Runs the Jira and Checkpoint ingestors and saves the snapshot. The Slack bot secret or a platform-admin session
 * can run it. Each source is skipped, with its reason, when its credentials are not set.
 */
router.post("/rag/sync", route(async (req, res) => {
  if (!botAuthorised(req)) {
    const user = readSession(req);
    if (!user || !isPlatformAdmin(user.email)) {
      throw new HttpError(403, "Only the platform team or the bot can run a knowledge sync.", "forbidden");
    }
  }
  res.json(await runRagSync());
}));

// Integrations

router.get("/mcps", requireSession, route(async (_req, res) => {
  const statuses = await Promise.all(publicAdapters.map((adapter) => adapter.status()));
  res.json({ statuses });
}));

router.post(
  "/mcps/:id/probe",
  requireSession,
  route(async (req, res) => {
    const adapter = findPublicAdapter(String(req.params.id));
    if (!adapter) {
      throw new HttpError(404, "Unknown integration.", "not_found");
    }
    res.json({ status: await adapter.status() });
  })
);

// Read-only Jira

router.get(
  "/jira/search",
  requireSession,
  route(async (req, res) => {
    const q = queryText(req, "q");
    if (/^[A-Za-z][A-Za-z0-9]*-\d+$/.test(q)) {
      const key = jiraKey(q, "Jira key");
      res.json({ issues: [await getIssue(key)] });
      return;
    }
    res.json({ issues: await searchIssues(q) });
  })
);

// Governed workflows. Each route requires a confirmed body and records a receipt.

router.post(
  "/workflows/access",
  requireSession,
  route(async (req, res) => {
    const receipt = await submitAccess(parseAccess(body(req)), currentUser(req).email);
    res.json({ receipt });
  })
);

router.post(
  "/workflows/jira/create",
  requireSession,
  route(async (req, res) => {
    const receipt = await createTicket(parseTicket(body(req)), currentUser(req).email);
    res.json({ receipt });
  })
);

router.post(
  "/workflows/pipelines/retry",
  requireSession,
  route(async (req, res) => {
    const receipt = await triggerPreprod(parseRetry(body(req)), currentUser(req).email);
    res.json({ receipt });
  })
);

router.post(
  "/workflows/pipelines/scaffold",
  requireSession,
  route(async (req, res) => {
    const receipt = await scaffoldRepo(parseScaffold(body(req)), currentUser(req).email);
    res.json({ receipt });
  })
);

router.get(
  "/workflows/ccb",
  requireSession,
  route(async (_req, res) => {
    res.json(await listCcbs());
  })
);

router.post(
  "/workflows/ccb",
  requireSession,
  route(async (req, res) => {
    const receipt = await raiseCcb(parseCcb(body(req)), currentUser(req).email);
    res.json({ receipt });
  })
);

// On-call and owners

router.get("/oncall/roster", requireSession, route(async (_req, res) => {
  res.json(await roster());
}));

router.get("/oncall/owners", requireSession, route(async (req, res) => {
  res.json(await owners(queryText(req, "q")));
}));

// Receipts

router.get("/receipts", requireSession, route((_req, res) => {
  res.json({ receipts: listReceipts() });
}));

/** Catches unknown API paths so the frontend gets JSON rather than HTML. */
router.use((_req, _res, next) => {
  next(new HttpError(404, "Unknown API route.", "not_found"));
});

export function errorResponse(err: unknown): { status: number; body: { error: string; code: string } } {
  if (err instanceof HttpError) {
    return { status: err.status, body: { error: err.message, code: err.code } };
  }
  return { status: 500, body: { error: errorMessage(err), code: "internal" } };
}
