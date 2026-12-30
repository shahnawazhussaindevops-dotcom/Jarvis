import os
import re
import hmac
import json
import time
import socket
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urljoin, quote
from concurrent.futures import ThreadPoolExecutor, as_completed
import boto3
from botocore.config import Config
import requests

log = logging.getLogger("ccb_checkpoint_module")

IST = timezone(timedelta(hours=5, minutes=30))
AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
SELF_FUNCTION_NAME = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "lk-jarvis-slack-bot")
SELF_FUNCTION_URL = os.environ.get(
    "JARVIS_SELF_FUNCTION_URL",
    "https://shmqexfyzm7dsdbq6w5waopfci0ycnhx.lambda-url.ap-south-1.on.aws",
).strip().rstrip("/")
SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "").strip()


def _normalize_url(raw: str, default_url: str = "") -> str:
    val = (raw or "").strip().rstrip("/")
    if not val:
        val = default_url.strip().rstrip("/")
    if val and not val.startswith(("http://", "https://")):
        scheme = "http://" if (".internal" in val or "localhost" in val) else "https://"
        val = f"{scheme}{val}"
    return val


def _derive_web_and_api_roots():
    raw_web = _normalize_url(
        os.environ.get("CHECKPOINT_WEB_URL", ""),
        default_url="http://checkpoint-preprod.lenskart.internal",
    )
    web_root = re.sub(r"/(?:ccb|api)$", "", raw_web, flags=re.I)

    raw_api = _normalize_url(os.environ.get("CHECKPOINT_API_URL", ""))
    if not raw_api:
        api_root = f"{web_root}/api"
    elif raw_api.lower().endswith("/ccb"):
        api_root = re.sub(r"/ccb$", "/api", raw_api, flags=re.I)
    elif "/api" not in urlparse(raw_api).path.lower():
        api_root = f"{raw_api}/api"
    else:
        api_root = raw_api
    return web_root, api_root


CHECKPOINT_WEB_URL, CHECKPOINT_API_URL = _derive_web_and_api_roots()
CHECKPOINT_BOT_TOKEN = os.environ.get("CHECKPOINT_BOT_TOKEN", "").strip()
CHECKPOINT_ACTING_USER = os.environ.get("CHECKPOINT_ACTING_USER", "jarvis@lenskart.com").strip()
JIRA_BASE_URL = os.environ.get("JIRA_BASE_URL", "https://valyoo.atlassian.net").rstrip("/")
if "lenskart.atlassian.net" in JIRA_BASE_URL:
    JIRA_BASE_URL = "https://valyoo.atlassian.net"

CCB_CHANNEL_TECH_UPTIME = os.environ.get("CCB_CHANNEL_TECH_UPTIME", "C0B2E2MV9U1").strip()
CCB_CHANNEL_DEVOPS = os.environ.get("CCB_CHANNEL_DEVOPS", "C0B3HTKCCJV").strip()
CCB_CHANNEL_DATAOPS = os.environ.get("CCB_CHANNEL_DATAOPS", "C0B58J85XMG").strip()

CCB_APPROVER_UIDS = {
    u.strip() for u in os.environ.get("CCB_APPROVER_UIDS", "").split(",") if u.strip()
}

SSM_NOTIFIED_PARAM = "/jarvis/ccb_notified_ids"
SSM_RECORDS_PARAM = "/jarvis/ccb_records_ledger"

PEOPLE_BUCKETS = (
    "Infrastructure & Platform",
    "Security",
    "QA",
    "DevOps",
    "DataOps",
)

SERVER_GENERATED_ROOT_KEYS = {
    "id", "_id", "ccbId", "ccb_id", "code", "number", "displayId", "seq",
    "status", "state", "approvalStatus", "approval_status", "approved",
    "createdAt", "created_at", "updatedAt", "updated_at", "deletedAt",
    "createdBy", "created_by", "updatedBy", "approvedBy", "approved_by",
    "approvals", "signoffs", "comments", "history", "auditLogs", "activities",
    "author", "user", "userId", "requesterId",
}

_HTTP = requests.Session()
_SSM = None
_LAMBDA = None
_STATE = {
    "contract": None,
    "contract_ts": 0,
    "notified_mem": set(),
    "ledger_mem": None,
}


def _ssm():
    global _SSM
    if _SSM is None:
        _SSM = boto3.client(
            "ssm",
            region_name=AWS_REGION,
            config=Config(connect_timeout=0.8, read_timeout=1.5, retries={"max_attempts": 1}),
        )
    return _SSM


def _lambda_client():
    global _LAMBDA
    if _LAMBDA is None:
        _LAMBDA = boto3.client(
            "lambda",
            region_name=AWS_REGION,
            config=Config(connect_timeout=0.8, read_timeout=1.5, retries={"max_attempts": 0}),
        )
    return _LAMBDA


def _dispatch_async(task_payload: dict, slack_client=None):
    event_obj = {"source": "jarvis.ccb_async", **task_payload}
    raw_json = json.dumps(event_obj)
    try:
        _lambda_client().invoke(
            FunctionName=SELF_FUNCTION_NAME,
            InvocationType="Event",
            Payload=raw_json.encode("utf-8"),
        )
        return
    except Exception as e:
        log.warning("Lambda self-invoke unavailable (%s), trying HMAC Function URL async", e)

    if SELF_FUNCTION_URL and SIGNING_SECRET:
        try:
            ts = str(int(time.time()))
            sig = hmac.new(SIGNING_SECRET.encode("utf-8"), f"async:{ts}:{raw_json}".encode("utf-8"), hashlib.sha256).hexdigest()
            try:
                _HTTP.post(
                    f"{SELF_FUNCTION_URL}/api/internal-async",
                    data=raw_json.encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Jarvis-Async-Ts": ts, "X-Jarvis-Async-Sig": sig},
                    timeout=(0.8, 0.35),
                )
                return
            except requests.exceptions.ReadTimeout:
                return
        except Exception:
            pass

    if slack_client is not None:
        handle_async_ccb_event(event_obj, slack_client)


