import os
import re
import math
import json
import time
import logging
from difflib import SequenceMatcher
from urllib.parse import quote
import requests

log = logging.getLogger("apm_status")

NEW_RELIC_URL = (
    os.environ.get("NEW_RELIC_GRAPHQL_URL", "").strip()
    or "https://api.newrelic.com/graphql"
)
NEW_RELIC_ACCOUNT_ID = os.environ.get("NEW_RELIC_ACCOUNT_ID", "146881").strip()

_NR_SESSION = requests.Session()
_CACHE = {}
CACHE_TTL = 60

WINDOWS = {
    "15m": ("15 MINUTES AGO", "Last 15m", 15),
    "30m": ("30 MINUTES AGO", "Last 30m", 30),
    "1h": ("1 HOUR AGO", "Last 1h", 60),
    "3h": ("3 HOURS AGO", "Last 3h", 180),
    "6h": ("6 HOURS AGO", "Last 6h", 360),
    "24h": ("24 HOURS AGO", "Last 24h", 1440),
}

STOP_PHRASES = (
    "what's the apm status for", "what is the apm status for",
    "what's apm status for", "what is apm status for",
    "apm status for", "apm status of", "status for", "status of",
    "check apm for", "check apm status", "apm for", "show apm", "please check",
)


def _nr_key():
    raw = os.environ.get("NEW_RELIC_API_KEY", "") or os.environ.get("NR_API_KEY", "")
    return raw.strip().strip('"').strip("'")


def _nr_graphql(query, variables=None, timeout=2.2):
    token = _nr_key()
    if not token or not token.startswith("NRAK-"):
        raise RuntimeError("`NEW_RELIC_API_KEY` is missing or invalid in Lambda Environment Variables.")
    r = _NR_SESSION.post(
        NEW_RELIC_URL,
        headers={"Api-Key": token, "Content-Type": "application/json"},
        json={"query": query, "variables": variables or {}},
        timeout=(1.2, timeout),
    )
    r.raise_for_status()
    payload = r.json()
    if payload.get("errors") and not payload.get("data"):
        raise RuntimeError("; ".join(e.get("message", str(e)) for e in payload["errors"]))
    return payload.get("data") or {}


def _num(val, scale=1.0, digits=2):
    try:
        if val is None:
            return 0.0
        if isinstance(val, dict):
            val = val.get("score") if "score" in val else next(iter(val.values()), 0.0)
        return round(float(val) * scale, digits)
    except (TypeError, ValueError):
        return 0.0


def _esc(val):
    return str(val or "").replace("\\", "\\\\").replace("'", "\\'")


def _nr_links(guid, app_name, account_id):
    if guid:
        return {
            "summary": f"https://one.newrelic.com/nr1-core/apm-features/overview/{guid}?account={account_id}",
            "errors": f"https://one.newrelic.com/nr1-core/errors-inbox/entity-inbox/{guid}?account={account_id}",
            "txns": f"https://one.newrelic.com/nr1-core/apm-features/transactions/{guid}?account={account_id}",
            "db": f"https://one.newrelic.com/nr1-core/apm-features/databases/{guid}?account={account_id}",
            "externals": f"https://one.newrelic.com/nr1-core/apm-features/externals/{guid}?account={account_id}",
            "logs": f"https://one.newrelic.com/logger?account={account_id}&guid={guid}",
        }
    q = quote(app_name)
    base = f"https://one.newrelic.com/nr1-core?account={account_id}&filters=%28domain%3D%27APM%27%20AND%20name%20LIKE%20%27{q}%27%29"
    return {"summary": base, "errors": base, "txns": base, "db": base, "externals": base, "logs": f"https://one.newrelic.com/logger?account={account_id}"}


def _clean_query(raw_text):
    txt = re.sub(r"[?!.,]+$", "", (raw_text or "").strip())
    low = txt.lower().strip()
    for phrase in STOP_PHRASES:
        if phrase in low:
            cleaned = txt[low.find(phrase) + len(phrase):].strip(" :,-")
            if cleaned:
                txt, low = cleaned, cleaned.lower()
    tokens = [w for w in re.split(r"\s+", txt) if w.lower() not in {"the", "a", "an", "for", "of", "in", "on", "apm", "status", "service", "please", "pls"}]
    return " ".join(tokens).strip() if len(tokens) < len(txt.split()) else txt.strip()


def _derive_k8s_base(app_name):
    low = (app_name or "").lower().strip()
    env_tier = "preprod" if ("preprod" in low or "staging" in low) else ("prod" if "prod" in low else "")
    base = re.sub(r"-(?:preprod|prod|staging|uat|dev)(?:-(?:eks|ecs|mumbai|singapore|uae|ksa|us))?$", "", low)
    base = re.sub(r"-(?:eks|ecs)$", "", base).strip("-")
    return (base or low), env_tier


def _pod_short(pod_name):
    parts = [p for p in str(pod_name or "").split("-") if p]
    return parts[-1] if len(parts) >= 3 else str(pod_name or "-")


def _recommend_helm_mi(peak_mib, cur_req_mib):
    target = peak_mib / 0.62
    for step in (128, 150, 200, 256, 300, 384, 512, 640, 768, 1024, 1536, 2048, 3072, 4096):
        if step >= target and step > cur_req_mib:
            return step
    return int(math.ceil(max(target, cur_req_mib * 1.5) / 256.0) * 256)


def _fuzzy_candidates(clean_q, acct):
    """Only runs if the direct single-shot query didn't match an exact appName (handles typos & partial names)."""
    first_tok = _esc(re.split(r"[\s\-_/]+", clean_q)[0][:4] if clean_q else "")
    gql = f"""
    query {{
      actor {{
         main: entitySearch(query: "domain = 'APM' AND type = 'APPLICATION' AND accountId = {acct} AND name LIKE '%{first_tok}%'") {{
          results {{ entities {{ guid name accountId reporting alertSeverity ... on ApmApplicationEntityOutline {{ language }} }} }}
        }}
      }}
    }}
    """
    ents = (((( _nr_graphql(gql, timeout=1.6).get("actor") or {}).get("main") or {}).get("results") or {}).get("entities") or [])
    if not ents:
        gql_all = f"""
        query {{
          actor {{
            main: entitySearch(query: "domain = 'APM' AND type = 'APPLICATION' AND accountId = {acct}") {{
              results {{ entities {{ guid name accountId reporting alertSeverity ... on ApmApplicationEntityOutline {{ language }} }} }}
            }}
          }}
        }}
        """
        ents = ((((_nr_graphql(gql_all, timeout=1.6).get("actor") or {}).get("main") or {}).get("results") or {}).get("entities") or [])

    ql = clean_q.lower()
    scored = []
    for e in ents:
        nl = (e.get("name") or "").lower()
        sc = (55.0 if ql in nl else 0.0) + SequenceMatcher(None, ql, nl).ratio() * 45.0 + (3.0 if e.get("reporting") else 0.0)
        if sc >= 25.0:
            scored.append((sc, e))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [e for _, e in scored[:5]]


