import type { Express } from "express";
import { app } from "./app";

/**
 * AWS Lambda entry point. One function serves the pre-rendered UI and the /api routes behind a Function URL.
 * The background worker does not run here; it needs its own scheduled runtime.
 */
// serverless-http ships without type declarations, so its shape is declared here.
const serverless = require("serverless-http") as (
  application: Express
) => (event: unknown, context: unknown) => Promise<unknown>;

export const handler = serverless(app);