def _cp_headers() -> dict:
    if not CHECKPOINT_BOT_TOKEN:
        raise RuntimeError("Missing `CHECKPOINT_BOT_TOKEN` in Lambda Environment Variables.")
    return {
        "Authorization": f"Bearer {CHECKPOINT_BOT_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _host_resolves_fast(base_url: str):
    try:
        host = urlparse(base_url).hostname or ""
        if not host:
            return False, "empty_host"
        socket.getaddrinfo(host, None)
        return True, host
    except Exception as e:
        return False, str(e)


def _extract_list_from_json(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in ("ccbs", "data", "items", "requests", "changes", "activities", "results", "rows"):
            if isinstance(payload.get(k), list):
                return payload[k]
    return None


def _extract_all_label_key_pairs(text: str) -> dict:
    out = {}
    if not text:
        return out
    variants = [text]
    if '\\"' in text:
        variants.append(text.replace('\\"', '"'))

    obj_re = re.compile(r"\{[^{}]{6,260}\}")
    key_re = re.compile(r'(?:["\']?(?:key|name|id|field|slug|fieldKey)["\']?)\s*:\s*["\']([a-zA-Z0-9_.-]{2,45})["\']')
    lbl_re = re.compile(r'(?:["\']?(?:label|title|heading)["\']?)\s*:\s*["\']([^"\']{2,70})["\']')

    for blob in variants:
        for m in obj_re.finditer(blob):
            frag = m.group(0)
            if "label" not in frag and "title" not in frag and "Description" not in frag:
                continue
            km = key_re.search(frag)
            lm = lbl_re.search(frag)
            if km and lm:
                k_val = km.group(1).strip()
                l_val = lm.group(1).strip()
                if not k_val.startswith("/") and k_val not in ("div", "span", "button", "input", "form", "section"):
                    out[l_val] = k_val
    return out


def _prioritize_nextjs_scripts(html_texts: list) -> list:
    scripts = []
    for h in html_texts:
        for s in re.findall(r'<script[^>]+src=["\']([^"\']+\.js[^"\']*)["\']', h or ""):
            if s not in scripts:
                scripts.append(s)

    def _rank(s: str) -> int:
        sl = s.lower()
        if "ccb" in sl and ("new" in sl or "create" in sl or "form" in sl):
            return 0
        if "ccb" in sl:
            return 1
        if "/app/" in sl or "page-" in sl:
            return 2
        if any(skip in sl for skip in ("polyfill", "webpack-", "main-app-", "fd9d1056-", "framework-")):
            return 9
        return 4

    return sorted(scripts, key=_rank)


def discover_checkpoint_contract(force=False) -> dict:
    now = time.time()
    if not force and _STATE["contract"] and (now - _STATE["contract_ts"] < 180):
        return _STATE["contract"]

    contract = {
        "reachable": False,
        "dns_note": "",
        "collection_url": f"{CHECKPOINT_API_URL}/ccbs",
        "web_list_url": f"{CHECKPOINT_WEB_URL}/ccb",
        "web_detail_supported": False,
        "sample_ccb_keys": [],
        "sample_data_keys": [],
        "templates_seen": {},
        "ccb_samples": [],
        "label_to_key_map": {},
        "js_api_routes": [],
        "js_post_snippets": [],
        "ccb_count": 0,
    }

    ok_dns, dns_info = _host_resolves_fast(CHECKPOINT_API_URL)
    if not ok_dns:
        contract["dns_note"] = dns_info
        _STATE["contract"] = contract
        _STATE["contract_ts"] = now
        return contract

    contract["reachable"] = True

    sample_rows = []
    for sub in ("/ccbs", "/ccb", "/changes", "/requests"):
        u = f"{CHECKPOINT_API_URL}{sub}"
        try:
            r = _HTTP.get(u, headers=_cp_headers(), timeout=(1.5, 3.0))
            if r.status_code == 200 and "json" in (r.headers.get("Content-Type") or "").lower():
                rows = _extract_list_from_json(r.json())
                if rows is not None:
                    contract["collection_url"] = u
                    sample_rows = rows
                    contract["ccb_count"] = len(rows)
                    break
        except Exception as e:
            contract["dns_note"] = str(e)[:120]

    detail_records = []
    if sample_rows:
        ids_to_fetch = []
        for row in sample_rows[:11]:
            if isinstance(row, dict):
                rid = str(row.get("id") or row.get("ccbId") or row.get("code") or row.get("_id") or "")
                if rid and rid not in ids_to_fetch:
                    ids_to_fetch.append(rid)

        def _fetch_one_ccb(cid):
            try:
                dr = _HTTP.get(f"{contract['collection_url']}/{quote(cid, safe='')}", headers=_cp_headers(), timeout=(1.2, 2.5))
                if dr.status_code == 200 and "json" in (dr.headers.get("Content-Type") or "").lower():
                    dj = dr.json()
                    if isinstance(dj, dict):
                        inner = dj.get("ccb") or dj.get("data")
                        return inner if isinstance(inner, dict) and ("title" in inner or "windowAt" in inner) else dj
            except Exception:
                pass
            return None

        ordered_map = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            fmap = {pool.submit(_fetch_one_ccb, cid): cid for cid in ids_to_fetch[:11]}
            for f in as_completed(fmap):
                cid = fmap[f]
                rec = f.result()
                if isinstance(rec, dict):
                    ordered_map[cid] = rec
        detail_records = [ordered_map[c] for c in ids_to_fetch if c in ordered_map]

        if not detail_records:
            detail_records = [r for r in sample_rows[:6] if isinstance(r, dict)]

        if ids_to_fetch:
            try:
                wr = _HTTP.get(f"{CHECKPOINT_WEB_URL}/ccb/{quote(ids_to_fetch[0], safe='')}", timeout=(1.0, 2.0))
                if wr.status_code == 200:
                    contract["web_detail_supported"] = True
            except Exception:
                pass

    all_root_keys = []
    all_data_keys = []
    for rec in detail_records:
        tmpl = str(rec.get("template") or "unknown")
        r_keys = list(rec.keys())
        d_obj = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        d_keys = list(d_obj.keys())

        for rk in r_keys:
            if rk not in all_root_keys:
                all_root_keys.append(rk)
        for dk in d_keys:
            if dk not in all_data_keys:
                all_data_keys.append(dk)

        t_entry = contract["templates_seen"].setdefault(tmpl, {"root_keys": [], "data_keys": [], "count": 0})
        t_entry["count"] += 1
        for rk in r_keys:
            if rk not in t_entry["root_keys"]:
                t_entry["root_keys"].append(rk)
        for dk in d_keys:
            if dk not in t_entry["data_keys"]:
                t_entry["data_keys"].append(dk)

        if len(contract["ccb_samples"]) < 4:
            contract["ccb_samples"].append({
                "id": rec.get("id") or rec.get("ccbId") or rec.get("code"),
                "template": tmpl,
                "title": rec.get("title"),
                "root_keys": r_keys,
                "data": d_obj,
                "string_root_fields": {
                    k: str(v)[:80]
                    for k, v in rec.items()
                    if isinstance(v, str) and k not in ("id", "windowAt", "windowEndAt", "createdAt", "updatedAt")
                },
            })

    contract["sample_ccb_keys"] = all_root_keys
    contract["sample_data_keys"] = all_data_keys

    for tmpl_sub in ("/templates", "/ccb-templates", "/ccbs/templates", "/ccb/templates", "/config", "/meta", "/form-config"):
        try:
            tr = _HTTP.get(f"{CHECKPOINT_API_URL}{tmpl_sub}", headers=_cp_headers(), timeout=(1.0, 2.0))
            if tr.status_code == 200 and "json" in (tr.headers.get("Content-Type") or "").lower():
                contract["label_to_key_map"].update(_extract_all_label_key_pairs(tr.text))
        except Exception:
            continue

    html_pages = []
    for page_path in ("/ccb/new", "/ccb/create", "/ccb", "/"):
        try:
            pr = _HTTP.get(
                f"{CHECKPOINT_WEB_URL}{page_path}",
                headers={"Authorization": f"Bearer {CHECKPOINT_BOT_TOKEN}", "Accept": "text/html"},
                timeout=(1.2, 2.2),
            )
            if pr.status_code == 200 and pr.text:
                html_pages.append(pr.text)
                contract["label_to_key_map"].update(_extract_all_label_key_pairs(pr.text))
        except Exception:
            continue

    ranked_scripts = _prioritize_nextjs_scripts(html_pages)[:22]
    if ranked_scripts:
        def _scan_js_chunk(s_src):
            try:
                jr = _HTTP.get(urljoin(CHECKPOINT_WEB_URL + "/", s_src), timeout=(1.2, 2.5))
                if jr.status_code == 200 and jr.text:
                    txt = jr.text
                    routes = re.findall(r'["\'`](/api/[a-zA-Z0-9_${}/_-]{2,65})["\'`]', txt)
                    pairs = _extract_all_label_key_pairs(txt)
                    snippets = []
                    for anchor in ("/api/ccbs", "Required fields are missing", "windowEndAt", "riskNote"):
                        for m in re.finditer(re.escape(anchor), txt):
                            s_frag = txt[max(0, m.start() - 220): min(len(txt), m.end() + 340)]
                            snippets.append(f"[{s_src.rsplit('/',1)[-1]} @ {anchor}] {s_frag}")
                            if len(snippets) >= 3:
                                break
                    return routes, pairs, snippets
            except Exception:
                pass
            return [], {}, []

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_scan_js_chunk, s) for s in ranked_scripts]
            for f in as_completed(futs):
                rts, prs, snips = f.result()
                for rt in rts:
                    if rt not in contract["js_api_routes"]:
                        contract["js_api_routes"].append(rt)
                contract["label_to_key_map"].update(prs)
                for sn in snips:
                    if len(contract["js_post_snippets"]) < 8:
                        contract["js_post_snippets"].append(sn)

    for mapped_k in contract["label_to_key_map"].values():
        if mapped_k not in contract["sample_data_keys"] and mapped_k not in SERVER_GENERATED_ROOT_KEYS:
            contract["sample_data_keys"].append(mapped_k)

    _STATE["contract"] = contract
    _STATE["contract_ts"] = now
    return contract


def _build_ccb_web_url(cid: str) -> str:
    clean_id = (cid or "").strip()
    if not clean_id or clean_id.startswith("LOCAL-"):
        return f"{CHECKPOINT_WEB_URL}/ccb"
    contract = _STATE["contract"] or {}
    if contract.get("web_detail_supported"):
        return f"{CHECKPOINT_WEB_URL}/ccb/{quote(clean_id, safe='')}"
    return f"{CHECKPOINT_WEB_URL}/ccb"


def _parse_ist_datetime(val):
    if not val:
        return None
    if isinstance(val, (int, float)):
        ts = val / 1000.0 if val > 1e12 else float(val)
        return datetime.fromtimestamp(ts, tz=IST)
    s = str(val).strip()
    if s.isdigit():
        ts = int(s) / 1000.0 if len(s) > 10 else float(s)
        return datetime.fromtimestamp(ts, tz=IST)
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M", "%Y/%m/%d %H:%M", "%d %b %Y, %I:%M %p IST"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=IST)
        except Exception:
            continue
    return None