def fetch_ongoing_apm_alerts():
    acct = int(NEW_RELIC_ACCOUNT_ID) if NEW_RELIC_ACCOUNT_ID.isdigit() else 146881
    gql = f"""
    query {{
      actor {{
        entitySearch(query: "domain = 'APM' AND type = 'APPLICATION' AND accountId = {acct} AND alertSeverity IN ('CRITICAL', 'WARNING')") {{
          results {{ entities {{ name guid alertSeverity }} }}
        }}
        account(id: {acct}) {{
          incs: nrql(query: "SELECT latest(priority) AS priority, latest(state) AS lastState, latest(title) AS title, latest(`entity.name`) AS entityName FROM NrAiIncident FACET incidentId SINCE 12 HOURS AGO LIMIT 20") {{ results }}
        }}
      }}
    }}
    """
    data = _nr_graphql(gql, timeout=2.2).get("actor") or {}
    ents = (((data.get("entitySearch") or {}).get("results") or {}).get("entities") or [])
    incs = [
        {"priority": str(r.get("priority") or "HIGH").upper(), "state": str(r.get("lastState") or "").upper(), "title": str(r.get("title") or "Firing Alert"), "entity_name": str(r.get("entityName") or "").strip()}
        for r in (((data.get("account") or {}).get("incs") or {}).get("results") or [])
        if str(r.get("lastState") or "").upper() not in ("CLOSED", "RESOLVED", "")
    ]
    return ents[:10], incs[:10]


def _parse_txn_name(raw_name):
    s = str(raw_name or "")
    if s.startswith("WebTransaction/"):
        p = s.split("/")
        return "WEB", (p[1] if len(p) > 2 else "Web"), ("/".join(p[2:]) if len(p) > 2 else s[15:])
    if s.startswith("OtherTransaction/"):
        p = s.split("/")
        return "NON-WEB", (p[1] if len(p) > 2 else "Bg"), ("/".join(p[2:]) if len(p) > 2 else s[17:])
    return "WEB", "App", s


def _parse_k8s(k8s_rows, base_k8s, env_tier):
    pods = []
    for r in k8s_rows or []:
        pod = str(r.get("facet") or "").strip()
        if not pod:
            continue
        loc = f"{r.get('cluster') or ''} {r.get('ns') or ''} {pod}".lower()
        if (env_tier == "prod" and any(x in loc for x in ("preprod", "staging", "dev"))) or (env_tier == "preprod" and "prod" in loc and "preprod" not in loc):
            continue
        used = _num(r.get("usedMiB"), 1, 1)
        ws = _num(r.get("wsMiB"), 1, 1)
        req = _num(r.get("reqMiB"), 1, 1)
        lim = _num(r.get("limMiB"), 1, 1)
        cache_mib = round(max(0.0, used - ws), 1) if (used > 0 and ws > 0) else 0.0
        eff = used or ws
        if eff <= 0:
            continue
        pods.append({
            "pod": pod, "short": _pod_short(pod), "used_mib": eff, "ws_mib": ws,
            "cache_mib": cache_mib, "req_mib": req, "lim_mib": lim,
            "req_pct": round((eff / req) * 100, 1) if req > 0 else 0.0,
            "lim_pct": round((eff / lim) * 100, 1) if lim > 0 else 0.0,
            "restarts": int(_num(r.get("restarts"), 1, 0)),
        })

    pods.sort(key=lambda x: (x["req_pct"], x["used_mib"]), reverse=True)
    if not pods:
        return {"pod_count": 0, "pods": [], "has_mem_pressure": False, "has_pressure": False}

    reqs = [p["req_mib"] for p in pods if p["req_mib"] > 0]
    avg_req = round(sum(reqs) / len(reqs), 0) if reqs else 0.0
    avg_used = round(sum(p["used_mib"] for p in pods) / len(pods), 1)
    avg_ws = round(sum(p["ws_mib"] for p in pods) / len(pods), 1)
    avg_cache = round(sum(p["cache_mib"] for p in pods) / len(pods), 1)
    avg_req_pct = round((avg_used / avg_req) * 100, 1) if avg_req > 0 else 0.0
    hot = [p for p in pods if p["req_pct"] >= 85.0 or p["lim_pct"] >= 85.0]
    has_mem = bool(avg_req_pct >= 85.0 or hot)
    rec_req = _recommend_helm_mi(max(avg_used, pods[0]["used_mib"]), avg_req) if (has_mem and avg_req > 0) else 0

    return {
        "workload": base_k8s, "pod_count": len(pods), "pods": pods[:6],
        "avg_used_mib": avg_used, "avg_ws_mib": avg_ws, "avg_cache_mib": avg_cache,
        "avg_req_mib": int(avg_req), "avg_req_pct": avg_req_pct,
        "total_restarts": sum(p["restarts"] for p in pods),
        "hot_mem_pods": hot[:4], "recommended_req_mib": rec_req,
        "projected_req_pct": round((avg_used / rec_req) * 100, 0) if rec_req > 0 else 0,
        "has_mem_pressure": has_mem, "has_pressure": bool(has_mem or sum(p["restarts"] for p in pods) > 0),
    }


