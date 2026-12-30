import os
import json
import time
import logging
import requests
import yaml

log = logging.getLogger("lenskart_knowledge")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_BRAIN_SEED = os.path.join(BASE_DIR, "lenskart_brain.json")
TMP_BRAIN_FILE = "/tmp/lenskart_brain.json"
SSM_BRAIN_PARAM = "/jarvis/lenskart_brain"

GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
GITLAB_PROJECT = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
GITLAB_BRANCH = os.environ.get("GITLAB_BRANCH", "main")

# Core Lenskart DevOps & Platform Topology learned from IRIS & Production Architecture
DEFAULT_LENSKART_TOPOLOGY = {
    "platform_domains": {
        "juno": {
            "role": "Core backend ecommerce, customer session, cart, order, prescriptions, HTO (Home Try-On), and API gateway tier on AWS EKS (prod-eks / preprod-eks).",
            "key_services": [
                "juno-api-gateway (NettyDispatcher; high blast-radius ingress for 180+ dependents)",
                "juno-orion-prod-eks (core upstream called by api-gateway.juno.prod-eks.internal)",
                "juno-ares-prod-eks & juno-ares-hub-prod-eks (high-throughput core catalog/session tier, ~22k+ rpm)",
                "juno-auriga-prod-eks",
                "juno-hto / juno-hto-prod-eks (/api/HTOService/lastorder, Home Try-On bookings)",
                "juno-order & juno-order-reverse-prod-eks (/v2/orders, medibuddy prescription, cancellations)",
                "juno-customer (/internal/v2/customers/me/plain, CustomerSessionException watch)",
                "juno-product (/ProductController/getPosMultiTat)",
                "juno-utility (/UTMController/passUTMData)",
                "juno-fus-prod-eks (v1/fus/audio/upload)",
            ],
        },
        "nexs": {
            "role": "Next-Gen Supply Chain, Warehouse Management (WMS), Fitting, Purchase Orders (PO), Consolidation, and JIT manufacturing on prod-eks.",
            "key_services": [
                "nexs-wms / nexs-wms-prod-eks (shipment status, orderLevel details, characterEncodingFilter)",
                "nexs-fitting / nexs-fitting-prod-eks (/nexs/fitting/getFittingDetail/{id})",
                "nexs-consolidation (Kafka consumer WmsAddverbScanStoreItemConsumer)",
                "nexs-po-api-prod-eks (nexs/api/po/v1/startRetire/homePage)",
                "nexs-analytics",
                "jit.nexs.prod-eks.internal & plant-jit (JIT plant fulfillment)",
                "wms-inventory-state & order-allocation (NXS1 / NXS2 order reassignment)",
            ],
        },
        "scm_and_oms": {
            "role": "Supply Chain Management, Order Sensei (OMS), Inventory Adapters, and Batch Crons.",
            "key_services": [
                "scm-optima / scm-optima-prod-eks (/optima/api/v1/shipment/assignFullfiller; calls jit.nexs.prod-eks.internal)",
                "scm-order-sensei-prod-eks (/oms/api/v1/order/cancel/{incrementId})",
                "scm-inventory-adapter-prod-eks / preprod-eks",
                "scm-cron-prod (batch cron jobs, RedisSentinel, S3 exports)",
            ],
        },
        "storefront_pos_oculus": {
            "role": "Web/Mobile Storefront (Next.js/ECS), Retail Store POS, Eye-Test OCR (Oculus), and Store Ops.",
            "key_services": [
                "lk-ui-en-in-prod-mobilesite (Next.js SSR storefront)",
                "od-ec-prod-ecs (products.search, products.details, api.get-product-more-data on AWS ECS)",
                "pos-order / pos-order-prod-eks (/v2/bulkOrderSummary/searchByIncrementId)",
                "lkstore-prod-eks (api/customers/profiles/faceId)",
                "oculus / oculus-prod-eks (v2.0/eyetest/ocr/power POST — Java OCR compute intensive)",
                "cosmos-ces-adaptor-prod-eks (CesEventListener Kafka message handler)",
                "drysh-ro-orchestrator-prod-eks (device challenge auth orchestrator)",
                "storescore (Flink streaming jobs) & bridge-sanity-service & draco",
            ],
        },
        "data_and_messaging_infra": {
            "mysql_replicas": "32+ MySQL replicas monitored for replication lag (e.g., nexs-db-0-lkprod-10.85.0.147).",
            "kafka_clusters": "Common & domain Kafka clusters; key consumer groups include unicomStockAdjustment-queue-group and expire_unused_barcode_nexs_group.",
            "observability_stack": "New Relic APM (Account 146881), IRIS MCP (incidents/deployments/dependency-graph/lags/ops-tickets), SPOG alerts, GitLab tech_infra/jarvis.",
        },
    }
}

_BRAIN_MEM = {"data": None, "ts": 0}


def _ssm():
    import boto3
    from botocore.config import Config
    return boto3.client(
        "ssm",
        region_name=os.environ.get("AWS_REGION", "ap-south-1"),
        config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 1}),
    )


def _fetch_gitlab_yaml(filename):
    if GITLAB_TOKEN:
        try:
            path = filename.replace("/", "%2F")
            url = f"{GITLAB_BASE}/api/v4/projects/{GITLAB_PROJECT}/repository/files/{path}/raw"
            r = requests.get(url, headers={"PRIVATE-TOKEN": GITLAB_TOKEN}, params={"ref": GITLAB_BRANCH}, timeout=4.0)
            if r.status_code == 200:
                return yaml.safe_load(r.text)
        except Exception as e:
            log.debug("GitLab fetch %s fallback: %s", filename, e)
    local_p = os.path.join(BASE_DIR, filename)
    if os.path.exists(local_p):
        try:
            with open(local_p, encoding="utf-8") as f:
                return yaml.safe_load(f)
        except Exception:
            pass
    return None