def _extract_emails(raw_text: str, fallback_email: str = "") -> list:
    found = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text or "")
    cleaned = []
    for e in found:
        el = e.lower().strip()
        if el not in cleaned:
            cleaned.append(el)
    if not cleaned and fallback_email and "@" in fallback_email:
        cleaned.append(fallback_email.lower().strip())
    return cleaned


def _format_jira_url(raw_jira: str) -> str:
    s = (raw_jira or "").strip()
    if not s:
        return JIRA_BASE_URL
    if s.startswith(("http://", "https://")):
        return s
    m = re.search(r"\b([A-Z][A-Z0-9]{1,12}-\d{1,7})\b", s.upper())
    if m:
        return f"{JIRA_BASE_URL}/browse/{m.group(1)}"
    return f"{JIRA_BASE_URL}/browse/{s.lstrip('/')}"


def _parse_people_signoffs(raw_people_text: str):
    people = {k: [] for k in PEOPLE_BUCKETS}
    dev_signoffs = []
    txt = (raw_people_text or "").strip()
    if not txt:
        return people, dev_signoffs

    for ch in [c.strip() for c in re.split(r"[\n;]+", txt) if c.strip()]:
        emails = _extract_emails(ch)
        if not emails:
            continue
        low = ch.lower()
        if ":" in ch:
            prefix = low.split(":", 1)[0]
            if "infra" in prefix or "platform" in prefix:
                target = "Infrastructure & Platform"
            elif "sec" in prefix:
                target = "Security"
            elif "qa" in prefix or "test" in prefix:
                target = "QA"
            elif "data" in prefix or "db" in prefix:
                target = "DataOps"
            elif "dev" in prefix and "ops" not in prefix:
                for em in emails:
                    if em not in dev_signoffs:
                        dev_signoffs.append(em)
                continue
            else:
                target = "DevOps"
        else:
            target = "DevOps"

        if not people[target]:
            people[target] = [emails[0]]

    return people, dev_signoffs


def _exhaustive_description_keys(learned_map: dict) -> list:
    keys = []
    for lbl, k in (learned_map or {}).items():
        if any(w in lbl.lower() for w in ("desc", "what", "summary", "detail", "overview", "change")):
            if k not in keys:
                keys.append(k)
    for k in (
        "desc",
        "description",
        "Description",
        "changeDescription",
        "change_description",
        "changeDesc",
        "change_desc",
        "detailedDescription",
        "whatChanged",
        "what_changed",
        "whatIsChanging",
        "summary",
        "changeSummary",
        "details",
        "changeDetails",
        "overview",
        "purpose",
        "reason",
        "objective",
        "scope",
        "notes",
        "content",
        "body",
        "project",
    ):
        if k not in keys:
            keys.append(k)
    return keys


def build_checkpoint_site_payload(form_data: dict, requester_email: str, contract: dict = None) -> dict:
    contract = contract or {}
    learned_lmap = contract.get("label_to_key_map") or {}
    templates_seen = contract.get("templates_seen") or {}

    start_dt = _parse_ist_datetime(form_data["start_time"])
    if not start_dt:
        raise ValueError("Invalid Start Time. Use `YYYY-MM-DD HH:MM` in IST (e.g. `2026-12-28 18:00`).")
    dur_mins = max(15, int(form_data.get("duration_mins") or 60))
    end_dt = start_dt + timedelta(minutes=dur_mins)

    owner_emails = _extract_emails(form_data.get("system_owner", ""), fallback_email=requester_email or CHECKPOINT_ACTING_USER)
    system_owner = owner_emails[0] if owner_emails else CHECKPOINT_ACTING_USER

    team_name = (form_data.get("team") or "JUNO").strip()
    approvers = _extract_emails(form_data.get("approvers", ""), fallback_email=system_owner)
    people_map, dev_signoffs = _parse_people_signoffs(form_data.get("people_raw", ""))

    env_val = (form_data.get("environment") or "Preprod").strip()
    risk_val = (form_data.get("risk") or "Low").strip()
    tested_val = "No" if str(form_data.get("tested", "Yes")).strip().lower() == "no" else "Yes"
    bu_val = (form_data.get("business_unit") or "Lenskart India").strip()

    requested_tmpl = (form_data.get("template") or "general").strip()
    tmpl_val = requested_tmpl
    if templates_seen and requested_tmpl not in templates_seen:
        for seen_t in templates_seen.keys():
            if seen_t != "unknown" and seen_t.lower() == requested_tmpl.lower():
                tmpl_val = seen_t
                break

    title_val = form_data["title"].strip()
    systems_val = (form_data.get("systems") or team_name).strip()
    desc_val = (form_data.get("desc") or f"{title_val} on {systems_val}").strip()
    risk_note_val = (form_data.get("risk_note") or f"{risk_val} risk change on {systems_val}").strip()
    rollback_val = (form_data.get("rollback") or "Revert deployment to previous stable version").strip()
    jira_val = _format_jira_url(form_data.get("jira", ""))

    data_map = {
        "tested": tested_val,
        "riskNote": risk_note_val,
        "systems": systems_val,
        "project": systems_val,
        "rollback": rollback_val,
        "jira": jira_val,
    }
    for dk_desc in _exhaustive_description_keys(learned_lmap):
        data_map.setdefault(dk_desc, desc_val)

    for dk in (contract.get("sample_data_keys") or []):
        if dk in data_map and str(data_map[dk]).strip():
            continue
        dkl = dk.lower()
        if "jira" in dkl or "ticket" in dkl or "url" in dkl or "link" in dkl:
            data_map[dk] = jira_val
        elif "test" in dkl:
            data_map[dk] = tested_val
        elif "roll" in dkl or "revert" in dkl or "backout" in dkl:
            data_map[dk] = rollback_val
        elif "sys" in dkl or "service" in dkl or "app" in dkl or "comp" in dkl:
            data_map[dk] = systems_val
        elif "proj" in dkl or "repo" in dkl:
            data_map[dk] = systems_val
        elif "risk" in dkl or "impact" in dkl:
            data_map[dk] = risk_note_val
        else:
            data_map[dk] = desc_val

    payload = {
        "template": tmpl_val,
        "title": title_val,
        "description": desc_val,
        "desc": desc_val,
        "summary": desc_val,
        "environment": env_val,
        "risk": risk_val,
        "businessUnit": bu_val,
        "systemOwner": system_owner,
        "windowAt": start_dt.replace(microsecond=0).isoformat(timespec="seconds"),
        "windowEndAt": end_dt.replace(microsecond=0).isoformat(timespec="seconds"),
        "service": [
            {
                "team": team_name,
                "approvers": approvers,
            }
        ],
        "people": people_map,
        "developerSignoffs": dev_signoffs,
        "data": data_map,
    }

    core_root = set(payload.keys()) | SERVER_GENERATED_ROOT_KEYS
    for rk in (contract.get("sample_ccb_keys") or []):
        if rk not in core_root:
            rkl = rk.lower()
            if any(w in rkl for w in ("desc", "summary", "detail", "reason", "purpose", "note", "overview", "scope", "body")):
                payload[rk] = desc_val

    return payload


def _pick(d: dict, *keys, default=""):
    for k in keys:
        v = d.get(k)
        if v is not None and not isinstance(v, (list, dict)) and str(v).strip() != "":
            return v
    return default