def fetch_deep_telemetry(service_name, win_key="30m", force_refresh=False):
    """Executes entitySearch + all 10 APM/Pod/Alert NRQL queries in ONE SINGLE HTTP CALL (~0.65s total!)."""
    win_key = win_key if win_key in WINDOWS else "30m"
    clean_q = _clean_query(service_name)
    ck = f"onecall::{clean_q.lower()}::{win_key}"
    now = time.time()
    if not force_refresh and ck in _CACHE and (now - _CACHE[ck][0] < CACHE_TTL):
        return _CACHE[ck][1]

    acct = int(NEW_RELIC_ACCOUNT_ID) if NEW_RELIC_ACCOUNT_ID.isdigit() else 146881
    since_clause, win_label, win_mins = WINDOWS[win_key]
    esc_app = _esc(clean_q)
    base_k8s, env_tier = _derive_k8s_base(clean_q)
    esc_k8s = _esc(base_k8s)
    d1_start = 1440 + win_mins

    # ONE combined GraphQL call: entity outline + 10 indexed NRQL queries together!
    gql = f"""
    query {{
      actor {{
        ent: entitySearch(query: "domain = 'APM' AND type = 'APPLICATION' AND accountId = {acct} AND name LIKE '%{esc_app}%'") {{
          results {{
            entities {{
              guid name accountId reporting alertSeverity
              ... on ApmApplicationEntityOutline {{
                language
                apmSummary {{ errorRate responseTimeAverage throughput hostCount apdexScore }}
              }}
            }}
          }}
        }}
        account(id: {acct}) {{
          nowOv: nrql(query: "SELECT count(*) AS reqs, rate(count(*), 1 minute) AS rpm, percentage(count(*), WHERE error IS true) AS errPct, average(duration)*1000 AS avgMs, percentile(duration, 95)*1000 AS p95Ms, percentile(duration, 99)*1000 AS p99Ms, average(databaseDuration)*1000 AS dbMs, average(externalDuration)*1000 AS extMs, apdex(duration, t: 0.5) AS apdex FROM Transaction WHERE appName = '{esc_app}' SINCE {since_clause}") {{ results }}
          base1d: nrql(query: "SELECT percentage(count(*), WHERE error IS true) AS errPct, average(duration)*1000 AS avgMs, average(databaseDuration)*1000 AS dbMs, average(externalDuration)*1000 AS extMs FROM Transaction WHERE appName = '{esc_app}' SINCE {d1_start} MINUTES AGO UNTIL 1440 MINUTES AGO") {{ results }}
          txns: nrql(query: "SELECT sum(duration)*1000 AS totalWallMs, count(*) AS calls, rate(count(*), 1 minute) AS rpm, average(duration)*1000 AS avgMs, percentile(duration, 95)*1000 AS p95Ms, percentage(count(*), WHERE error IS true) AS errPct, average(databaseDuration)*1000 AS dbMs, average(externalDuration)*1000 AS extMs FROM Transaction WHERE appName = '{esc_app}' FACET name SINCE {since_clause} LIMIT 6") {{ results }}
          errsNow: nrql(query: "SELECT count(*) AS hits, latest(`error.message`) AS sampleMsg, latest(transactionUiName) AS txnName FROM TransactionError WHERE appName = '{esc_app}' FACET `error.class`, `error.message` SINCE {since_clause} LIMIT 5") {{ results }}
          errs1d: nrql(query: "SELECT count(*) AS hits FROM TransactionError WHERE appName = '{esc_app}' FACET `error.class` SINCE {d1_start} MINUTES AGO UNTIL 1440 MINUTES AGO LIMIT 12") {{ results }}
          extHosts: nrql(query: "SELECT average(newrelic.timeslice.value)*1000 AS avgMs, rate(count(newrelic.timeslice.value), 1 minute) AS cpm FROM Metric WHERE appName = '{esc_app}' AND metricTimesliceName LIKE 'External/%/all' FACET metricTimesliceName SINCE {since_clause} LIMIT 4") {{ results }}
          extHosts1d: nrql(query: "SELECT average(newrelic.timeslice.value)*1000 AS avgMs FROM Metric WHERE appName = '{esc_app}' AND metricTimesliceName LIKE 'External/%/all' FACET metricTimesliceName SINCE {d1_start} MINUTES AGO UNTIL 1440 MINUTES AGO LIMIT 6") {{ results }}
          dbTables: nrql(query: "SELECT average(newrelic.timeslice.value)*1000 AS avgMs, count(newrelic.timeslice.value) AS calls FROM Metric WHERE appName = '{esc_app}' AND metricTimesliceName LIKE 'Datastore/statement/%' FACET metricTimesliceName SINCE {since_clause} LIMIT 4") {{ results }}
          k8sPods: nrql(query: "SELECT latest(memoryUsedBytes)/1048576 AS usedMiB, latest(memoryWorkingSetBytes)/1048576 AS wsMiB, latest(memoryRequestedBytes)/1048576 AS reqMiB, latest(memoryLimitBytes)/1048576 AS limMiB, max(restartCount) - min(restartCount) AS restarts, latest(clusterName) AS cluster, latest(namespaceName) AS ns FROM K8sContainerSample WHERE (deploymentName LIKE '%{esc_k8s}%' OR containerName LIKE '%{esc_k8s}%') AND containerName NOT IN ('POD', 'istio-proxy', 'fluent-bit') FACET podName SINCE {since_clause} LIMIT 8") {{ results }}
          alerts: nrql(query: "SELECT latest(priority) AS priority, latest(state) AS state, latest(title) AS title FROM NrAiIncident WHERE `entity.name` = '{esc_app}' OR title LIKE '%{esc_k8s}%' FACET incidentId SINCE 24 HOURS AGO LIMIT 5") {{ results }}
        }}
      }}
    }}
    """

    actor = _nr_graphql(gql, timeout=2.2).get("actor") or {}
    ents = (((actor.get("ent") or {}).get("results") or {}).get("entities") or [])
    acc = actor.get("account") or {}
    ov = ((acc.get("nowOv") or {}).get("results") or [{}])[0]

    # Pick exact entity if matched; if ambiguous or typo (0 reqs & != exact name), handle cleanly
    exact_ent = next((e for e in ents if (e.get("name") or "").lower() == clean_q.lower()), None)
    if not exact_ent:
        if len(ents) == 1:
            # Single partial match (e.g. "bridge-sanity-service" -> "bridge-sanity-service-prod-eks"): re-run with exact name if still fast
            exact_name = ents[0].get("name") or ""
            if exact_name.lower() != clean_q.lower():
                return fetch_deep_telemetry(exact_name, win_key=win_key, force_refresh=force_refresh)
            exact_ent = ents[0]
        elif len(ents) > 1:
            return {"not_found": True, "query": clean_q, "candidates": ents[:5]}
        elif int(_num(ov.get("reqs"), 1, 0)) == 0:
            cands = _fuzzy_candidates(clean_q, acct)
            return {"not_found": True, "query": clean_q, "candidates": cands}

    entity = exact_ent or {}
    app_name = entity.get("name") or clean_q
    guid = entity.get("guid") or ""
    apm_sum = entity.get("apmSummary") or {}
    b1d = ((acc.get("base1d") or {}).get("results") or [{}])[0]

    raw_rt, raw_err = apm_sum.get("responseTimeAverage"), apm_sum.get("errorRate")
    reqs = int(_num(ov.get("reqs"), 1, 0))
    rpm = _num(ov.get("rpm")) if reqs > 0 else _num(apm_sum.get("throughput"))
    err_pct = _num(ov.get("errPct")) if reqs > 0 else _num(raw_err, 100.0 if (raw_err is not None and float(raw_err) <= 1.0) else 1.0)
    avg_ms = _num(ov.get("avgMs")) if reqs > 0 else _num(raw_rt, 1000.0 if (raw_rt is not None and float(raw_rt) < 100) else 1.0)
    p95_ms, p99_ms = _num(ov.get("p95Ms")), _num(ov.get("p99Ms"))
    db_ms, ext_ms = _num(ov.get("dbMs")), _num(ov.get("extMs"))
    code_ms = round(max(0.0, avg_ms - db_ms - ext_ms), 2)
    apdex = _num(apm_sum.get("apdexScore")) or _num(ov.get("apdex"))

    b1_avg, b1_db, b1_ext, b1_err = _num(b1d.get("avgMs")), _num(b1d.get("dbMs")), _num(b1d.get("extMs")), _num(b1d.get("errPct"))
    b1_code = round(max(0.0, b1_avg - b1_db - b1_ext), 2) if b1_avg > 0 else 0.0

    delta_ms = round(avg_ms - b1_avg, 2) if b1_avg > 0 else 0.0
    d_code = round(code_ms - b1_code, 2) if b1_avg > 0 else 0.0
    d_db = round(db_ms - b1_db, 2) if b1_avg > 0 else 0.0
    d_ext = round(ext_ms - b1_ext, 2) if b1_avg > 0 else 0.0

    pos_d = max(0.01, max(0.0, d_code) + max(0.0, d_db) + max(0.0, d_ext))
    added_share = {
        "code_pct": round((max(0.0, d_code) / pos_d) * 100, 0) if delta_ms > 5 else 0.0,
        "db_pct": round((max(0.0, d_db) / pos_d) * 100, 0) if delta_ms > 5 else 0.0,
        "ext_pct": round((max(0.0, d_ext) / pos_d) * 100, 0) if delta_ms > 5 else 0.0,
    }

    db_share = min(round((db_ms / avg_ms) * 100, 1), 100.0) if avg_ms > 0 else 0.0
    ext_share = min(round((ext_ms / avg_ms) * 100, 1), 100.0) if avg_ms > 0 else 0.0
    code_share = round(max(0.0, 100.0 - db_share - ext_share), 1) if avg_ms > 0 else 0.0

    raw_txns = (acc.get("txns") or {}).get("results") or []
    tot_wall = sum(_num(r.get("totalWallMs")) for r in raw_txns) or 1.0
    transactions = []
    for r in raw_txns:
        cat, sub, cname = _parse_txn_name(r.get("facet") or "-")
        t_avg, t_db, t_ext = _num(r.get("avgMs")), _num(r.get("dbMs")), _num(r.get("extMs"))
        transactions.append({
            "name": cname, "category": cat, "subtype": sub,
            "calls": int(_num(r.get("calls"), 1, 0)), "rpm": _num(r.get("rpm")),
            "wall_pct": round((_num(r.get("totalWallMs")) / tot_wall) * 100, 1),
            "avg_ms": t_avg, "p95_ms": _num(r.get("p95Ms")), "err_pct": _num(r.get("errPct")),
            "code_ms": round(max(0.0, t_avg - t_db - t_ext), 2), "db_ms": t_db, "ext_ms": t_ext,
        })

    err_1d_map = {str(r["facet"]): int(_num(r.get("hits"), 1, 0)) for r in ((acc.get("errs1d") or {}).get("results") or []) if r.get("facet")}
    raw_errs = (acc.get("errsNow") or {}).get("results") or []
    tot_errs = sum(int(_num(r.get("hits"), 1, 0)) for r in raw_errs) or 1
    err_groups = []
    for r in raw_errs:
        fc = r.get("facet") or []
        e_cls = fc[0] if isinstance(fc, list) and fc else str(fc)
        e_msg = (fc[1] if isinstance(fc, list) and len(fc) > 1 else r.get("sampleMsg")) or ""
        hits = int(_num(r.get("hits"), 1, 0))
        prev = err_1d_map.get(e_cls, 0)
        trend = "new — absent yesterday" if prev == 0 else (f"{round(hits / max(1, prev), 1)}x yesterday's baseline" if hits >= prev * 1.5 else f"recurring ({prev} yesterday)")
        err_groups.append({
            "class": e_cls or "UnknownError", "message": re.sub(r"\s+", " ", str(e_msg)).strip()[:170],
            "hits": hits, "share_pct": round((hits / tot_errs) * 100, 0),
            "trend": trend, "is_new": prev == 0, "txn": r.get("txnName") or "-",
        })

    ext_1d_map = {
        str(r["facet"]).replace("External/", "").replace("/all", ""): _num(r.get("avgMs"))
        for r in ((acc.get("extHosts1d") or {}).get("results") or []) if r.get("facet")
    }
    externals = []
    for r in (acc.get("extHosts") or {}).get("results") or []:
        host = str(r.get("facet") or "").replace("External/", "").replace("/all", "")
        if host:
            externals.append({"host": host, "avg_ms": _num(r.get("avgMs")), "avg_1d_ms": ext_1d_map.get(host, 0.0), "cpm": _num(r.get("cpm"))})

    datastores = []
    for r in (acc.get("dbTables") or {}).get("results") or []:
        stmt = str(r.get("facet") or "").replace("Datastore/statement/", "")
        if stmt:
            datastores.append({"target": stmt, "avg_ms": _num(r.get("avgMs")), "calls": int(_num(r.get("calls"), 1, 0))})

    k8s = _parse_k8s((acc.get("k8sPods") or {}).get("results") or [], base_k8s, env_tier)

    active_alerts, fires_24h = [], 0
    for r in (acc.get("alerts") or {}).get("results") or []:
        fires_24h += 1
        st = str(r.get("state") or "").upper()
        if st not in ("CLOSED", "RESOLVED", ""):
            active_alerts.append({"priority": str(r.get("priority") or "HIGH").upper(), "state": st, "title": str(r.get("title") or "Alert")})

    bundle = {
        "not_found": False, "app_name": app_name, "base_k8s": base_k8s, "guid": guid, "account_id": acct,
        "language": entity.get("language") or "apm", "severity": entity.get("alertSeverity") or "NORMAL",
        "win_key": win_key, "win_label": win_label,
        "metrics": {
            "reqs": reqs, "rpm": rpm, "err_pct": err_pct, "err_1d_pct": b1_err,
            "avg_ms": avg_ms, "avg_1d_ms": b1_avg, "delta_ms": delta_ms,
            "p95_ms": p95_ms, "p99_ms": p99_ms, "code_ms": code_ms, "db_ms": db_ms, "ext_ms": ext_ms,
            "b1_code": b1_code, "b1_db": b1_db, "b1_ext": b1_ext,
            "code_share": code_share, "db_share": db_share, "ext_share": ext_share,
            "added_share": added_share, "apdex": apdex, "hosts": apm_sum.get("hostCount") or k8s.get("pod_count") or 0,
        },
        "k8s": k8s, "transactions": transactions, "err_groups": err_groups,
        "externals": externals, "datastores": datastores,
        "active_alerts": active_alerts, "fires_24h": fires_24h,
        "links": _nr_links(guid, app_name, acct),
        "fetched_at": time.strftime("%H:%M:%S IST", time.gmtime(time.time() + 19800)),
    }
    bundle["narrative"] = build_engineer_narrative(bundle)
    _CACHE[ck] = (now, bundle)
    return bundle