def get_people_directory():
    """Loads full names, Slack IDs, aliases, and phone numbers from user.yaml & jsn.user.yaml."""
    people = []
    seen = set()
    for fn in ("user.yaml", "jsn.user.yaml"):
        doc = _fetch_gitlab_yaml(fn)
        if not doc:
            continue
        items = doc.get("users") or doc.get("people") or doc if isinstance(doc, dict) else doc
        if isinstance(items, dict):
            for k, v in items.items():
                if isinstance(v, dict):
                    key = (v.get("slack_id") or k).lower()
                    if key not in seen:
                        seen.add(key)
                        people.append({
                            "name": v.get("name") or k,
                            "slack_id": v.get("slack_id") or v.get("id") or "",
                            "phone": str(v.get("phone") or v.get("mobile") or ""),
                            "team": v.get("team") or v.get("role") or "",
                            "aliases": v.get("aliases") or [],
                        })
        elif isinstance(items, list):
            for u in items:
                if isinstance(u, dict):
                    key = (u.get("slack_id") or u.get("name") or "").lower()
                    if key and key not in seen:
                        seen.add(key)
                        people.append({
                            "name": u.get("name") or "",
                            "slack_id": u.get("slack_id") or u.get("id") or "",
                            "phone": str(u.get("phone") or u.get("mobile") or ""),
                            "team": u.get("team") or u.get("role") or "",
                            "aliases": u.get("aliases") or [],
                        })
    return people


def lookup_person(query):
    q = (query or "").strip().lower().lstrip("@")
    matches = []
    for p in get_people_directory():
        hay = " ".join([p["name"], p["slack_id"], p["team"], " ".join(str(a) for a in p["aliases"])]).lower()
        if q in hay or any(tok in hay for tok in q.split() if len(tok) >= 3):
            matches.append(p)
    return matches[:8]


def load_brain():
    now = time.time()
    if _BRAIN_MEM["data"] and (now - _BRAIN_MEM["ts"] < 180):
        return _BRAIN_MEM["data"]

    brain = {"topology": DEFAULT_LENSKART_TOPOLOGY, "iris_learned": {}, "updated_at": ""}

    # 1. Read local seed file if present in deployment package
    for path in (TMP_BRAIN_FILE, LOCAL_BRAIN_SEED):
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
                if isinstance(saved, dict):
                    brain.update(saved)
                    brain["topology"] = DEFAULT_LENSKART_TOPOLOGY
                break
            except Exception:
                pass

    # 2. Merge persisted IRIS knowledge from AWS SSM
    try:
        raw = _ssm().get_parameter(Name=SSM_BRAIN_PARAM)["Parameter"]["Value"]
        ssm_data = json.loads(raw)
        if isinstance(ssm_data, dict):
            brain.setdefault("iris_learned", {}).update(ssm_data.get("iris_learned") or {})
            if ssm_data.get("updated_at"):
                brain["updated_at"] = ssm_data["updated_at"]
    except Exception:
        pass

    # 3. Attach fresh GitLab services + directory counts
    svc_doc = _fetch_gitlab_yaml("services.yaml") or {}
    svcs = svc_doc.get("services", []) if isinstance(svc_doc, dict) else []
    brain["services_catalog"] = [
        {
            "name": s.get("name"),
            "team": s.get("team", ""),
            "l1": s.get("l1", ""),
            "l2": s.get("l2", ""),
            "l3": s.get("l3", ""),
        }
        for s in svcs[:130] if isinstance(s, dict) and s.get("name")
    ]
    brain["team_contacts"] = get_people_directory()[:90]

    _BRAIN_MEM["data"] = brain
    _BRAIN_MEM["ts"] = now
    return brain


def save_learned_iris_context(new_iris_dict):
    """Persists IRIS MCP topology, active issues, lags, & deployments into Jarvis's permanent brain."""
    brain = load_brain()
    learned = brain.get("iris_learned") or {}
    learned.update(new_iris_dict or {})
    ts_now = time.strftime("%Y-%m-%d %H:%M:%S IST", time.gmtime(time.time() + 19800))
    brain["iris_learned"] = learned
    brain["updated_at"] = ts_now

    _BRAIN_MEM["data"] = brain
    _BRAIN_MEM["ts"] = time.time()

    try:
        with open(TMP_BRAIN_FILE, "w", encoding="utf-8") as f:
            json.dump(brain, f)
    except Exception:
        pass

    # Save compact learned IRIS state to SSM (<3.9KB Standard Parameter limit)
    compact_ssm = {"updated_at": ts_now, "iris_learned": {}}
    budget = 3400
    for k, v in learned.items():
        s_val = v if isinstance(v, str) else json.dumps(v)
        chunk = s_val[: max(300, budget // max(1, len(learned)))]
        compact_ssm["iris_learned"][k] = chunk
    try:
        _ssm().put_parameter(Name=SSM_BRAIN_PARAM, Value=json.dumps(compact_ssm)[:3900], Type="String", Overwrite=True)
    except Exception as e:
        log.warning("SSM brain save note: %s", e)
    return brain