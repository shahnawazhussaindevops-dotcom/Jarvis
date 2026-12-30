import { config } from "./config";
import { HttpError } from "./http";

const EMAIL_RX = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/;
const JIRA_KEY_RX = /^[A-Z][A-Z0-9]{1,9}-\d{1,8}$/;
const PROJECT_PATH_RX = /^[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)*$/;
const SLUG_RX = /^[a-z0-9][a-z0-9-]{1,62}$/;
const ACCOUNT_RX = /^\d{12}$/;
const APP_NAME_RX = /^[A-Za-z0-9._-]{1,120}$/;

export function isAllowedEmail(email: string): boolean {
  if (!EMAIL_RX.test(email)) return false;
  const domain = email.split("@")[1].toLowerCase();
  return config.allowedEmailDomains.includes(domain);
}

export function text(value: unknown, field: string, max: number, min = 1): string {
  if (typeof value !== "string") {
    throw new HttpError(400, `${field} is required.`, "validation");
  }
  const trimmed = value.trim();
  if (trimmed.length < min) {
    throw new HttpError(400, `${field} is too short.`, "validation");
  }
  if (trimmed.length > max) {
    throw new HttpError(400, `${field} must be ${max} characters or fewer.`, "validation");
  }
  return trimmed;
}

export function optionalText(value: unknown, max: number): string {
  if (typeof value !== "string") return "";
  return value.trim().slice(0, max);
}

export function companyEmail(value: unknown, field = "Email"): string {
  const email = text(value, field, 254).toLowerCase();
  if (!isAllowedEmail(email)) {
    const domains = config.allowedEmailDomains.map((d) => `@${d}`).join(" or ");
    throw new HttpError(400, `${field} must be a company address (${domains}).`, "validation");
  }
  return email;
}

export function jiraKey(value: unknown, field = "Jira key", allowed: string[] = config.jira.allowedProjects): string {
  const key = text(value, field, 32).toUpperCase();
  const project = key.split("-")[0];
  if (!JIRA_KEY_RX.test(key) || !allowed.includes(project)) {
    throw new HttpError(400, `${field} must be a key in ${allowed.join(", ")}, for example SERVER-1234.`, "validation");
  }
  return key;
}

export function projectPath(value: unknown, field = "Project path"): string {
  const path = text(value, field, 200).replace(/^\/+|\/+$/g, "");
  if (!PROJECT_PATH_RX.test(path)) {
    throw new HttpError(400, `${field} must look like group/subgroup/project.`, "validation");
  }
  return path;
}

export function groupPath(value: unknown, field = "Group path"): string {
  return projectPath(value, field);
}

export function serviceSlug(value: unknown, field = "Service name"): string {
  const slug = text(value, field, 63).toLowerCase();
  if (!SLUG_RX.test(slug)) {
    throw new HttpError(400, `${field} may use lowercase letters, numbers and hyphens (2 to 63 characters).`, "validation");
  }
  return slug;
}

export function accountId(value: unknown): string {
  const id = text(value, "AWS account ID", 12);
  if (!ACCOUNT_RX.test(id)) {
    throw new HttpError(400, "AWS account ID must be 12 digits.", "validation");
  }
  return id;
}

export function appName(value: unknown, field = "Application name"): string {
  const name = text(value, field, 120);
  if (!APP_NAME_RX.test(name)) {
    throw new HttpError(400, `${field} may contain letters, numbers, dots, dashes and underscores.`, "validation");
  }
  return name;
}

export function oneOf<T extends string>(value: unknown, options: readonly T[], field: string): T {
  if (typeof value === "string" && (options as readonly string[]).includes(value)) {
    return value as T;
  }
  throw new HttpError(400, `${field} must be one of: ${options.join(", ")}.`, "validation");
}

export function integer(value: unknown, field: string, min: number, max: number): number {
  const n = typeof value === "number" ? value : Number(value);
  if (!Number.isInteger(n) || n < min || n > max) {
    throw new HttpError(400, `${field} must be a whole number from ${min} to ${max}.`, "validation");
  }
  return n;
}

export function requireConfirmed(confirmed: unknown): void {
  if (confirmed !== true) {
    throw new HttpError(400, "Confirm the action in the dialog before Jarvis runs it.", "confirmation_required");
  }
}