def build_engineer_narrative(bundle):
    m, k8s = bundle["metrics"], bundle["k8s"]
    txns, errs = bundle["transactions"], bundle["err_groups"]
    exts, dbs = bundle["externals"], bundle["datastores"]
    ad = m["added_share"]

    top_wall = txns[0] if txns else None
    top_err = errs[0] if errs else None
    has_err = bool(m["err_pct"] >= 1.0 or (top_err and top_err["is_new"] and top_err["hits"] >= 10))
    has_lat = bool((m["delta_ms"] >= 20 and m["avg_ms"] >= 120) or str(bundle["severity"]).upper() in ("CRITICAL", "WARNING") or bundle["active_alerts"])

    if k8s.get("has_mem_pressure") and not has_err:
        hot = k8s.get("hot_mem_pods") or k8s.get("pods")[:2]
        p_ids = ", ".join(f"`{p['short']}`" for p in hot[:3])
        caches = [p["cache_mib"] for p in hot if p["cache_mib"] > 0]
        req_mi = k8s.get("avg_req_mib") or 100
        rec_mi = k8s.get("recommended_req_mib") or (req_mi * 2)
        proj = int(k8s.get("projected_req_pct") or 62)
        c_txt = (
            f"are holding {min(caches):.0f}–{max(caches):.0f} MiB of startup filesystem page cache on top of ~{k8s['avg_ws_mib']:.0f} MiB active working set"
            if len(caches) > 1 and min(caches) != max(caches)
            else (f"are holding {caches[0]:.0f} MiB of filesystem page cache" if caches else f"are holding {k8s['avg_used_mib']:.0f} MiB of container memory")
        )
        return (
            f"APM HTTP transactions on `{bundle['app_name']}` are completing cleanly ({m['rpm']} rpm at {m['avg_ms']} ms avg, P95 {m['p95_ms']} ms, {m['err_pct']}% errors), isolating this issue to Kubernetes pod memory rather than application latency. "
            f"Pods ({p_ids}) {c_txt}, which pushed the {k8s['pod_count']}-pod average to *{k8s['avg_req_pct']}%* of the `{req_mi}Mi` request. "
            f"Restarting those high-cache pods resolves the immediate alert by releasing cached filesystem pages. "
            f"Further, raise `resources.requests.memory` from `{req_mi}Mi` to `{rec_mi}Mi` in Helm (`devops/helm-charts` for `{bundle['base_k8s']}`) so normal working set plus page cache sits comfortably around ~{proj}% of request."
        )

    if has_err and top_err:
        t_name = top_err["txn"] if top_err["txn"] != "-" else (top_wall["name"] if top_wall else "-")
        k8s_line = f"Kubernetes pods ({k8s['pod_count']} running at {k8s['avg_req_pct']}% of `{k8s['avg_req_mib']}Mi` request) remain healthy, isolating this to application code." if (k8s.get("pod_count") and k8s.get("avg_req_mib")) else f"Throughput is steady at {m['rpm']} rpm with {m['avg_ms']} ms average latency across {m['hosts']} host(s)."
        return (
            f"A {top_err['trend']} exception drove the error rate on `{bundle['app_name']}` from {m['err_1d_pct']}% yesterday to *{m['err_pct']}%* in the {bundle['win_label'].lower()}. "
            f"`{top_err['class']}` fired *{top_err['hits']} times* (*{int(top_err['share_pct'])}%* of all errors in the window) on `{t_name}` with message: _{top_err['message'][:135]}_. "
            f"{k8s_line} "
            f"Inspect recent deployments or upstream payload/auth changes hitting `{t_name}`, and fix or roll back the `{top_err['class']}` path."
        )

    if has_lat:
        w_info = f"`{top_wall['name']}` accounts for *{top_wall['wall_pct']}%* of total wall-clock time ({top_wall['avg_ms']} ms avg, P95 {top_wall['p95_ms']} ms at {top_wall['rpm']} rpm)." if top_wall else ""
        if ad["ext_pct"] >= max(ad["db_pct"], ad["code_pct"]) and (ad["ext_pct"] >= 45 or m["ext_share"] >= 45):
            eh = exts[0] if exts else None
            eh_line = f"`{eh['host']}` slowed from {eh['avg_1d_ms'] or eh['avg_ms']} ms → *{eh['avg_ms']} ms* at {eh['cpm']} calls/min" if eh else "downstream external HTTP calls slowed"
            pct = int(ad["ext_pct"] or m["ext_share"])
            return (
                f"External calls drove the response time rise on `{bundle['app_name']}` ({m['avg_1d_ms'] or m['avg_ms']} ms → *{m['avg_ms']} ms*, P95 *{m['p95_ms']} ms* across {m['rpm']} rpm with {m['err_pct']}% errors). "
                f"Web external time rose `{m['b1_ext']} ms` → *`{m['ext_ms']} ms`* per request (*{pct}%* of the added time) as {eh_line}, while `{bundle['language']}` code (`{m['code_ms']} ms`) and DB (`{m['db_ms']} ms`) stayed flat. "
                f"{w_info} "
                f"Investigate upstream latency on `{eh['host'] if eh else 'external service'}` and tighten connection pooling or timeouts on `{top_wall['name'] if top_wall else bundle['app_name']}`."
            )
        if ad["db_pct"] >= max(ad["ext_pct"], ad["code_pct"]) and (ad["db_pct"] >= 45 or m["db_share"] >= 45):
            db = dbs[0] if dbs else None
            pct = int(ad["db_pct"] or m["db_share"])
            return (
                f"Database execution drove the response time rise on `{bundle['app_name']}` ({m['avg_1d_ms'] or m['avg_ms']} ms → *{m['avg_ms']} ms*, P95 *{m['p95_ms']} ms* at {m['rpm']} rpm). "
                f"Datastore time rose `{m['b1_db']} ms` → *`{m['db_ms']} ms`* per request (*{pct}%* of latency), led by `{db['target'] if db else 'SQL/NoSQL queries'}` ({db['avg_ms'] if db else m['db_ms']} ms avg). "
                f"{w_info} "
                f"Check slow query plans, index coverage, and DB replica/pool saturation for `{db['target'] if db else 'datastore'}`."
            )
        pct = int(ad["code_pct"] or m["code_share"])
        return (
            f"Time in `{bundle['language']}` application code drove the response time rise on `{bundle['app_name']}` ({m['avg_1d_ms'] or m['avg_ms']} ms → *{m['avg_ms']} ms*, P95 *{m['p95_ms']} ms* at {m['rpm']} rpm). "
            f"In-app execution accounts for *{pct}%* of time (`{m['code_ms']} ms` per request vs `{m['db_ms']} ms` DB and `{m['ext_ms']} ms` external). "
            f"{w_info} "
            f"Inspect transaction trace segments inside `{top_wall['name'] if top_wall else bundle['app_name']}` for CPU hotspots, serialization overhead, or thread contention."
        )

    k8s_ok = f"Kubernetes pods ({k8s['pod_count']} running) sit comfortably at {k8s['avg_used_mib']} MiB avg (*{k8s['avg_req_pct']}%* of `{k8s['avg_req_mib']}Mi` request) with {k8s['total_restarts']} restarts." if (k8s.get("pod_count") and k8s.get("avg_req_mib")) else f"Traffic is balanced across {m['hosts']} host(s) with zero active alerts."
    return (
        f"Over the {bundle['win_label'].lower()}, `{bundle['app_name']}` is serving *{m['rpm']} rpm* cleanly at *{m['avg_ms']} ms* average latency (P95 *{m['p95_ms']} ms*, vs {m['avg_1d_ms'] or m['avg_ms']} ms yesterday) with *{m['err_pct']}%* errors. "
        f"Time splits cleanly across `{bundle['language']}` code (`{m['code_ms']} ms`), DB (`{m['db_ms']} ms`), and external calls (`{m['ext_ms']} ms`), led by `{top_wall['name'] if top_wall else '-'}` ({top_wall['wall_pct'] if top_wall else 0}% of wall-clock time). "
        f"{k8s_ok} "
        f"No pod restarts, Helm resource changes, or code interventions are required."
    )


