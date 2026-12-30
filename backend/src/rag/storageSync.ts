import crypto from "crypto";
import fs from "fs";
import path from "path";
import zlib from "zlib";
import { config } from "../config";
import { errorMessage } from "../sanitizer";

/**
 * Knowledge storage. The compressed index and the ingest state live in one bucket with a local copy beside them.
 *
 * - With AWS credentials present, objects go to the bucket. Each object carries its SHA-256 as metadata, so an
 *   unchanged index is never uploaded twice. (The S3 ETag is an MD5 for single-part uploads, so it is not used.)
 * - Without credentials, or when the bucket cannot be reached, everything stays on local disk. Nothing is lost.
 * - The read-only infrastructure vault is read from the same bucket. It is never written by Jarvis.
 */

export const SNAPSHOT_KEY = "jarvis_rag_index_v1.json.gz";
export const VAULT_KEY = "lenskart_infra_vault.json.gz";
export const INGEST_STATE_KEY = "jarvis_ingest_state_v1.json";

export interface ObjectStore {
  readonly kind: "s3" | "local";
  readonly location: string;
  head(key: string): Promise<{ sha256: string } | null>;
  get(key: string): Promise<Buffer | null>;
  put(key: string, body: Buffer, sha256: string): Promise<void>;
}

export function sha256(bytes: Buffer | string): string {
  return crypto.createHash("sha256").update(bytes).digest("hex");
}

/** True when the process has some AWS identity to sign requests with. Local development usually has none. */
export function hasAwsCredentials(env: NodeJS.ProcessEnv = process.env): boolean {
  return Boolean(
    env.AWS_ACCESS_KEY_ID ||
      env.AWS_PROFILE ||
      env.AWS_WEB_IDENTITY_TOKEN_FILE ||
      env.AWS_CONTAINER_CREDENTIALS_RELATIVE_URI ||
      env.AWS_CONTAINER_CREDENTIALS_FULL_URI ||
      env.AWS_LAMBDA_FUNCTION_NAME
  );
}

export function localStore(dir: string): ObjectStore {
  const file = (key: string) => path.join(dir, key);
  return {
    kind: "local",
    location: dir,
    async head(key) {
      if (!fs.existsSync(file(key))) return null;
      const marker = `${file(key)}.sha256`;
      const stored = fs.existsSync(marker) ? fs.readFileSync(marker, "utf8").trim() : sha256(fs.readFileSync(file(key)));
      return { sha256: stored };
    },
    async get(key) {
      return fs.existsSync(file(key)) ? fs.readFileSync(file(key)) : null;
    },
    async put(key, body, digest) {
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(file(key), body);
      fs.writeFileSync(`${file(key)}.sha256`, digest);
    },
  };
}

function isMissing(err: unknown): boolean {
  const e = err as { name?: string; $metadata?: { httpStatusCode?: number } };
  return e?.name === "NotFound" || e?.name === "NoSuchKey" || e?.$metadata?.httpStatusCode === 404;
}

export function s3Store(bucket: string, region: string): ObjectStore {
  // The SDK loads lazily, so local runs and tests never need it.
  let client: Promise<{ sdk: typeof import("@aws-sdk/client-s3"); s3: import("@aws-sdk/client-s3").S3Client }> | null = null;
  const connect = () => {
    client ??= import("@aws-sdk/client-s3").then((sdk) => ({ sdk, s3: new sdk.S3Client({ region }) }));
    return client;
  };
  return {
    kind: "s3",
    location: `s3://${bucket}`,
    async head(key) {
      const { sdk, s3 } = await connect();
      try {
        const out = await s3.send(new sdk.HeadObjectCommand({ Bucket: bucket, Key: key }));
        return { sha256: out.Metadata?.sha256 ?? "" };
      } catch (err) {
        if (isMissing(err)) return null;
        throw err;
      }
    },
    async get(key) {
      const { sdk, s3 } = await connect();
      try {
        const out = await s3.send(new sdk.GetObjectCommand({ Bucket: bucket, Key: key }));
        if (!out.Body) return null;
        return Buffer.from(await out.Body.transformToByteArray());
      } catch (err) {
        if (isMissing(err)) return null;
        throw err;
      }
    },
    async put(key, body, digest) {
      const { sdk, s3 } = await connect();
      await s3.send(
        new sdk.PutObjectCommand({
          Bucket: bucket,
          Key: key,
          Body: body,
          Metadata: { sha256: digest },
          ContentType: key.endsWith(".gz") ? "application/gzip" : "application/json",
        })
      );
    },
  };
}