def _normalize_ccb(raw: dict):
    if not isinstance(raw, dict):
        return None

    data_obj = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    cid = str(_pick(raw, "ccbId", "ccb_id", "code", "number", "displayId", "id", "_id", "requestId", default=""))
    title = str(_pick(raw, "title", "summary", "name", default="Untitled Change"))

    status_raw = str(_pick(raw, "status", "state", "approvalStatus", "approval_status", default="Awaiting")).lower()
    if raw.get("approved") is True and "reject" not in status_raw:
        status_raw = "approved"

    svc_field = raw.get("service")
    teams, approvers = [], []
    if isinstance(svc_field, list):
        for item in svc_field:
            if isinstance(item, dict):
                if item.get("team"):
                    teams.append(str(item["team"]))
                for ap in (item.get("approvers") or []):
                    if ap:
                        approvers.append(str(ap))
            elif isinstance(item, str):
                teams.append(item)
    elif isinstance(svc_field, str) and svc_field.strip():
        teams.append(svc_field.strip())

    dept = ", ".join(teams) or str(_pick(raw, "department", "team", "businessUnit", default="Engineering"))
    systems_str = str(_pick(data_obj, "systems", "Systems", "project") or _pick(raw, "systems", "component", default="")).strip()
    service_display = (
        f"{systems_str} ({dept})"
        if (systems_str and dept and dept.lower() not in systems_str.lower())
        else (systems_str or dept or "Lenskart Infra")
    )

    env = str(_pick(raw, "environment", "env", default="Preprod"))
    risk = str(_pick(raw, "risk", default="Low"))
    risk_note = str(_pick(data_obj, "riskNote", "Risk Note") or _pick(raw, "impact", default="")).strip()
    impact_display = f"{risk} Risk — {risk_note}" if (risk_note and risk.lower() not in risk_note.lower()) else (risk_note or f"{risk} Risk")

    owner = str(_pick(raw, "systemOwner", "owner", "requestedBy", "requested_by", "createdBy", default=CHECKPOINT_ACTING_USER))
    approver = str(_pick(raw, "approvedBy", "approved_by", "approver", default=", ".join(approvers[:2])))
    rollback = str(_pick(data_obj, "rollback", "rollbackPlan", "Rollback Plan", "Rollback") or _pick(raw, "rollback", default="Standard rollback"))
    ref_link = str(_pick(data_obj, "jira", "Jira") or _pick(raw, "jira", "ref_link", default=""))

    start_raw = _pick(raw, "windowAt", "start_iso", "scheduled_start", "scheduledStart", "startTime", "start_str")
    end_raw = _pick(raw, "windowEndAt", "end_iso", "scheduled_end", "scheduledEnd", "endTime", "end_str")
    start_dt = _parse_ist_datetime(start_raw)
    end_dt = _parse_ist_datetime(end_raw)

    is_approved = any(w in status_raw for w in ("approv", "confirm", "scheduled", "cleared", "ready")) and "await" not in status_raw
    is_active = any(w in status_raw for w in ("active", "in_progress", "in-progress", "running", "ongoing"))
    is_done = any(w in status_raw for w in ("complet", "closed", "done", "cancel", "reject"))

    web_link = str(raw.get("web_url") or raw.get("url") or _build_ccb_web_url(cid))
    if "/requests/" in web_link or "/ccbs/" in web_link:
        web_link = _build_ccb_web_url(cid)

    return {
        "id": cid or f"CCB-{int(time.time()) % 100000}",
        "raw_id": str(raw.get("id") or raw.get("_id") or cid),
        "title": title[:120],
        "status": status_raw.upper(),
        "is_approved": is_approved and not is_done,
        "is_active": is_active,
        "is_done": is_done,
        "service": service_display[:90],
        "env": env[:24],
        "dept": dept[:50],
        "owner": owner[:60],
        "approver": approver[:80],
        "impact": impact_display[:100],
        "rollback": rollback[:200],
        "ref_link": ref_link[:140],
        "windowAt": start_dt.isoformat(timespec="seconds") if start_dt else str(start_raw),
        "windowEndAt": end_dt.isoformat(timespec="seconds") if end_dt else str(end_raw),
        "start_dt": start_dt,
        "end_dt": end_dt,
        "start_str": start_dt.strftime("%d %b %Y, %I:%M %p IST") if start_dt else (str(start_raw) or "TBD"),
        "end_str": end_dt.strftime("%I:%M %p IST") if end_dt else (str(end_raw) or ""),
        "web_url": web_link,
    }


def _load_ssm_ledger():
    if _STATE["ledger_mem"] is not None:
        return _STATE["ledger_mem"]
    try:
        raw = _ssm().get_parameter(Name=SSM_RECORDS_PARAM)["Parameter"]["Value"]
        arr = json.loads(raw)
        if isinstance(arr, list):
            cleaned = [x for x in arr if not str(x.get("id", "")).startswith("LOCAL-")]
            _STATE["ledger_mem"] = cleaned
            return cleaned
    except Exception:
        pass
    _STATE["ledger_mem"] = []
    return _STATE["ledger_mem"]


def _save_ssm_ledger(records: list):
    compact = [
        {k: v for k, v in r.items() if k not in ("start_dt", "end_dt")}
        for r in records[:35]
        if not str(r.get("id", "")).startswith("LOCAL-")
    ]
    _STATE["ledger_mem"] = compact
    try:
        _ssm().put_parameter(
            Name=SSM_RECORDS_PARAM,
            Value=json.dumps(compact, ensure_ascii=False),
            Type="String",
            Overwrite=True,
        )
    except Exception as e:
        log.warning("SSM CCB ledger save note: %s", e)


def list_checkpoint_ccbs(limit=20):
    contract = discover_checkpoint_contract(force=False)
    items = []
    sync_state = "ssm_ledger_active"
    api_note = contract.get("dns_note") or ""

    if CHECKPOINT_BOT_TOKEN and contract.get("reachable"):
        url = contract["collection_url"]
        try:
            r = _HTTP.get(url, headers=_cp_headers(), timeout=(1.5, 3.2))
            if r.status_code == 200:
                rows = _extract_list_from_json(r.json())
                if rows is not None:
                    sync_state = "live_checkpoint"
                    for row in rows:
                        norm = _normalize_ccb(row)
                        if norm:
                            items.append(norm)
            else:
                api_note = f"GET {url} -> HTTP {r.status_code}"
        except Exception as e:
            api_note = str(e)[:120]

    seen_ids = {x["id"] for x in items}
    for saved in _load_ssm_ledger():
        norm = _normalize_ccb(saved)
        if norm and norm["id"] not in seen_ids and not norm["id"].startswith("LOCAL-"):
            seen_ids.add(norm["id"])
            items.append(norm)

    items.sort(key=lambda x: (x["start_dt"] or datetime.min.replace(tzinfo=IST)), reverse=True)
    return items[:limit], sync_state, api_note


def create_checkpoint_ccb(form_data: dict, requester_email: str):
    contract = discover_checkpoint_contract(force=False)
    site_payload = build_checkpoint_site_payload(form_data, requester_email, contract=contract)

    if not CHECKPOINT_BOT_TOKEN:
        raise RuntimeError("`CHECKPOINT_BOT_TOKEN` is missing in Lambda Environment Variables.")

    if not contract.get("reachable"):
        raise RuntimeError(
            f"Cannot resolve `{CHECKPOINT_API_URL}` from Lambda (`{contract.get('dns_note')}`). Verify Lambda VPC attachment."
        )

    url = contract["collection_url"]

    strict_12 = {
        k: v
        for k, v in site_payload.items()
        if k in {
            "template", "title", "environment", "risk", "businessUnit",
            "systemOwner", "windowAt", "windowEndAt", "service",
            "people", "developerSignoffs", "data",
        }
    }
    candidates = [site_payload, strict_12]

    ccb_samples = contract.get("ccb_samples") or []
    if ccb_samples:
        latest_tmpl = str(ccb_samples[0].get("template") or "").strip()
        if latest_tmpl and latest_tmpl != "unknown" and latest_tmpl != site_payload["template"]:
            alt_tmpl_payload = json.loads(json.dumps(site_payload))
            alt_tmpl_payload["template"] = latest_tmpl
            candidates.append(alt_tmpl_payload)

    last_status = 0
    last_body = ""

    for cand in candidates:
        r = _HTTP.post(url, headers=_cp_headers(), json=cand, timeout=(2.0, 5.0))
        last_status = r.status_code
        last_body = (r.text or "").strip()

        if r.status_code in (200, 201, 202):
            resp_obj = r.json() if last_body.startswith("{") else {}
            created_raw = (
                resp_obj.get("ccb")
                or resp_obj.get("data")
                or resp_obj.get("request")
                or resp_obj.get("change")
                or resp_obj
            )
            if not isinstance(created_raw, dict) or not (
                created_raw.get("id") or created_raw.get("ccbId") or created_raw.get("code") or created_raw.get("title")
            ):
                merged = dict(cand)
                if isinstance(resp_obj, dict):
                    merged.update({k: v for k, v in resp_obj.items() if k != "data"})
                if isinstance(created_raw, dict):
                    merged.update(created_raw)
                created_raw = merged

            created_norm = _normalize_ccb(created_raw)
            ledger = [x for x in _load_ssm_ledger() if str(x.get("id")) != created_norm["id"]]
            ledger.insert(0, created_norm)
            _save_ssm_ledger(ledger)
            return created_norm, True, f"POST {url} -> HTTP {r.status_code}", cand

    raise RuntimeError(f"`POST {url}` returned HTTP {last_status}: `{last_body[:340]}`")