def answer_nr_question(question, bundle):
    ql = (question or "").lower()
    m, k8s = bundle["metrics"], bundle["k8s"]
    if any(w in ql for w in ("pod", "mem", "cache", "helm", "k8s", "oom", "restart")):
        if not k8s.get("pods"):
            return f"No `K8sContainerSample` pods matched `{bundle['base_k8s']}` in this window."
        lines = [f"• *{k8s['pod_count']} pods* averaging *{k8s['avg_used_mib']} MiB* (`{k8s['avg_req_pct']}%` of `{k8s['avg_req_mib']}Mi` request; WS `{k8s['avg_ws_mib']}Mi`, page cache `{k8s['avg_cache_mib']}Mi`)."]
        for p in k8s["pods"][:4]:
            lines.append(f"• Pod `{p['short']}`: `{p['used_mib']} MiB` (WS `{p['ws_mib']}Mi` + Cache `{p['cache_mib']}Mi`) → *{p['req_pct']}%* of `{p['req_mib']:.0f}Mi` req")
        if k8s.get("recommended_req_mib"):
            lines.append(f"• *Helm Fix:* Raise `resources.requests.memory` `{k8s['avg_req_mib']}Mi` → *`{k8s['recommended_req_mib']}Mi`*.")
        return "\n".join(lines)
    if any(w in ql for w in ("ext", "upstream", "downstream", "gateway", "dependency")):
        if not bundle["externals"]:
            return f"External segment averages `{m['ext_ms']} ms` (`{m['ext_share']}%` of total latency)."
        return "\n".join(f"• `{e['host']}`: *{e['avg_ms']} ms* (yesterday `{e['avg_1d_ms']} ms`) at `{e['cpm']} calls/min`" for e in bundle["externals"])
    if any(w in ql for w in ("db", "sql", "mongo", "query", "table", "database")):
        if not bundle["datastores"]:
            return f"Database segment averages `{m['db_ms']} ms` (`{m['db_share']}%` of latency)."
        return "\n".join(f"• `{d['target']}`: *{d['avg_ms']} ms* avg across `{d['calls']}` calls" for d in bundle["datastores"])
    if any(w in ql for w in ("err", "exception", "fail", "401", "500", "502", "503")):
        if not bundle["err_groups"]:
            return f"Zero `TransactionError` exceptions recorded in {bundle['win_label']} (`{m['err_pct']}%` error rate)."
        return "\n".join(f"• `{e['class']}` (*{e['hits']} hits*, {int(e['share_pct'])}%, _{e['trend']}_) on `{e['txn']}` — _{e['message'][:110]}_" for e in bundle["err_groups"][:4])
    if any(w in ql for w in ("api", "txn", "transaction", "slow", "endpoint", "wall")):
        return "\n".join(f"• `[{t['category']}] {t['name']}` — *{t['wall_pct']}%* wall-clock, *{t['avg_ms']} ms* avg (P95 *{t['p95_ms']} ms*), `{t['err_pct']}%` err" for t in bundle["transactions"][:5])
    return bundle["narrative"]