let override: ObjectStore | null = null;
let lastSaved = "";

/** Tests inject a store here. Pass null to return to the configured store. */
export function setObjectStoreForTests(store: ObjectStore | null): void {
  override = store;
  lastSaved = "";
}

function primaryStore(): ObjectStore {
  if (override) return override;
  if (config.knowledge.bucket && hasAwsCredentials()) return s3Store(config.knowledge.bucket, config.knowledge.region);
  return localStore(config.knowledge.localDir);
}

export interface SaveResult {
  uploaded: boolean;
  sha256: string;
  target: string;
}

/** Saves the compressed index. Unchanged bytes are skipped. A failed remote write falls back to the local copy. */
export async function persistIndex(bytes: Buffer): Promise<SaveResult> {
  const digest = sha256(bytes);
  if (!config.knowledge.syncEnabled) return { uploaded: false, sha256: digest, target: "disabled" };
  if (digest === lastSaved) return { uploaded: false, sha256: digest, target: primaryStore().location };
  const store = primaryStore();
  try {
    const current = await store.head(SNAPSHOT_KEY);
    if (current && current.sha256 === digest) {
      lastSaved = digest;
      return { uploaded: false, sha256: digest, target: store.location };
    }
    await store.put(SNAPSHOT_KEY, bytes, digest);
    lastSaved = digest;
    return { uploaded: true, sha256: digest, target: store.location };
  } catch (err) {
    console.error(`[jarvis-knowledge] remote save failed, keeping a local copy: ${errorMessage(err)}`);
    const local = localStore(config.knowledge.localDir);
    await local.put(SNAPSHOT_KEY, bytes, digest);
    lastSaved = digest;
    return { uploaded: true, sha256: digest, target: local.location };
  }
}

/** Loads the last saved index. Remote first, then the local copy. Null when nothing has been saved yet. */
export async function loadIndexBytes(): Promise<Buffer | null> {
  return readObject(SNAPSHOT_KEY);
}

async function readObject(key: string): Promise<Buffer | null> {
  try {
    const bytes = await primaryStore().get(key);
    if (bytes) return bytes;
  } catch (err) {
    console.error(`[jarvis-knowledge] remote read failed for ${key}: ${errorMessage(err)}`);
  }
  return localStore(config.knowledge.localDir).get(key);
}

/** Reads the infrastructure vault as JSON. Read-only. Null when the vault is not present or unreadable. */
export async function readVault(): Promise<unknown | null> {
  const bytes = await readObject(VAULT_KEY);
  if (!bytes) return null;
  try {
    return JSON.parse(zlib.gunzipSync(bytes).toString("utf8")) as unknown;
  } catch {
    return null;
  }
}

export interface IngestState {
  jiraSince: string;
}

const EMPTY_STATE: IngestState = { jiraSince: "" };

export async function loadIngestState(): Promise<IngestState> {
  const bytes = await readObject(INGEST_STATE_KEY);
  if (!bytes) return { ...EMPTY_STATE };
  try {
    return { ...EMPTY_STATE, ...(JSON.parse(bytes.toString("utf8")) as Partial<IngestState>) };
  } catch {
    return { ...EMPTY_STATE };
  }
}

export async function saveIngestState(state: IngestState): Promise<void> {
  const body = Buffer.from(JSON.stringify(state), "utf8");
  const digest = sha256(body);
  const store = primaryStore();
  try {
    // An unchanged state is not written again, so a pass with nothing new costs no upload.
    const current = await store.head(INGEST_STATE_KEY);
    if (current?.sha256 === digest) return;
    await store.put(INGEST_STATE_KEY, body, digest);
  } catch (err) {
    console.error(`[jarvis-knowledge] ingest state kept locally: ${errorMessage(err)}`);
    await localStore(config.knowledge.localDir).put(INGEST_STATE_KEY, body, digest);
  }
}