def approve_checkpoint_ccb(ccb_id: str, approver_email: str):
    contract = discover_checkpoint_contract(force=False)
    actor = approver_email or CHECKPOINT_ACTING_USER
    coll_url = contract["collection_url"]
    clean_id = str(ccb_id).strip()

    if clean_id.startswith("LOCAL-"):
        return False, None, f"Stale local draft `{clean_id}` removed — raise a fresh CCB via `/ccb new`."

    enc_id = quote(clean_id, safe="")
    attempts = [
        ("POST", f"{coll_url}/{enc_id}/approve", {"approver": actor, "email": actor, "approvedBy": actor, "status": "Approved"}),
        ("POST", f"{coll_url}/{enc_id}/signoff", {"email": actor, "approver": actor, "status": "Approved"}),
        ("POST", f"{coll_url}/{enc_id}/approvals", {"email": actor, "approver": actor, "decision": "Approved", "status": "Approved"}),
        ("PATCH", f"{coll_url}/{enc_id}", {"status": "Approved", "approvedBy": actor}),
        ("PUT", f"{coll_url}/{enc_id}", {"status": "Approved", "approvedBy": actor}),
    ]

    last_note = ""
    synced_remote = False
    if CHECKPOINT_BOT_TOKEN and contract.get("reachable"):
        for method, u, body in attempts:
            try:
                r = _HTTP.request(method, u, headers=_cp_headers(), json=body, timeout=(1.5, 3.2))
                if r.status_code < 300:
                    synced_remote = True
                    last_note = f"{method} {u} -> HTTP {r.status_code}"
                    break
                if r.status_code not in (404, 405):
                    last_note = f"{method} {u} -> HTTP {r.status_code}: {(r.text or '')[:160]}"
            except Exception as e:
                last_note = str(e)[:120]

    ccbs, _, _ = list_checkpoint_ccbs(limit=25)
    matched = next((c for c in ccbs if c["id"] == clean_id or c.get("raw_id") == clean_id), None)
    if matched and synced_remote:
        matched["status"] = "APPROVED"
        matched["is_approved"] = True
        matched["approver"] = actor

    return synced_remote, matched, (last_note or f"Sign off directly on <{CHECKPOINT_WEB_URL}/ccb|Checkpoint CCB> (`{clean_id}`).")


def _target_channels():
    out, seen = [], set()
    for lbl, cid in (
        ("Tech Uptime", CCB_CHANNEL_TECH_UPTIME),
        ("DevOps", CCB_CHANNEL_DEVOPS),
        ("DataOps", CCB_CHANNEL_DATAOPS),
    ):
        if cid and cid not in seen:
            seen.add(cid)
            out.append((lbl, cid))
    return out


def _load_notified_ids():
    ids = set(_STATE["notified_mem"])
    try:
        raw = _ssm().get_parameter(Name=SSM_NOTIFIED_PARAM)["Parameter"]["Value"]
        arr = json.loads(raw)
        if isinstance(arr, list):
            ids.update(str(x) for x in arr)
    except Exception:
        pass
    _STATE["notified_mem"] = ids
    return ids


def _mark_ccb_notified(dedup_key: str):
    ids = _load_notified_ids()
    ids.add(str(dedup_key))
    trimmed = sorted(list(ids))[-250:]
    _STATE["notified_mem"] = set(trimmed)
    try:
        _ssm().put_parameter(Name=SSM_NOTIFIED_PARAM, Value=json.dumps(trimmed), Type="String", Overwrite=True)
    except Exception as e:
        log.warning("SSM notified save note: %s", e)


def _build_30min_alert_blocks(ccb: dict, mins_left: int):
    end_part = f" → `{ccb['end_str']}`" if ccb.get("end_str") else ""
    ref_part = f"\n• *Jira:* {ccb['ref_link']}" if ccb.get("ref_link") else ""
    approver_part = f" _(Approvers: `{ccb['approver']}`)_" if ccb.get("approver") else ""
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"⏰ Change Management Starting in ~{mins_left} Mins"},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*CCB Change:* *{ccb['title']}* (`{ccb['id']}`)\n"
                    f"• *Status:* ✅ `{ccb['status']}`{approver_part}\n"
                    f"• *Systems / Team:* `{ccb['service']}`  ·  *Env:* `{ccb['env']}`\n"
                    f"• *Window:* `{ccb['start_str']}`{end_part}\n"
                    f"• *Risk:* {ccb['impact']}  ·  *System Owner:* `{ccb['owner']}`"
                    f"{ref_part}\n"
                    f"• *Rollback Plan:* _{ccb['rollback'][:180]}_"
                ),
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open Checkpoint CCB"},
                    "url": ccb["web_url"],
                    "action_id": "ccb_noop_link",
                }
            ],
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"🛡️ _Jarvis Automated Change-Management Alert (`{CHECKPOINT_ACTING_USER}`) · Tech Uptime · DevOps · DataOps_",
                }
            ],
        },
    ]


def broadcast_ccb_to_three_channels(slack_client, ccb: dict, mins_left=30, prefix_title=""):
    blocks = _build_30min_alert_blocks(ccb, mins_left)
    fallback_txt = f"{prefix_title}⏰ Approved CCB '{ccb['title']}' ({ccb['service']}) starts in ~{mins_left} mins at {ccb['start_str']}."
    delivered, errors = [], []
    for label, ch_id in _target_channels():
        try:
            slack_client.chat_postMessage(channel=ch_id, text=fallback_txt, blocks=blocks)
            delivered.append(f"{label} (`{ch_id}`)")
        except Exception as e:
            if "not_in_channel" in str(e):
                try:
                    slack_client.conversations_join(channel=ch_id)
                    slack_client.chat_postMessage(channel=ch_id, text=fallback_txt, blocks=blocks)
                    delivered.append(f"{label} (`{ch_id}`)")
                    continue
                except Exception as e2:
                    e = e2
            errors.append(f"{label} (`{ch_id}`): `{e}`")
    return delivered, errors


def run_ccb_30min_notifier(slack_client):
    now_ist = datetime.now(IST)
    ccbs, sync_state, api_note = list_checkpoint_ccbs(limit=40)
    notified_ids = _load_notified_ids()
    sent_now = []

    for ccb in ccbs:
        if not ccb["is_approved"] or not ccb["start_dt"]:
            continue
        mins_until = (ccb["start_dt"] - now_ist).total_seconds() / 60.0
        if 10.0 <= mins_until <= 35.0:
            dedup_key = f"{ccb['id']}:{ccb['start_dt'].strftime('%Y%m%d%H%M')}"
            if dedup_key in notified_ids:
                continue
            delivered, errs = broadcast_ccb_to_three_channels(slack_client, ccb, mins_left=max(1, round(mins_until)))
            if delivered:
                _mark_ccb_notified(dedup_key)
                sent_now.append({"ccb_id": ccb["id"], "title": ccb["title"], "channels": delivered, "errors": errs})

    return {
        "checked_at_ist": now_ist.strftime("%Y-%m-%d %I:%M:%S %p IST"),
        "source": sync_state,
        "inspected_count": len(ccbs),
        "alerts_sent": sent_now,
        "api_note": api_note[:160] if api_note else "",
    }


def probe_checkpoint_api() -> str:
    c = discover_checkpoint_contract(force=True)
    if not c["reachable"]:
        return f"⚠️ *Unreachable:* `{CHECKPOINT_API_URL}` (`{c['dns_note']}`)"
    return (
        f"• *Collection API:* `{c['collection_url']}` (Live CCBs: `{c['ccb_count']}`)\n"
        f"• *Templates Seen:* `{json.dumps(c['templates_seen'])}`\n"
        f"• *All CCB Root Keys:* `{', '.join(c['sample_ccb_keys'][:20])}`\n"
        f"• *All CCB `data` Keys:* `{', '.join(c['sample_data_keys'][:20])}`\n"
        f"• *Bundle Label->Key Map:* `{json.dumps(c['label_to_key_map'])}`\n"
        f"• *JS API Routes:* `{', '.join(c['js_api_routes'][:12])}`"
    )


