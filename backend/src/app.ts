import { existsSync } from "fs";
import express, { type NextFunction, type Request, type Response } from "express";
import { config } from "./config";
import { errorResponse, router } from "./routes";

/**
 * The Express application, shared by the local server (index.ts) and the Lambda entry point (lambda.ts).
 * It creates no listeners itself, so importing it has no side effects.
 */
export const app = express();

app.disable("x-powered-by");

// Baseline hardening on every response. API answers are never cached.
app.use((req, res, next) => {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("X-Frame-Options", "DENY");
  res.setHeader("Referrer-Policy", "no-referrer");
  res.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (req.path.startsWith("/api")) res.setHeader("Cache-Control", "no-store");
  next();
});

app.use(express.json({ limit: "64kb" }));

app.use("/api", router);

// Serves the pre-rendered UI when a UI directory is configured (Lambda bundle). Local dev runs the UI separately.
if (config.uiDir && existsSync(config.uiDir)) {
  app.use(express.static(config.uiDir, { index: "index.html", extensions: ["html"] }));
}

app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  const { status, body } = errorResponse(err);
  if (status >= 500) {
    console.error(`[jarvis-backend] ${body.code}: ${body.error}`);
  }
  res.status(status).json(body);
});
