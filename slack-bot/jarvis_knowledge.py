import io
import os
import re
import gzip
import json
import time
import logging
import requests
import yaml

log = logging.getLogger("jarvis_knowledge")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TMP_VAULT_JSON = "/tmp/lenskart_infra_vault.json"
LOCAL_SEED_JSON = os.path.join(BASE_DIR, "lenskart_infra_vault.json")
SSM_POINTER_PARAM = "/jarvis/lenskart_brain"
DEFAULT_BUCKET = os.environ.get("JARVIS_KNOWLEDGE_BUCKET", "jarvis-lenskart-knowledge-964059510816").strip()
DEFAULT_KEY = os.environ.get("JARVIS_KNOWLEDGE_KEY", "lenskart_infra_vault.json.gz").strip()

GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
GITLAB_PROJECT = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
GITLAB_BRANCH = os.environ.get("GITLAB_BRANCH", "main")

# Built-in Lenskart Cluster & Platform Baseline (always available even before S3 finishes syncing)
LENSKART_BASELINE_CLUSTERS = [
    {"source": "baseline:eks", "text": "Primary Kubernetes clusters in ap-south-1 (Mumbai): prod-eks (production *-prod-eks workloads) and preprod-eks (staging/preprod *-preprod-eks workloads)."},
    {"source": "baseline:ecs", "text": "AWS ECS cluster: od-ec-prod-ecs (catalog/product services) in ap-south-1."},
    {"source": "baseline:domains", "text": "Core Lenskart domains: Juno (juno-api-gateway, juno-orion-prod-eks, juno-ares-prod-eks, juno-auriga-prod-eks, juno-cms, juno-hto-prod-eks, juno-order), Nexs (nexs-wms-prod-eks, nexs-fitting-prod-eks, nexs-consolidation, jit.nexs.prod-eks.internal), SCM/OMS (scm-optima-prod-eks, scm-order-sensei-prod-eks, scm-cron-prod), and Storefront/POS/Oculus (lk-ui-en-in-prod-mobilesite, pos-order-prod-eks, lkstore-prod-eks, oculus-prod-eks, bridge-sanity-service-prod-eks)."},
]

_HTTP = requests.Session()
_RAM = {
    "ts": 0,
    "synced_at": "Baseline + Live Telemetry",
    "bucket": DEFAULT_BUCKET,
    "datasets": {},
    "tools_schema": [],
    "records": [],
    "services": None,
    "services_ts": 0,
    "people": None,
    "people_ts": 0,
}

STOP_WORDS = {
    "what", "which", "where", "when", "who", "whom", "whose", "why", "how", "many", "much",
    "the", "and", "for", "from", "with", "that", "this", "these", "those", "are", "was", "were",
    "is", "be", "been", "have", "has", "had", "does", "did", "can", "could", "will", "would",
    "tell", "show", "give", "find", "check", "list", "get", "pls", "please", "jarvis", "about",
    "there", "their", "into", "over", "under", "current", "currently", "right", "now", "lenskart",
    "total", "count", "number", "of", "in", "on", "to", "a", "an",
}


def _aws(svc):
    import boto3
    from botocore.config import Config
    return boto3.client(
        svc,
        region_name=os.environ.get("AWS_REGION", "ap-south-1"),
        config=Config(connect_timeout=1.0, read_timeout=2.0, retries={"max_attempts": 1}),
    )


def _tokens(txt):
    return {
        t for t in re.findall(r"[a-z0-9][a-z0-9._/-]{1,45}", (txt or "").lower())
        if t not in STOP_WORDS and len(t) >= 2
    }


