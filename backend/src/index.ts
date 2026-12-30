import { app } from "./app";
import { config } from "./config";

const server = app.listen(config.port, () => {
  console.log(`[jarvis-backend] listening on http://localhost:${config.port} (APP_ENV=${config.appEnv}, dev login ${config.devLogin ? "on" : "off"})`);
});

function shutdown(signal: string): void {
  console.log(`[jarvis-backend] ${signal} received, closing.`);
  server.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 5_000).unref();
}

process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));