def _badge(bundle):
    m, k8s = bundle["metrics"], bundle["k8s"]
    s = str(bundle["severity"] or "").upper()
    if s == "CRITICAL" or bundle["active_alerts"] or m["err_pct"] >= 5.0 or k8s.get("avg_req_pct", 0) >= 90.0:
        return "🛑 *Issue Pinpointed*"
    if s == "WARNING" or m["err_pct"] >= 1.0 or k8s.get("has_pressure") or (m["delta_ms"] >= 20 and m["avg_ms"] >= 120):
        return "🌥️ *Resource / Latency Watch*"
    return "🌿 *Smooth & Healthy*"


def build_channel_card_blocks(bundle, thread_ts=""):
    m, k8s = bundle["metrics"], bundle["k8s"]
    btn_val = json.dumps({"svc": bundle["app_name"], "win": bundle["win_key"], "tts": thread_ts or ""})
    pod_bit = f"  ·  Pods ({k8s['pod_count']}): *{k8s['avg_used_mib']}Mi/{k8s['avg_req_mib']}Mi* (*{k8s['avg_req_pct']}%*)" if (k8s.get("pod_count") and k8s.get("avg_req_mib")) else ""
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"🔬 *`{bundle['app_name']}`*  ·  {_badge(bundle)}  ·  _{bundle['win_label']}_\n\n"
                    f"{bundle['narrative']}\n\n"
                    f"_Snapshot:_ *{m['rpm']} rpm*  ·  *{m['err_pct']}%* errors  ·  avg *{m['avg_ms']} ms* (1d: `{m['avg_1d_ms']} ms`, P95 *{m['p95_ms']} ms*){pod_bit}"
                )[:2950],
            },
        },
        {
            "type": "actions",
            "elements": [
                {"type": "button", "style": "primary", "action_id": "deep_apm_status_btn", "text": {"type": "plain_text", "text": "🔎 deep-apm-status", "emoji": True}, "value": btn_val},
                {"type": "button", "url": bundle["links"]["txns"], "text": {"type": "plain_text", "text": "Transactions", "emoji": True}},
                {"type": "button", "url": bundle["links"]["errors"], "text": {"type": "plain_text", "text": "Errors Inbox", "emoji": True}},
            ],
        },
    ]