def handle_async_ccb_event(event: dict, slack_client):
    task = event.get("task")
    rurl = event.get("response_url") or ""

    if task == "diagnose":
        c = discover_checkpoint_contract(force=True)
        _save_ssm_ledger(_load_ssm_ledger())
        return {"ok": True, "web_url": CHECKPOINT_WEB_URL, "api_url": CHECKPOINT_API_URL, "contract": c}

    if task == "hydrate_dashboard":
        vid = event.get("view_id") or ""
        ch = event.get("channel_id") or ""
        fmode = event.get("filter_mode") or "all"
        if vid:
            slack_client.views_update(view_id=vid, view=_build_portal_dashboard_modal(ch, filter_mode=fmode))
        return {"ok": True, "hydrated": vid}

    if task == "probe":
        report = probe_checkpoint_api()
        chans = ", ".join(f"{lbl}: `{cid}`" for lbl, cid in _target_channels())
        txt = (
            f"🔎 *Checkpoint Live Contract & Connectivity Probe*\n"
            f"• *Acting Account:* `{CHECKPOINT_ACTING_USER}` · *Bearer Token:* `{'Loaded' if CHECKPOINT_BOT_TOKEN else 'MISSING'}`\n"
            f"• *T-30m Channels:* {chans}\n"
            f"{report}"
        )
        if rurl and rurl.startswith("https://hooks.slack.com"):
            _HTTP.post(rurl, json={"response_type": "ephemeral", "replace_original": True, "text": txt}, timeout=5)
        return {"ok": True, "report": txt}

    if task == "test_notify":
        uid = event.get("user_id") or ""
        sample = {
            "id": "CCB-TEST",
            "title": "Approved CCB — 30-Minute Notification Verification",
            "status": "APPROVED",
            "is_approved": True,
            "service": "pos-webservice (POS)",
            "env": "Preprod",
            "dept": "POS",
            "owner": _user_email(slack_client, uid) or CHECKPOINT_ACTING_USER,
            "approver": CHECKPOINT_ACTING_USER,
            "impact": "Low Risk — Zero Downtime Verification",
            "rollback": "Revert to previous stable release tag",
            "ref_link": f"{JIRA_BASE_URL}/browse/SERVER-38908",
            "start_str": (datetime.now(IST) + timedelta(minutes=30)).strftime("%d %b %Y, %I:%M %p IST"),
            "end_str": (datetime.now(IST) + timedelta(minutes=90)).strftime("%I:%M %p IST"),
            "web_url": f"{CHECKPOINT_WEB_URL}/ccb",
        }
        delivered, errs = broadcast_ccb_to_three_channels(slack_client, sample, mins_left=30, prefix_title="[TEST] ")
        txt = (
            f"📣 *T-30m Change-Management Alert Test Complete*\n"
            f"• *Delivered to:* {', '.join(delivered) or 'None'}\n"
            + (f"• *Errors:* {', '.join(errs)}" if errs else "• *Errors:* None (all 3 channels verified!)")
        )
        if rurl and rurl.startswith("https://hooks.slack.com"):
            _HTTP.post(rurl, json={"response_type": "ephemeral", "replace_original": True, "text": txt}, timeout=5)
        return {"ok": True, "delivered": delivered, "errors": errs}

    if task == "create_ccb":
        uid = event.get("uid") or ""
        origin_ch = event.get("origin_ch") or ""
        req_email = event.get("req_email") or _user_email(slack_client, uid)
        form = event.get("form") or {}
        try:
            ccb, _, remote_note, sent_payload = create_checkpoint_ccb(form, req_email)
            confirm = (
                f"🛡️ *Checkpoint CCB Created Live via Jarvis* (`{ccb['id']}`)\n"
                f"• *Sync Status:* 🟢 *Posted Live to Checkpoint* (`{remote_note}`)\n"
                f"• *Title:* *{ccb['title']}*  ·  *Status:* `{ccb['status']}`  ·  *Template:* `{sent_payload['template']}`\n"
                f"• *Systems / Team:* `{ccb['service']}`  ·  *Env:* `{ccb['env']}`  ·  *Risk:* `{sent_payload['risk']}`\n"
                f"• *Window:* `{sent_payload['windowAt']}` → `{sent_payload['windowEndAt']}`\n"
                f"• *System Owner:* `{sent_payload['systemOwner']}`  ·  *Approvers:* `{', '.join(sent_payload['service'][0]['approvers'])}`\n"
                f"• *Jira:* {sent_payload['data']['jira']}  ·  <{ccb['web_url']}|Open Checkpoint CCB>\n"
                f"_T-30m alert armed for DataOps (`{CCB_CHANNEL_DATAOPS}`), DevOps (`{CCB_CHANNEL_DEVOPS}`) & Tech Uptime (`{CCB_CHANNEL_TECH_UPTIME}`) once approved._"
            )
            _deliver_msg(slack_client, origin_ch, rurl, uid, confirm)
            return {"ok": True, "ccb_id": ccb["id"], "web_url": ccb["web_url"]}
        except Exception as e:
            log.exception("CCB creation failed")
            _deliver_msg(slack_client, origin_ch, rurl, uid, f":warning: *Checkpoint CCB Submission Error:* {e}")
            return {"ok": False, "error": str(e)}

    return {"ok": False, "unknown_task": task}


def _deliver_msg(client, channel_id: str, rurl: str, actor_uid: str, text: str):
    if channel_id and channel_id != "dm" and not channel_id.startswith("D"):
        try:
            client.chat_postMessage(channel=channel_id, text=text)
            return
        except Exception:
            pass
    if rurl and rurl.startswith("https://hooks.slack.com"):
        try:
            r = _HTTP.post(rurl, json={"response_type": "ephemeral", "replace_original": False, "text": text}, timeout=3)
            if r.status_code == 200:
                return
        except Exception:
            pass
    if actor_uid:
        try:
            dm_id = ((client.conversations_open(users=actor_uid).get("channel") or {}).get("id")) or ""
            if dm_id:
                client.chat_postMessage(channel=dm_id, text=text)
        except Exception as e:
            log.warning("CCB DM fallback note: %s", e)


def _user_email(client, uid: str) -> str:
    if not uid:
        return ""
    try:
        u = (client.users_info(user=uid) or {}).get("user") or {}
        em = ((u.get("profile") or {}).get("email") or "").strip().lower()
        if "@" in em:
            return em
        uname = (u.get("name") or "").strip().lower()
        if uname:
            return f"{uname}@lenskart.com"
    except Exception:
        pass
    return ""


def _encode_meta(ch: str, rurl: str) -> str:
    return json.dumps({"ch": ch or "", "rurl": rurl or ""})[:2900]


def _decode_meta(raw: str):
    if raw and raw.strip().startswith("{"):
        try:
            obj = json.loads(raw)
            return obj.get("ch") or "", obj.get("rurl") or ""
        except Exception:
            pass
    return raw or "", ""


def _build_instant_shell_modal(meta_str: str):
    return {
        "type": "modal",
        "callback_id": "ccb_portal_dashboard_modal",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "Checkpoint CCB"},
        "close": {"type": "plain_text", "text": "Close"},
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*🛡️ Lenskart Checkpoint CCB Console*\n"
                        f"Acting as `{CHECKPOINT_ACTING_USER}` · <{CHECKPOINT_WEB_URL}/ccb|Open Checkpoint CCB>\n"
                        f"⏳ _Syncing live CCBs from `{CHECKPOINT_API_URL}/ccbs`…_"
                    ),
                },
                "accessory": {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "+ Raise New CCB"},
                    "action_id": "ccb_open_create_btn",
                    "value": meta_str,
                },
            }
        ],
    }


def _build_portal_dashboard_modal(meta_str: str, filter_mode="all"):
    ccbs, sync_state, api_note = list_checkpoint_ccbs(limit=12)
    if filter_mode == "approved":
        filtered = [c for c in ccbs if c["is_approved"]]
    elif filter_mode == "pending":
        filtered = [c for c in ccbs if not c["is_approved"] and not c["is_done"]]
    else:
        filtered = [c for c in ccbs if not c["is_done"]]

    conn_lbl = f"🟢 Live Sync (`{len(ccbs)}` CCBs)" if sync_state == "live_checkpoint" else f"🟡 Offline (`{api_note[:50]}`)"
    blocks = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*🛡️ Lenskart Checkpoint CCB Console*\n"
                    f"Acting as `{CHECKPOINT_ACTING_USER}` · {conn_lbl}\n"
                    f"<{CHECKPOINT_WEB_URL}/ccb|Open Checkpoint CCB> · _T-30m Alerts → Tech Uptime, DevOps, DataOps_"
                ),
            },
            "accessory": {
                "type": "button",
                "style": "primary",
                "text": {"type": "plain_text", "text": "+ Raise New CCB"},
                "action_id": "ccb_open_create_btn",
                "value": meta_str,
            },
        },
        {
            "type": "actions",
            "elements": [
                {"type": "button", "text": {"type": "plain_text", "text": "All CCBs"}, "action_id": "ccb_filter_all", "value": meta_str},
                {"type": "button", "text": {"type": "plain_text", "text": "⏳ Awaiting"}, "action_id": "ccb_filter_pending", "value": meta_str},
                {"type": "button", "text": {"type": "plain_text", "text": "✅ Approved"}, "action_id": "ccb_filter_approved", "value": meta_str},
            ],
        },
        {"type": "divider"},
    ]

    if not filtered:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": "_No matching CCBs in this filter. Click **+ Raise New CCB** above to post directly to Checkpoint._"},
        })
    else:
        for c in filtered[:8]:
            badge = "✅" if c["is_approved"] else ("🟢" if c["is_active"] else "⏳")
            sec = {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"{badge} *<{c['web_url']}|{c['id']} · {c['title']}>* (`{c['status']}`)\n"
                        f"`{c['service']}` (`{c['env']}`) · 🕒 `{c['start_str']}` · 👤 `{c['owner']}`"
                    ),
                },
            }
            if not c["is_approved"]:
                sec["accessory"] = {
                    "type": "button",
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Approve"},
                    "action_id": "ccb_approve_item_btn",
                    "value": json.dumps({"id": c["id"], "meta": meta_str})[:1900],
                }
            blocks.append(sec)

    return {
        "type": "modal",
        "callback_id": "ccb_portal_dashboard_modal",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "Checkpoint CCB"},
        "close": {"type": "plain_text", "text": "Close"},
        "blocks": blocks[:48],
    }


