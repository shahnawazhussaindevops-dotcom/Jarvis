import crypto from "crypto";
import type { NextFunction, Request, Response } from "express";
import { config } from "./config";

/**
 * Stateless signed session cookie: base64url(JSON) "." HMAC-SHA256.
 * Works the same on a laptop and across EKS replicas, because every pod shares SESSION_SECRET.
 */

export interface SessionUser {
  email: string;
  name: string;
  /** "demo" is a read-only sample session: Ask Jarvis with the offline checklist only. */
  source: "google" | "dev" | "demo";
  exp: number;
}

export type AuthedRequest = Request & { user: SessionUser };

export const SESSION_COOKIE = "jarvis_session";
export const OAUTH_STATE_COOKIE = "jarvis_oauth_state";
const SESSION_TTL_SEC = 8 * 60 * 60;

function sign(body: string): string {
  return crypto.createHmac("sha256", config.sessionSecret).update(body).digest("base64url");
}

export function parseCookies(header: string | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  if (!header) return out;
  for (const part of header.split(";")) {
    const idx = part.indexOf("=");
    if (idx < 0) continue;
    const key = part.slice(0, idx).trim();
    const value = part.slice(idx + 1).trim();
    try {
      out[key] = decodeURIComponent(value);
    } catch {
      out[key] = value;
    }
  }
  return out;
}

export function serializeCookie(name: string, value: string, maxAgeSec: number): string {
  const parts = [`${name}=${encodeURIComponent(value)}`, "Path=/", "HttpOnly", "SameSite=Lax", `Max-Age=${maxAgeSec}`];
  if (config.cookieSecure) parts.push("Secure");
  return parts.join("; ");
}

export function issueSession(res: Response, user: Omit<SessionUser, "exp">): void {
  const data: SessionUser = { ...user, exp: Date.now() + SESSION_TTL_SEC * 1000 };
  const body = Buffer.from(JSON.stringify(data), "utf8").toString("base64url");
  res.append("Set-Cookie", serializeCookie(SESSION_COOKIE, `${body}.${sign(body)}`, SESSION_TTL_SEC));
}

export function clearSession(res: Response): void {
  res.append("Set-Cookie", serializeCookie(SESSION_COOKIE, "", 0));
}

export function readSession(req: Request): SessionUser | null {
  const raw = parseCookies(req.headers.cookie)[SESSION_COOKIE];
  if (!raw) return null;
  const [body, mac] = raw.split(".");
  if (!body || !mac) return null;
  const expected = Buffer.from(sign(body));
  const given = Buffer.from(mac);
  if (given.length !== expected.length || !crypto.timingSafeEqual(given, expected)) return null;
  try {
    const user = JSON.parse(Buffer.from(body, "base64url").toString("utf8")) as SessionUser;
    return user.exp > Date.now() ? user : null;
  } catch {
    return null;
  }
}

/** Platform team members. The review queue and lesson promotion are for them only. */
export function isPlatformAdmin(email: string): boolean {
  return config.platformAdminEmails.includes(email.trim().toLowerCase());
}

export function requireSession(req: Request, res: Response, next: NextFunction): void {
  const user = readSession(req);
  if (!user) {
    res.status(401).json({ error: "Sign in to use Jarvis.", code: "unauthenticated" });
    return;
  }
  (req as AuthedRequest).user = user;
  next();
}

export function currentUser(req: Request): SessionUser {
  return (req as AuthedRequest).user;
}