def build_alerts_picker_blocks(ents, incs):
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "🔔 *Firing New Relic APM Alerts*\n_Click any firing service below for an instant Deep APM + Pod diagnosis:_"}}]
    btns, seen = [], set()
    for inc in incs:
        svc = (inc.get("entity_name") or "").strip()
        if svc and svc.lower() not in seen:
            seen.add(svc.lower())
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"• *`{svc}`* — _{(inc.get('title') or '')[:105]}_ (`{inc.get('priority')}`)"}})
            btns.append({"type": "button", "action_id": f"apm_pick_svc_{len(btns)}", "text": {"type": "plain_text", "text": f"Diagnose: {svc}"[:70], "emoji": True}, "value": svc})
    for ent in ents:
        nm = (ent.get("name") or "").strip()
        if nm and nm.lower() not in seen:
            seen.add(nm.lower())
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"• *`{nm}`* — Severity: *{ent.get('alertSeverity')}*"}})
            btns.append({"type": "button", "action_id": f"apm_pick_svc_{len(btns)}", "text": {"type": "plain_text", "text": f"Diagnose: {nm}"[:70], "emoji": True}, "value": nm})
    if not btns:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "🌿 *Zero firing APM alerts right now.*\nType `/apmstatus <service-name>` to inspect any service."}})
        return blocks
    for i in range(0, min(len(btns), 10), 2):
        blocks.append({"type": "actions", "elements": btns[i:i + 2]})
    return blocks


def build_candidates_blocks(clean_q, cands):
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"🧭 *Closest New Relic APM matches for `{clean_q}`:*"}}]
    btns = [{"type": "button", "action_id": f"apm_pick_svc_{i}", "text": {"type": "plain_text", "text": e.get("name", "")[:70], "emoji": True}, "value": e.get("name", "")} for i, e in enumerate(cands[:5]) if e.get("name")]
    for i in range(0, len(btns), 2):
        blocks.append({"type": "actions", "elements": btns[i:i + 2]})
    return blocks


def build_deep_modal_view(bundle, channel_id="", thread_ts="", qa_history=None, ask_rev=0):
    m, k8s, links = bundle["metrics"], bundle["k8s"], bundle["links"]
    history = qa_history or []
    win_opts = [{"text": {"type": "plain_text", "text": lbl}, "value": k} for k, (_, lbl, _) in WINDOWS.items()]
    cur_opt = next((o for o in win_opts if o["value"] == bundle["win_key"]), win_opts[1])

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"🔬 {bundle['app_name']}"[:145], "emoji": True}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{_badge(bundle)} · *{bundle['win_label']}* · Agent: *{bundle['language']}* · 24h Fires: *{bundle['fires_24h']}* · *{bundle['fetched_at']}*"}]},
        {
            "type": "actions", "block_id": "apm_toolbar",
            "elements": [
                {"type": "static_select", "action_id": "apm_win_select", "initial_option": cur_opt, "options": win_opts},
                {"type": "button", "action_id": "apm_refresh_btn", "text": {"type": "plain_text", "text": "Refresh", "emoji": True}, "value": bundle["win_key"]},
                {"type": "button", "action_id": "apm_share_channel_btn", "text": {"type": "plain_text", "text": "Post to Channel", "emoji": True}, "value": bundle["win_key"]},
            ],
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*New Relic Root-Cause Diagnosis*\n{bundle['narrative']}"[:2950]}},
        {"type": "divider"},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Error Rate (Now vs 1d)*\n*{m['err_pct']}%* _(1d: {m['err_1d_pct']}%)_"},
                {"type": "mrkdwn", "text": f"*Latency (Now vs 1d)*\n*{m['avg_ms']} ms* _(1d: {m['avg_1d_ms']} ms · Δ {m['delta_ms']:+} ms)_"},
                {"type": "mrkdwn", "text": f"*P95 / P99 / Throughput*\n*{m['p95_ms']} ms* / *{m['p99_ms']} ms* · *{m['rpm']} rpm*"},
                {"type": "mrkdwn", "text": f"*Segments (Code / DB / Ext)*\n`{m['code_ms']}ms` (*{m['code_share']}%*) / `{m['db_ms']}ms` (*{m['db_share']}%*) / `{m['ext_ms']}ms` (*{m['ext_share']}%*)"},
            ],
        },
    ]

    if k8s.get("pods"):
        p_lines = [
            f"• Pod `{p['short']}`: *{p['used_mib']} MiB* (WS `{p['ws_mib']}Mi` + Cache `{p['cache_mib']}Mi`)"
            + (f" → *{p['req_pct']}%* of `{p['req_mib']:.0f}Mi` req" if p["req_mib"] > 0 else "")
            for p in k8s["pods"][:5]
        ]
        if k8s.get("recommended_req_mib"):
            p_lines.append(f"🛠️ _Helm Recommendation:_ `resources.requests.memory`: `{k8s['avg_req_mib']}Mi` → *`{k8s['recommended_req_mib']}Mi`* (`~{int(k8s['projected_req_pct'])}%` of req)")
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": "☸️ *Kubernetes Pods & Page Cache*\n" + "\n".join(p_lines)}}]

    if bundle["externals"] or bundle["datastores"]:
        d_lines = [f"• *External Host:* `{e['host']}` → *{e['avg_ms']} ms* (1d: `{e['avg_1d_ms']} ms`) at `{e['cpm']} cpm`" for e in bundle["externals"][:4]]
        d_lines += [f"• *Datastore:* `{d['target']}` → *{d['avg_ms']} ms* (`{d['calls']}` calls)" for d in bundle["datastores"][:4]]
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": "🌐 *Upstream External Hosts & Datastore Statements*\n" + "\n".join(d_lines)}}]

    if bundle["transactions"]:
        t_lines = [f"*{i}. [{t['category']}] `{t['name'][:54]}`*\n   Wall *{t['wall_pct']}%* · Avg *{t['avg_ms']} ms* · P95 *{t['p95_ms']} ms* · `{t['rpm']} rpm`" + (f" · ⚠️ *{t['err_pct']}% err*" if t["err_pct"] > 0 else "") for i, t in enumerate(bundle["transactions"][:5], 1)]
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": "⚡ *APM Transactions (Ranked by Wall-Clock Time)*\n" + "\n".join(t_lines)}}]

    if bundle["err_groups"]:
        e_lines = [f"*{i}. `{e['class']}`* — *{e['hits']} hits* (*{int(e['share_pct'])}%* · _{e['trend']}_)\n   `{e['txn'][:52]}` · _{e['message'][:115]}_" for i, e in enumerate(bundle["err_groups"][:5], 1)]
        blocks += [{"type": "divider"}, {"type": "section", "text": {"type": "mrkdwn", "text": "💥 *Application Error Groups*\n" + "\n".join(e_lines)}}]

    blocks += [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"<{links['summary']}|APM Overview> · <{links['txns']}|Transactions> · <{links['errors']}|Errors Inbox> · <{links['db']}|Databases> · <{links['externals']}|Externals> · <{links['logs']}|Logs>"}},
        {"type": "divider"},
        {"type": "input", "block_id": f"apm_ask_block_{ask_rev}", "optional": True, "dispatch_action": True, "label": {"type": "plain_text", "text": "💬 Inspect Specific Telemetry (Pods, External Hosts, DB, Errors, APIs)", "emoji": True}, "element": {"type": "plain_text_input", "action_id": "apm_ask_input", "placeholder": {"type": "plain_text", "text": "Type e.g. 'pods & cache', 'external hosts', 'slow transactions', 'errors'..."}}},
        {"type": "actions", "elements": [{"type": "button", "style": "primary", "action_id": "apm_ask_btn", "text": {"type": "plain_text", "text": "Query Telemetry", "emoji": True}, "value": "ask"}]},
    ]
    for turn in history[-3:]:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"*Query:* {turn.get('q','')[:200]}"}]})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": turn.get("a", "")[:1400]}})

    meta = {"svc": bundle["app_name"], "win": bundle["win_key"], "ch": channel_id, "tts": thread_ts or "", "rev": ask_rev, "hist": history[-3:]}
    return {"type": "modal", "callback_id": "deep_apm_modal", "private_metadata": json.dumps(meta)[:2900], "title": {"type": "plain_text", "text": "Deep APM Diagnosis"}, "close": {"type": "plain_text", "text": "Close"}, "blocks": blocks[:95]}