def _build_create_ccb_modal(meta_str: str, default_owner_email="", default_start_ist=""):
    if not default_start_ist:
        default_start_ist = (datetime.now(IST) + timedelta(minutes=35)).strftime("%Y-%m-%d %H:%M")
    owner_prefill = default_owner_email if "@" in (default_owner_email or "") else CHECKPOINT_ACTING_USER

    return {
        "type": "modal",
        "callback_id": "ccb_create_submit_modal",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "Raise Checkpoint CCB"},
        "submit": {"type": "plain_text", "text": "Post to Checkpoint"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": "ccb_title_blk",
                "label": {"type": "plain_text", "text": "Change Title"},
                "element": {"type": "plain_text_input", "action_id": "title_in", "placeholder": {"type": "plain_text", "text": "e.g. POS Checkout Release v2.14"}},
            },
            {
                "type": "input",
                "block_id": "ccb_env_risk_blk",
                "label": {"type": "plain_text", "text": "Environment & Risk Level"},
                "element": {
                    "type": "static_select",
                    "action_id": "env_risk_sel",
                    "initial_option": {"text": {"type": "plain_text", "text": "Preprod · Low Risk"}, "value": "Preprod|Low"},
                    "options": [
                        {"text": {"type": "plain_text", "text": "Preprod · Low Risk"}, "value": "Preprod|Low"},
                        {"text": {"type": "plain_text", "text": "Preprod · Medium Risk"}, "value": "Preprod|Medium"},
                        {"text": {"type": "plain_text", "text": "Preprod · High Risk"}, "value": "Preprod|High"},
                        {"text": {"type": "plain_text", "text": "Staging · Medium Risk"}, "value": "Staging|Medium"},
                        {"text": {"type": "plain_text", "text": "Production · Low Risk"}, "value": "Production|Low"},
                        {"text": {"type": "plain_text", "text": "Production · Medium Risk"}, "value": "Production|Medium"},
                        {"text": {"type": "plain_text", "text": "Production · High Risk"}, "value": "Production|High"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "ccb_bu_test_blk",
                "label": {"type": "plain_text", "text": "Business Unit & Tested Status"},
                "element": {
                    "type": "static_select",
                    "action_id": "bu_test_sel",
                    "initial_option": {"text": {"type": "plain_text", "text": "Lenskart India · Tested: Yes"}, "value": "general|Lenskart India|Yes"},
                    "options": [
                        {"text": {"type": "plain_text", "text": "Lenskart India · Tested: Yes"}, "value": "general|Lenskart India|Yes"},
                        {"text": {"type": "plain_text", "text": "Lenskart India · Tested: No"}, "value": "general|Lenskart India|No"},
                        {"text": {"type": "plain_text", "text": "Lenskart International · Tested: Yes"}, "value": "general|Lenskart International|Yes"},
                        {"text": {"type": "plain_text", "text": "Owndays · Tested: Yes"}, "value": "general|Owndays|Yes"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "ccb_owner_blk",
                "label": {"type": "plain_text", "text": "System Owner Email (systemOwner)"},
                "element": {"type": "plain_text_input", "action_id": "owner_in", "initial_value": owner_prefill},
            },
            {
                "type": "input",
                "block_id": "ccb_team_blk",
                "label": {"type": "plain_text", "text": "Service Team (e.g. POS, JUNO, NEXS, SCM, DevOps, DataOps)"},
                "element": {"type": "plain_text_input", "action_id": "team_in", "initial_value": "JUNO"},
            },
            {
                "type": "input",
                "block_id": "ccb_approver_blk",
                "label": {"type": "plain_text", "text": "Service Approver Email(s) (@lenskart.com)"},
                "element": {"type": "plain_text_input", "action_id": "approver_in", "initial_value": owner_prefill},
            },
            {
                "type": "input",
                "block_id": "ccb_start_blk",
                "label": {"type": "plain_text", "text": "Window Start (IST: YYYY-MM-DD HH:MM)"},
                "element": {"type": "plain_text_input", "action_id": "start_in", "initial_value": default_start_ist},
            },
            {
                "type": "input",
                "block_id": "ccb_dur_blk",
                "label": {"type": "plain_text", "text": "Window Duration"},
                "element": {
                    "type": "static_select",
                    "action_id": "dur_sel",
                    "initial_option": {"text": {"type": "plain_text", "text": "60 minutes"}, "value": "60"},
                    "options": [
                        {"text": {"type": "plain_text", "text": "30 minutes"}, "value": "30"},
                        {"text": {"type": "plain_text", "text": "60 minutes"}, "value": "60"},
                        {"text": {"type": "plain_text", "text": "120 minutes"}, "value": "120"},
                        {"text": {"type": "plain_text", "text": "240 minutes"}, "value": "240"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "ccb_sys_blk",
                "label": {"type": "plain_text", "text": "Affected Systems"},
                "element": {"type": "plain_text_input", "action_id": "sys_in", "placeholder": {"type": "plain_text", "text": "e.g. pos-webservice, juno-carina"}},
            },
            {
                "type": "input",
                "block_id": "ccb_desc_blk",
                "label": {"type": "plain_text", "text": "Description (Required by Checkpoint)"},
                "element": {"type": "plain_text_input", "action_id": "desc_in", "multiline": True, "placeholder": {"type": "plain_text", "text": "Detailed change description and customer impact note."}},
            },
            {
                "type": "input",
                "block_id": "ccb_rb_blk",
                "label": {"type": "plain_text", "text": "Rollback Plan"},
                "element": {"type": "plain_text_input", "action_id": "rb_in", "multiline": True, "placeholder": {"type": "plain_text", "text": "Revert Helm chart / redeploy previous stable tag."}},
            },
            {
                "type": "input",
                "block_id": "ccb_jira_blk",
                "label": {"type": "plain_text", "text": "Jira Ticket ID or URL (Valyoo Jira)"},
                "element": {"type": "plain_text_input", "action_id": "jira_in", "placeholder": {"type": "plain_text", "text": "e.g. SERVER-38908"}},
            },
            {
                "type": "input",
                "block_id": "ccb_people_blk",
                "optional": True,
                "label": {"type": "plain_text", "text": "Department Signoffs (Optional — 1 email per team)"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "people_in",
                    "placeholder": {"type": "plain_text", "text": "DevOps: devops@lenskart.com; QA: qa@lenskart.com; DataOps: dataops@lenskart.com"},
                },
            },
        ],
    }


def register(app):
    @app.action("ccb_noop_link")
    def _noop(ack):
        ack()

    @app.command("/ccb")
    def _cmd_ccb(ack, body, command, client, respond):
        ack()
        arg = (command.get("text") or "").strip().lower()
        ch = command.get("channel_id") or ""
        uid = command.get("user_id") or ""
        rurl = command.get("response_url") or ""
        trig = body.get("trigger_id") or ""
        meta_str = _encode_meta(ch, rurl)

        try:
            if arg in ("probe", "prove"):
                if rurl.startswith("https://hooks.slack.com"):
                    respond(response_type="ephemeral", text=f"⏳ Probing `{CHECKPOINT_API_URL}` live contract as `{CHECKPOINT_ACTING_USER}`…")
                    _dispatch_async({"task": "probe", "response_url": rurl, "user_id": uid}, slack_client=client)
                return

            if arg in ("test-notify", "test"):
                if rurl.startswith("https://hooks.slack.com"):
                    respond(response_type="ephemeral", text="⏳ Sending T-30m Change-Management test broadcast to Tech Uptime, DevOps & DataOps…")
                _dispatch_async({"task": "test_notify", "response_url": rurl if rurl.startswith("https://hooks.slack.com") else "", "user_id": uid}, slack_client=client)
                return

            if not trig or trig == "CLI_SYNTHETIC_TEST":
                return

            if arg in ("new", "create", "raise"):
                owner_em = _user_email(client, uid)
                client.views_open(trigger_id=trig, view=_build_create_ccb_modal(meta_str, default_owner_email=owner_em))
                return

            opened = client.views_open(trigger_id=trig, view=_build_instant_shell_modal(meta_str))
            vid = ((opened.get("view") or {}).get("id")) or ""
            if vid:
                _dispatch_async({"task": "hydrate_dashboard", "view_id": vid, "channel_id": meta_str, "filter_mode": "all"}, slack_client=client)
        except Exception as e:
            log.exception("/ccb command error")
            if rurl.startswith("https://hooks.slack.com"):
                respond(text=f":warning: `/ccb` error: `{e}`", response_type="ephemeral")

    @app.action("ccb_open_create_btn")
    def _btn_open_create(ack, body, client):
        ack()
        uid = ((body.get("user") or {}).get("id")) or ""
        meta_str = ((body.get("actions") or [{}])[0]).get("value") or ""
        owner_em = _user_email(client, uid)
        client.views_push(trigger_id=body["trigger_id"], view=_build_create_ccb_modal(meta_str, default_owner_email=owner_em))

    for act_id, f_mode in (("ccb_filter_all", "all"), ("ccb_filter_pending", "pending"), ("ccb_filter_approved", "approved")):
        @app.action(act_id)
        def _btn_filter(ack, body, client, _mode=f_mode):
            ack()
            meta_str = ((body.get("actions") or [{}])[0]).get("value") or ""
            vid = ((body.get("view") or {}).get("id")) or ""
            if vid:
                _dispatch_async({"task": "hydrate_dashboard", "view_id": vid, "channel_id": meta_str, "filter_mode": _mode}, slack_client=client)

    @app.action("ccb_approve_item_btn")
    def _btn_approve_ccb(ack, body, client):
        ack()
        uid = ((body.get("user") or {}).get("id")) or ""
        raw_val = ((body.get("actions") or [{}])[0]).get("value") or "{}"
        parsed_val = json.loads(raw_val) if raw_val.startswith("{") else {"id": raw_val, "meta": ""}
        ccb_id = parsed_val.get("id", "")
        meta_str = parsed_val.get("meta") or parsed_val.get("ch") or ""
        origin_ch, rurl = _decode_meta(meta_str)

        if CCB_APPROVER_UIDS and uid not in CCB_APPROVER_UIDS:
            _deliver_msg(client, origin_ch, rurl, uid, f":lock: <@{uid}> is not in `CCB_APPROVER_UIDS` to approve CCBs.")
            return

        approver_email = _user_email(client, uid)
        synced_remote, approved_ccb, remote_note = approve_checkpoint_ccb(ccb_id, approver_email)

        vid = ((body.get("view") or {}).get("id")) or ""
        if vid:
            _dispatch_async({"task": "hydrate_dashboard", "view_id": vid, "channel_id": meta_str, "filter_mode": "approved" if synced_remote else "all"}, slack_client=client)

        if not synced_remote:
            _deliver_msg(client, origin_ch, rurl, uid, f"ℹ️ *Approval Note for `{ccb_id}`:* {remote_note}")
            return

        immediate_note = "⏰ _Jarvis will automatically notify Tech Uptime, DevOps & DataOps 30 minutes before start._"
        if approved_ccb and approved_ccb.get("start_dt"):
            mins_left = (approved_ccb["start_dt"] - datetime.now(IST)).total_seconds() / 60.0
            if 0.0 < mins_left <= 35.0:
                dedup_key = f"{approved_ccb['id']}:{approved_ccb['start_dt'].strftime('%Y%m%d%H%M')}"
                if dedup_key not in _load_notified_ids():
                    delivered, _ = broadcast_ccb_to_three_channels(client, approved_ccb, mins_left=max(1, round(mins_left)))
                    if delivered:
                        _mark_ccb_notified(dedup_key)
                        immediate_note = f"📣 _Window starts in ~{max(1, round(mins_left))}m — T-30m alert broadcasted immediately to {', '.join(delivered)}!_"

        _deliver_msg(client, origin_ch, rurl, uid, f"✅ *CCB `{ccb_id}` Approved Live in Checkpoint* by <@{uid}> (`{approver_email}` · `{remote_note}`).\n{immediate_note}")

    @app.view("ccb_create_submit_modal")
    def _submit_create_ccb(ack, body, view, client):
        vals = (view.get("state") or {}).get("values") or {}

        def _val_from_blocks(primary_bid, primary_aid, hints):
            if primary_bid in vals and primary_aid in (vals[primary_bid] or {}):
                obj = vals[primary_bid][primary_aid]
                if "selected_option" in obj and obj["selected_option"]:
                    return obj["selected_option"].get("value") or ""
                return obj.get("value") or ""
            for bid, acts in vals.items():
                for aid, obj in (acts or {}).items():
                    hay = f"{bid} {aid}".lower()
                    if any(h in hay for h in hints):
                        if "selected_option" in obj and obj["selected_option"]:
                            return obj["selected_option"].get("value") or ""
                        return obj.get("value") or ""
            return ""

        start_raw = _val_from_blocks("ccb_start_blk", "start_in", ("start", "window")).strip()
        owner_raw = _val_from_blocks("ccb_owner_blk", "owner_in", ("owner",)).strip()
        approver_raw = _val_from_blocks("ccb_approver_blk", "approver_in", ("approver",)).strip()

        errs = {}
        if not _parse_ist_datetime(start_raw) and "ccb_start_blk" in vals:
            errs["ccb_start_blk"] = "Use YYYY-MM-DD HH:MM in IST (e.g. 2026-12-28 18:00)."
        if not _extract_emails(owner_raw) and "ccb_owner_blk" in vals:
            errs["ccb_owner_blk"] = "Enter a valid @lenskart.com email address."
        if not _extract_emails(approver_raw) and "ccb_approver_blk" in vals:
            errs["ccb_approver_blk"] = "Enter at least one approver @lenskart.com email."
        if errs:
            ack(response_action="errors", errors=errs)
            return

        ack()

        uid = ((body.get("user") or {}).get("id")) or ""
        meta_str = view.get("private_metadata") or ""
        origin_ch, rurl = _decode_meta(meta_str)
        req_email = _user_email(client, uid)

        env_risk = _val_from_blocks("ccb_env_risk_blk", "env_risk_sel", ("env_risk", "env")) or "Preprod|Low"
        env_val, risk_val = (env_risk.split("|") + ["Low"])[:2]

        bu_test = _val_from_blocks("ccb_bu_test_blk", "bu_test_sel", ("bu_test", "bu")) or "general|Lenskart India|Yes"
        tmpl_val, bu_val, tested_val = (bu_test.split("|") + ["Lenskart India", "Yes"])[:3]

        desc_txt = _val_from_blocks("ccb_desc_blk", "desc_in", ("desc", "summary", "detail")).strip()

        form = {
            "template": tmpl_val,
            "title": _val_from_blocks("ccb_title_blk", "title_in", ("title",)).strip(),
            "environment": env_val,
            "risk": risk_val,
            "business_unit": bu_val,
            "tested": tested_val,
            "system_owner": owner_raw,
            "team": (_val_from_blocks("ccb_team_blk", "team_in", ("team",)) or "JUNO").strip(),
            "approvers": approver_raw,
            "start_time": start_raw,
            "duration_mins": _val_from_blocks("ccb_dur_blk", "dur_sel", ("dur",)) or "60",
            "systems": _val_from_blocks("ccb_sys_blk", "sys_in", ("sys", "svc")).strip(),
            "desc": desc_txt,
            "risk_note": desc_txt,
            "rollback": _val_from_blocks("ccb_rb_blk", "rb_in", ("rb", "roll")).strip(),
            "jira": _val_from_blocks("ccb_jira_blk", "jira_in", ("jira", "ref")).strip(),
            "people_raw": _val_from_blocks("ccb_people_blk", "people_in", ("people",)).strip(),
        }

        _dispatch_async(
            {
                "task": "create_ccb",
                "uid": uid,
                "origin_ch": origin_ch,
                "response_url": rurl,
                "req_email": req_email,
                "form": form,
            },
            slack_client=client,
        )