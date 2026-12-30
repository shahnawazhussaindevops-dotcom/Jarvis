import crypto from "crypto";
import { errorMessage } from "../sanitizer";

/**
 * Every governed action leaves a receipt, including blocked and failed attempts.
 * The store is in process memory and capped. Replicas keep their own history.
 */

export type ReceiptKind = "access" | "jira" | "pipeline" | "scaffold" | "ccb";

export type ReceiptStatus =
  | "triggered"
  | "created"
  | "retried"
  | "dry_run"
  | "staging_simulated"
  | "blocked"
  | "failed";

export interface Receipt {
  id: string;
  kind: ReceiptKind;
  status: ReceiptStatus;
  title: string;
  detail: string;
  url: string | null;
  variables: Record<string, string>;
  actor: string;
  createdAt: string;
}

const MAX_RECEIPTS = 100;
const store: Receipt[] = [];

export function recordReceipt(input: Omit<Receipt, "id" | "createdAt">): Receipt {
  const receipt: Receipt = {
    id: crypto.randomBytes(4).toString("hex"),
    createdAt: new Date().toISOString(),
    ...input,
  };
  store.unshift(receipt);
  if (store.length > MAX_RECEIPTS) store.length = MAX_RECEIPTS;
  return receipt;
}

export function listReceipts(): Receipt[] {
  return store.slice(0, 50);
}

/** Records a failed receipt when the action throws, then rethrows so the route can respond. */
export async function trackedAction(
  base: Pick<Receipt, "kind" | "title" | "variables" | "actor">,
  run: () => Promise<Receipt>
): Promise<Receipt> {
  try {
    return await run();
  } catch (err) {
    recordReceipt({ ...base, status: "failed", detail: errorMessage(err), url: null });
    throw err;
  }
}