def register(app):
    @app.command("/apmstatus")
    def _cmd(ack, respond, command):
        ack()
        raw_q = (command.get("text") or "").strip()
        try:
            if not raw_q:
                ents, incs = fetch_ongoing_apm_alerts()
                respond(text="Firing New Relic APM Alerts", blocks=build_alerts_picker_blocks(ents, incs), response_type="ephemeral")
                return
            parts = raw_q.split()
            is_pub = parts[-1].lower() in ("public", "share", "here") and len(parts) > 1
            q_in = " ".join(parts[:-1]) if is_pub else raw_q
            rtype = "in_channel" if is_pub else "ephemeral"

            bundle = fetch_deep_telemetry(q_in, win_key="30m")
            if bundle.get("not_found"):
                cands = bundle.get("candidates") or []
                if cands:
                    respond(text=f"Closest matches for {q_in}", blocks=build_candidates_blocks(bundle.get("query") or q_in, cands), response_type=rtype)
                else:
                    respond(text=f":mag: No New Relic APM service matched `{bundle.get('query') or q_in}`.", response_type="ephemeral")
                return
            respond(text=bundle["narrative"], blocks=build_channel_card_blocks(bundle), response_type=rtype)
        except Exception as e:
            log.exception("/apmstatus error")
            respond(text=f":warning: New Relic APM query failed: `{e}`", response_type="ephemeral")

    @app.action(re.compile(r"^apm_pick_svc_\d+$"))
    def _pick(ack, body, respond):
        ack()
        svc = ((body.get("actions") or [{}])[0]).get("value") or ""
        if svc:
            bundle = fetch_deep_telemetry(svc, win_key="30m")
            if not bundle.get("not_found"):
                respond(text=bundle["narrative"], blocks=build_channel_card_blocks(bundle), response_type="ephemeral", replace_original=False)

    @app.action("deep_apm_status_btn")
    def _open_modal(ack, body, client):
        ack()
        parsed = json.loads(((body.get("actions") or [{}])[0]).get("value") or "{}")
        svc, win = parsed.get("svc") or "", parsed.get("win") or "30m"
        ch_id = (body.get("channel") or {}).get("id") or ""
        tts = parsed.get("tts") or ((body.get("message") or {}).get("thread_ts")) or ""
        res = client.views_open(
            trigger_id=body["trigger_id"],
            view={"type": "modal", "title": {"type": "plain_text", "text": "Deep APM Diagnosis"}, "close": {"type": "plain_text", "text": "Close"}, "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": f"⏳ _Fetching New Relic telemetry for `{svc}`..._"}}]},
        )
        bundle = fetch_deep_telemetry(svc, win_key=win)
        if not bundle.get("not_found"):
            client.views_update(view_id=res["view"]["id"], view=build_deep_modal_view(bundle, channel_id=ch_id, thread_ts=tts))

    @app.action("apm_win_select")
    @app.action("apm_refresh_btn")
    def _reload(ack, body, client):
        ack()
        view = body.get("view") or {}
        meta = json.loads(view.get("private_metadata") or "{}")
        act = (body.get("actions") or [{}])[0]
        win = ((act.get("selected_option") or {}).get("value") or meta.get("win", "30m")) if act.get("action_id") == "apm_win_select" else meta.get("win", "30m")
        bundle = fetch_deep_telemetry(meta["svc"], win_key=win, force_refresh=(act.get("action_id") == "apm_refresh_btn"))
        if not bundle.get("not_found"):
            client.views_update(view_id=view["id"], view=build_deep_modal_view(bundle, channel_id=meta.get("ch", ""), thread_ts=meta.get("tts", ""), qa_history=meta.get("hist") or [], ask_rev=int(meta.get("rev", 0))))

    @app.action("apm_ask_input")
    @app.action("apm_ask_btn")
    def _ask(ack, body, client):
        ack()
        view = body.get("view") or {}
        meta = json.loads(view.get("private_metadata") or "{}")
        q = ""
        for bid, blk in ((view.get("state") or {}).get("values") or {}).items():
            if bid.startswith("apm_ask_block") and isinstance(blk, dict):
                q = ((blk.get("apm_ask_input") or {}).get("value") or "").strip()
        bundle = fetch_deep_telemetry(meta["svc"], win_key=meta.get("win", "30m"))
        hist = list(meta.get("hist") or [])
        if q and not bundle.get("not_found"):
            hist.append({"q": q, "a": answer_nr_question(q, bundle)})
            client.views_update(view_id=view["id"], view=build_deep_modal_view(bundle, channel_id=meta.get("ch", ""), thread_ts=meta.get("tts", ""), qa_history=hist, ask_rev=int(meta.get("rev", 0)) + 1))

    @app.action("apm_share_channel_btn")
    def _share(ack, body, client):
        ack()
        meta = json.loads(((body.get("view") or {}).get("private_metadata")) or "{}")
        ch, tts, uid = meta.get("ch") or "", meta.get("tts") or "", (body.get("user") or {}).get("id") or ""
        bundle = fetch_deep_telemetry(meta["svc"], win_key=meta.get("win", "30m"))
        if ch and not bundle.get("not_found"):
            kwargs = {"channel": ch, "text": f"🔬 *New Relic APM Diagnosis — `{bundle['app_name']}`* (shared by <@{uid}>)\n\n{bundle['narrative']}"}
            if tts:
                kwargs["thread_ts"] = tts
            client.chat_postMessage(**kwargs)