def _add_records(source, val, out, pfx=""):
    if val is None:
        return
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return
        if s.startswith(("{", "[")):
            try:
                _add_records(source, json.loads(s), out, pfx=pfx)
                return
            except Exception:
                pass
        for ln in s.splitlines():
            ln_c = ln.strip()
            if len(ln_c) >= 4:
                full = f"{pfx} {ln_c}".strip() if pfx else ln_c
                out.append({"source": source, "text": full[:700], "tokens": _tokens(full)})
        return
    if isinstance(val, list):
        for item in val[:3000]:
            txt = json.dumps(item, ensure_ascii=False) if isinstance(item, dict) else str(item)
            full = f"{pfx} {txt}".strip() if pfx else txt
            out.append({"source": source, "text": full[:750], "tokens": _tokens(full)})
        return
    if isinstance(val, dict):
        raw = json.dumps(val, ensure_ascii=False)
        if len(raw) <= 680:
            full = f"{pfx} {raw}".strip() if pfx else raw
            out.append({"source": source, "text": full, "tokens": _tokens(full)})
        else:
            for k, v in val.items():
                _add_records(source, v, out, pfx=f"{pfx}.{k}" if pfx else str(k))


def load_s3_infra_vault(force_reload=False):
    now = time.time()
    if not force_reload and _RAM["records"] and (now - _RAM["ts"] < 300):
        return _RAM

    bucket = DEFAULT_BUCKET
    s3_key = DEFAULT_KEY
    legacy_ssm = {}
    try:
        raw_ptr = _aws("ssm").get_parameter(Name=SSM_POINTER_PARAM)["Parameter"]["Value"]
        ptr = json.loads(raw_ptr) or {}
        bucket = ptr.get("s3_bucket") or bucket
        s3_key = ptr.get("s3_key") or s3_key
        legacy_ssm = ptr.get("iris_learned") or {}
    except Exception:
        pass

    vault_obj = None
    try:
        body = _aws("s3").get_object(Bucket=bucket, Key=s3_key)["Body"].read()
        dec = gzip.decompress(body) if (s3_key.endswith(".gz") or body[:2] == b"\x1f\x8b") else body
        vault_obj = json.loads(dec.decode("utf-8"))
        try:
            with open(TMP_VAULT_JSON, "wb") as f:
                f.write(dec)
        except Exception:
            pass
    except Exception as e:
        log.info("S3 read fallback (%s) — using /tmp, seed & baseline", e)

    if vault_obj is None:
        for p in (TMP_VAULT_JSON, LOCAL_SEED_JSON):
            if os.path.exists(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        vault_obj = json.load(f)
                    break
                except Exception:
                    pass

    recs = []
    for bf in LENSKART_BASELINE_CLUSTERS:
        recs.append({"source": bf["source"], "text": bf["text"], "tokens": _tokens(bf["text"])})

    datasets = (vault_obj.get("datasets") or {}) if isinstance(vault_obj, dict) else {}
    for dn, dv in datasets.items():
        _add_records(f"iris:{dn}", dv, recs)
    for lk, lv in legacy_ssm.items():
        _add_records(f"iris_ssm:{lk}", lv, recs)

    _RAM["ts"] = now
    _RAM["bucket"] = bucket
    _RAM["datasets"] = datasets
    _RAM["tools_schema"] = (vault_obj.get("tools_schema") or []) if isinstance(vault_obj, dict) else []
    _RAM["synced_at"] = (vault_obj.get("synced_at_ist") or vault_obj.get("updated_at") or "Baseline + Live Telemetry") if isinstance(vault_obj, dict) else "Baseline + Live Telemetry"
    _RAM["records"] = recs
    return _RAM


def append_live_iris_finding_to_s3(tool_key, text):
    vault = load_s3_infra_vault()
    vault["datasets"][tool_key] = text
    _add_records(f"iris_live:{tool_key}", text, vault["records"])
    try:
        base = {"synced_at_ist": time.strftime("%Y-%m-%d %H:%M:%S IST", time.gmtime(time.time() + 19800)), "datasets": vault["datasets"]}
        raw_b = json.dumps(base, ensure_ascii=False).encode("utf-8")
        with open(TMP_VAULT_JSON, "wb") as f:
            f.write(raw_b)
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
            gz.write(raw_b)
        _aws("s3").put_object(Bucket=vault["bucket"], Key=DEFAULT_KEY, Body=buf.getvalue())
    except Exception as e:
        log.debug("S3 append note: %s", e)


def search_vault_exact(question, limit=8):
    vault = load_s3_infra_vault()
    ql = (question or "").lower()
    qtoks = _tokens(ql)
    ids = [m for m in re.findall(r"\b[a-z0-9]+(?:-[a-z0-9]+)+\b|\b\d{1,3}(?:\.\d{1,3}){3}\b", ql) if m not in STOP_WORDS]

    hits = []
    seen = set()
    for r in vault["records"]:
        rt_low = r["text"].lower()
        ov = qtoks & r["tokens"]
        if not ov and not any(x in rt_low for x in ids):
            continue
        sc = len(ov) * 12.0 + sum(35.0 for x in ids if x in rt_low) + sum(10.0 for t in qtoks if t in r["source"].lower())
        sig = rt_low[:130]
        if sig not in seen:
            seen.add(sig)
            hits.append((sc, r))
    hits.sort(key=lambda x: x[0], reverse=True)
    return [r for _, r in hits[:limit]], vault


def _fetch_yaml(fn):
    if GITLAB_TOKEN:
        try:
            url = f"{GITLAB_BASE}/api/v4/projects/{GITLAB_PROJECT}/repository/files/{fn.replace('/', '%2F')}/raw"
            r = _HTTP.get(url, headers={"PRIVATE-TOKEN": GITLAB_TOKEN}, params={"ref": GITLAB_BRANCH}, timeout=2.0)
            if r.status_code == 200:
                return yaml.safe_load(r.text)
        except Exception:
            pass
    p = os.path.join(BASE_DIR, fn)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return yaml.safe_load(f)
        except Exception:
            pass
    return None


def get_services_catalog():
    now = time.time()
    if _RAM["services"] is not None and (now - _RAM["services_ts"] < 300):
        return _RAM["services"]
    doc = _fetch_yaml("services.yaml") or {}
    cat = [
        {"name": str(s.get("name") or "").strip(), "team": str(s.get("team") or ""), "l1": str(s.get("l1") or ""), "l2": str(s.get("l2") or ""), "l3": str(s.get("l3") or "")}
        for s in (doc.get("services") or []) if isinstance(s, dict) and s.get("name")
    ]
    _RAM["services"], _RAM["services_ts"] = cat, now
    return cat


def get_people_directory():
    now = time.time()
    if _RAM["people"] is not None and (now - _RAM["people_ts"] < 300):
        return _RAM["people"]
    people, seen = [], set()
    for fn in ("user.yaml", "jsn.user.yaml"):
        doc = _fetch_yaml(fn)
        if not doc:
            continue
        items = doc.get("users") or doc.get("people") or doc if isinstance(doc, dict) else doc
        arr = ([{"name": v.get("name") or k, **v} for k, v in items.items() if isinstance(v, dict)] if isinstance(items, dict) else [u for u in (items or []) if isinstance(u, dict)])
        for u in arr:
            key = str(u.get("slack_id") or u.get("name") or "").lower().strip()
            if key and key not in seen:
                seen.add(key)
                people.append({"name": str(u.get("name") or ""), "slack_id": str(u.get("slack_id") or ""), "phone": str(u.get("phone") or u.get("mobile") or ""), "team": str(u.get("department") or u.get("team") or ""), "aliases": u.get("aliases") or []})
    _RAM["people"], _RAM["people_ts"] = people, now
    return people


def search_person(q):
    ql = (q or "").strip().lower().lstrip("@")
    return [p for p in get_people_directory() if ql in " ".join([p["name"], p["slack_id"], p["team"], " ".join(str(a) for a in p["aliases"])]).lower()][:5]


def search_service_owner(q):
    ql = (q or "").strip().lower()
    return [s for s in get_services_catalog() if ql in s["name"].lower()][:5]


load_permanent_brain = load_s3_infra_vault