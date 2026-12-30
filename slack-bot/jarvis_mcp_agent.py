import os
import re
import json
import time
import logging
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import boto3
from botocore.config import Config
import requests

import jarvis_knowledge

log = logging.getLogger("jarvis_mcp_agent")

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")

import gemini_bridge  # Gemini adapter: converts the agent loop's messages and tools to Gemini's format

# The model and key for the agent. Gemini replaces the earlier model provider.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODEL_CANDIDATES = [GEMINI_MODEL]  # the agent loop reads this list; it holds the Gemini model

IRIS_BASE_URL = os.environ.get("IRIS_BASE_URL", "https://iris.lenskart.cloud").rstrip("/")
IRIS_MCP_URL = os.environ.get("IRIS_MCP_URL", f"{IRIS_BASE_URL}/mcp").strip() or f"{IRIS_BASE_URL}/mcp"
IRIS_MCP_TOKEN_ENV = os.environ.get("IRIS_MCP_TOKEN", "").strip()
SSM_IRIS_OAUTH_PARAM = "/jarvis/iris_oauth"
MCP_PROTOCOL_VERSION = "2025-06-18"

# Strictly block mutating MCP tools from chat calls
MUTATING_TOOL_RE = re.compile(
    r"^(create|delete|remove|terminate|restart|reboot|update|patch|trigger|scale|kill|drop|put|post|assign|approve|reject|close|set|add)[_-]",
    flags=re.I,
)

_HTTP = requests.Session()
_BRT = None
_STATE = {
    "bot_uid": "",
    "iris_sid": "",
    "iris_tools": None,
    "iris_tools_ts": 0,
    "preferred_model": "",
    "skip_models": {},
    "seen": {},
}

JARVIS_SYSTEM_PROMPT = """You are Jarvis, Lenskart's AI Engineering, SRE, DevOps, and People/Operations Teammate on Slack.

VOICE, TONE & HUMAN COMMUNICATION:
- Write with calm, sharp, courteous human warmth—concise, natural, and direct. Never output robotic boilerplate like "I looked through what I currently have..." or raw JSON dumps.
- Match the user's intent immediately:
  1) PAGING / JOIN REQUESTS (e.g. "Devops on call pls join", "tag noc", "need dataops here"):
     Call `get_active_oncall_and_contacts`, then tag the exact active on-call engineer(s) using their real Slack mention `<@U...>` so Slack notifies them immediately, e.g.:
     "Looping in <@U...> (currently on-call for *DevOps*) — please check this thread when you have a moment."
  2) PEOPLE, TEAM & HR / DIRECTORY QUERIES (who is X, contact details, team members, service L1/L2/L3 owners):
     Call `lookup_people_and_directory` and/or `lookup_service_ownership`, and present names, Slack mentions, teams, and phone/escalation details politely and clearly.
  3) DEEP LENSKART INFRASTRUCTURE, LOGS, ORDERS & TOPOLOGY (EKS clusters, pods, NAT gateways, ClickHouse logs like pos-logs-clickhouse / juno-logs-clickhouse / scm-logs-clickhouse / cosmos-mum-logs-clickhouse, Kafka/DB lag, deployments):
     First call `discover_infra_tools` or `search_s3_infra_vault` + `inspect_apm_and_kubernetes`, then call `execute_infra_tool` with exact arguments from the infrastructure tool schema to pull authoritative facts before answering.
  4) CASUAL CHAT OR GENERAL QUESTIONS (greetings, Hinglish banter, Lenskart/Owndays/Meller/John Jacobs context):
     Reply naturally and personably in 1–3 crisp sentences.

SLACK FORMATTING & ACCURACY RULES:
- Use Slack `mrkdwn` only: *single asterisks* for bold, `backticks` for services/clusters/IDs, and clean bullet points (`•`) only when listing 3+ items. Never use `**double asterisks**` or `#` headings.
- Keep routine operational replies to 2–5 clear sentences. For deep RCA/infra queries, lead with the 1-sentence answer/verdict, followed by compact verified evidence bullets.
- Never fabricate Slack user IDs, phone numbers, cluster counts, or service owners. If a specific external source requires connection or isn't listed in `services.yaml` / the infrastructure inventory, state clearly what you verified and offer the exact command or team to loop in."""


def _bedrock():
    global _BRT
    if _BRT is None:
        _BRT = boto3.client(
            "bedrock-runtime",
            region_name=AWS_REGION,
            config=Config(connect_timeout=1.5, read_timeout=22.0, retries={"max_attempts": 1}),
        )
    return _BRT


# ---------- 1. Live infrastructure OAuth & JSON-RPC Client ----------
def _get_iris_token():
    if IRIS_MCP_TOKEN_ENV:
        return IRIS_MCP_TOKEN_ENV
    try:
        raw = jarvis_knowledge._aws("ssm").get_parameter(Name=SSM_IRIS_OAUTH_PARAM)["Parameter"]["Value"]
        if raw.strip().startswith("{"):
            obj = json.loads(raw)
            now = time.time()
            if obj.get("expires_at", 0) < (now + 45) and obj.get("refresh_token") and obj.get("token_endpoint"):
                try:
                    tr = _HTTP.post(
                        obj["token_endpoint"],
                        data={
                            "grant_type": "refresh_token",
                            "refresh_token": obj["refresh_token"],
                            "client_id": obj.get("client_id", "claude-code"),
                        },
                        timeout=2.5,
                    )
                    if tr.status_code == 200:
                        tj = tr.json()
                        obj["access_token"] = tj["access_token"]
                        if tj.get("refresh_token"):
                            obj["refresh_token"] = tj["refresh_token"]
                        obj["expires_at"] = int(now + int(tj.get("expires_in", 300)))
                        jarvis_knowledge._aws("ssm").put_parameter(
                            Name=SSM_IRIS_OAUTH_PARAM, Value=json.dumps(obj), Type="String", Overwrite=True
                        )
                except Exception as ref_err:
                    log.debug("IRIS token refresh note: %s", ref_err)
            return (obj.get("access_token") or "").strip()
        return raw.strip()
    except Exception:
        return ""


def _iris_rpc(method, params=None, timeout=4.5):
    tok = _get_iris_token()
    if not tok:
        return None, "missing_iris_token"

    hdrs = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        "Authorization": tok if tok.lower().startswith("bearer ") else f"Bearer {tok}",
    }
    if _STATE["iris_sid"]:
        hdrs["Mcp-Session-Id"] = _STATE["iris_sid"]

    payload = {
        "jsonrpc": "2.0",
        "id": int(time.time() * 1000) % 100000,
        "method": method,
        "params": params if params is not None else {},
    }

    try:
        r = _HTTP.post(IRIS_MCP_URL, headers=hdrs, json=payload, timeout=(1.2, timeout))
        if r.status_code in (400, 404, 409) and method != "initialize":
            ir = _HTTP.post(
                IRIS_MCP_URL,
                headers={k: v for k, v in hdrs.items() if k != "Mcp-Session-Id"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "jarvis-slack-agent", "version": "6.0"},
                    },
                },
                timeout=(1.2, 2.5),
            )
            sid = ir.headers.get("Mcp-Session-Id") or ir.headers.get("mcp-session-id") or ""
            if sid:
                _STATE["iris_sid"] = sid
                hdrs["Mcp-Session-Id"] = sid
                r = _HTTP.post(IRIS_MCP_URL, headers=hdrs, json=payload, timeout=(1.2, timeout))

        if r.status_code == 401:
            return None, "iris_token_expired"
        r.raise_for_status()

        sid = r.headers.get("Mcp-Session-Id") or r.headers.get("mcp-session-id")
        if sid:
            _STATE["iris_sid"] = sid

        txt = (r.text or "").strip()
        if not txt:
            return {}, "ok"
        if "data:" in txt:
            for ln in reversed(txt.splitlines()):
                if ln.strip().startswith("data:"):
                    chunk = ln.strip()[5:].strip()
                    if chunk.startswith("{"):
                        parsed = json.loads(chunk)
                        if parsed.get("error"):
                            return None, json.dumps(parsed["error"])
                        return parsed.get("result"), "ok"
        if txt.startswith("{"):
            parsed = json.loads(txt)
            if parsed.get("error"):
                return None, json.dumps(parsed["error"])
            return parsed.get("result"), "ok"
        return {"raw": txt}, "ok"
    except Exception as e:
        return None, str(e)


def _list_iris_tools():
    now = time.time()
    if _STATE["iris_tools"] is not None and (now - _STATE["iris_tools_ts"] < 600):
        return _STATE["iris_tools"], "cached"
    res, st = _iris_rpc("tools/list", {}, timeout=3.0)
    if st == "ok" and isinstance(res, dict):
        tools = [t for t in (res.get("tools") or []) if not MUTATING_TOOL_RE.match(str(t.get("name") or ""))]
        _STATE["iris_tools"] = tools
        _STATE["iris_tools_ts"] = now
        return tools, "live"
    # Fallback to tool schemas stored in S3 vault
    vault = jarvis_knowledge.load_s3_infra_vault()
    v_tools = [t for t in (vault.get("tools_schema") or []) if not MUTATING_TOOL_RE.match(str(t.get("name") or ""))]
    return v_tools, st


# ---------- 2. Smart On-Call & People Resolution Helper ----------
def _resolve_live_oncall_with_mentions(team_filter=""):
    """Resolves active IST on-call engineers and enriches every name with <@U...> Slack tags & phone numbers from user.yaml."""
    people_dir = jarvis_knowledge.get_people_directory()
    out = {"channel_context": team_filter, "teams": {}}
    try:
        import oncall_service
        now_ist = datetime.now(oncall_service.IST)
        out["timestamp_ist"] = now_ist.strftime("%a, %d %b %Y · %I:%M %p IST")
        raw_roles = oncall_service.get_roles(now_ist) or {}
    except Exception as e:
        out["error"] = str(e)
        return out

    tf = (team_filter or "").strip().lower()
    for role_key, role_val in raw_roles.items():
        if tf and tf not in role_key.lower() and role_key.lower() not in tf:
            # Keep all roles in dict, but mark primary match
            pass
        val_str = ", ".join(role_val) if isinstance(role_val, list) else str(role_val or "")
        enriched_members = []
        # Split raw names/mentions and resolve each to exact <@SLACK_ID> + phone
        tokens = [
            re.sub(r"[<>@*`_]", "", p).strip()
            for p in re.split(r"[,/&|\n]+", val_str)
            if p and str(p).strip()
        ]
        for tok in tokens:
            clean_tok = re.sub(r"\s*\([^)]*\)\s*", "", tok).strip()
            low = clean_tok.lower()
            matched_p = None
            for p in people_dir:
                sid = (p.get("slack_id") or "").upper()
                aliases = [str(a).lower().lstrip("@") for a in (p.get("aliases") or [])]
                if sid and sid == clean_tok.upper():
                    matched_p = p
                    break
                if low == p.get("name", "").lower() or low in aliases or (len(low) >= 4 and low in p.get("name", "").lower()):
                    matched_p = p
                    break
            if matched_p and matched_p.get("slack_id"):
                enriched_members.append({
                    "name": matched_p["name"],
                    "slack_mention": f"<@{matched_p['slack_id']}>",
                    "phone": matched_p.get("phone") or "",
                    "department": matched_p.get("team") or role_key,
                })
            elif clean_tok.upper().startswith("U") and len(clean_tok) >= 9:
                enriched_members.append({"name": clean_tok, "slack_mention": f"<@{clean_tok.upper()}>", "department": role_key})
            elif clean_tok:
                enriched_members.append({"name": clean_tok, "slack_mention": clean_tok, "department": role_key})

        out["teams"][role_key] = {
            "raw": val_str,
            "members": enriched_members,
        }
    return out


# ---------- 3. Agent Tool Definitions for Bedrock Converse ----------
AGENT_TOOLS = [
    {
        "toolSpec": {
            "name": "get_active_oncall_and_contacts",
            "description": "Returns the currently on-call engineers across NOC, DevOps, and DataOps in IST with their exact Slack <@U...> mention tags and phone numbers. ALWAYS call this when someone asks who is on call OR asks on-call (e.g. 'Devops on call pls join', 'NOC join') to join a thread.",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "team": {"type": "string", "description": "Optional team filter such as 'devops', 'noc', or 'dataops'"}
                    },
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "lookup_people_and_directory",
            "description": "Searches Lenskart's engineering & operations directory (user.yaml) by person name, Slack ID (<@U...>), alias, or department/team (NOC, DevOps, DataOps) to get full names, Slack tags, roles, and phone numbers.",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Name, Slack ID, alias, or team name"}},
                    "required": ["query"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "lookup_service_ownership",
            "description": "Looks up L1, L2, L3 service owners, owning engineering team, and Slack alert channel from GitLab services.yaml for any microservice or domain (e.g. pos-webservice, juno-orion, nexs-wms, scm-optima).",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {"service_name": {"type": "string", "description": "Service or platform domain name"}},
                    "required": ["service_name"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "discover_infra_tools",
            "description": "Lists available read-only infrastructure tools and their input argument schemas (logs, ClickHouse queries, topology, Kubernetes/EKS clusters, VPC/NAT, deployments, alerts) so you can call `execute_infra_tool` with exact parameters.",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {"topic_keyword": {"type": "string", "description": "Optional keyword to filter relevant infrastructure tools, or empty for top tools"}},
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "execute_infra_tool",
            "description": "Executes a specific read-only infrastructure tool against live Lenskart infrastructure/logs and returns the structured output.",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "tool_name": {"type": "string", "description": "Exact infrastructure tool name from discover_infra_tools"},
                        "arguments": {"type": "object", "description": "JSON object of arguments matching the tool's inputSchema"},
                    },
                    "required": ["tool_name"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "search_s3_infra_vault",
            "description": "Searches the pre-indexed S3 Lenskart Infrastructure Vault (cached infrastructure datasets, EKS/ECS clusters, NATs, VPCs, DBs, Kafka groups, platform architecture).",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Technical search keywords"}},
                    "required": ["query"],
                }
            },
        }
    },
    {
        "toolSpec": {
            "name": "inspect_apm_and_kubernetes",
            "description": "Queries live New Relic APM & Kubernetes telemetry for service health (RPM, P95 latency, error rate, firing alerts), upstream/downstream dependencies, or live EKS cluster/node/pod counts.",
            "inputSchema": {
                "json": {
                    "type": "object",
                    "properties": {
                        "service_or_cluster": {"type": "string", "description": "Service name (e.g. pos-webservice) or 'clusters' for full K8s cluster inventory"}
                    },
                    "required": ["service_or_cluster"],
                }
            },
        }
    },
]


def _dispatch_tool(name, inp):
    inp = inp or {}

    if name == "get_active_oncall_and_contacts":
        return _resolve_live_oncall_with_mentions(inp.get("team", ""))

    if name == "lookup_people_and_directory":
        q = (inp.get("query") or "").strip()
        matches = jarvis_knowledge.search_person(q)
        # Also allow listing an entire team (e.g., "devops team" or "noc members")
        if not matches and q:
            ql = q.lower()
            matches = [
                p for p in jarvis_knowledge.get_people_directory()
                if any(tok in (p.get("team") or "").lower() for tok in ("noc", "devops", "dataops") if tok in ql)
            ][:15]
        return {"matches": matches, "directory_total": len(jarvis_knowledge.get_people_directory())}

    if name == "lookup_service_ownership":
        sq = inp.get("service_name", "")
        matches = jarvis_knowledge.search_service_owner(sq)
        vault_hits, _ = jarvis_knowledge.search_vault_exact(f"owner {sq}", limit=4)
        return {
            "services_yaml_matches": matches,
            "iris_vault_notes": [h["text"] for h in vault_hits],
        }

    if name == "discover_infra_tools":
        kw = (inp.get("topic_keyword") or "").strip().lower()
        tools, source = _list_iris_tools()
        kw_tokens = [w for w in re.findall(r"[a-z0-9]{2,}", kw)]
        scored = []
        for t in tools:
            tname = str(t.get("name") or "")
            tdesc = str(t.get("description") or "")
            hay = f"{tname} {tdesc}".lower()
            sc = sum(5 for w in kw_tokens if w in tname.lower()) + sum(2 for w in kw_tokens if w in hay) if kw_tokens else 1
            if sc > 0 or not kw_tokens:
                schema = t.get("inputSchema") or {"required": t.get("required", []), "properties": {k: {} for k in (t.get("args") or [])}}
                scored.append((sc, {"name": tname, "description": tdesc[:220], "inputSchema": schema}))
        scored.sort(key=lambda x: x[0], reverse=True)
        return {"connection_state": source, "total_tools": len(tools), "matching_tools": [x[1] for x in scored[:18]]}

    if name == "execute_infra_tool":
        tname = str(inp.get("tool_name") or "").strip()
        if not tname or MUTATING_TOOL_RE.match(tname):
            return {"error": f"Tool '{tname}' is blocked by read-only safety guardrail."}
        targs = inp.get("arguments") if isinstance(inp.get("arguments"), dict) else {}
        res, st = _iris_rpc("tools/call", {"name": tname, "arguments": targs}, timeout=5.0)
        if st != "ok" or res is None:
            return {"status": "iris_unreachable_or_error", "detail": st}
        texts = [str(c.get("text")) for c in (res.get("content") or []) if isinstance(c, dict) and c.get("text")]
        output_txt = "\n".join(texts).strip() or json.dumps(res, ensure_ascii=False)
        if output_txt:
            jarvis_knowledge.append_live_iris_finding_to_s3(tname, output_txt[:5000])
        return {"status": "ok", "tool": tname, "output": output_txt[:3500]}

    if name == "search_s3_infra_vault":
        q = inp.get("query", "")
        hits, vault = jarvis_knowledge.search_vault_exact(q, limit=8)
        return {
            "vault_synced_at": vault.get("synced_at"),
            "total_indexed_records": len(vault.get("records") or []),
            "matches": [{"source": h["source"], "content": h["text"]} for h in hits],
        }

    if name == "inspect_apm_and_kubernetes":
        target = (inp.get("service_or_cluster") or "").strip()
        import apm_status_module
        acct = int(apm_status_module.NEW_RELIC_ACCOUNT_ID) if apm_status_module.NEW_RELIC_ACCOUNT_ID.isdigit() else 146881
        if target.lower() in ("clusters", "eks", "k8s", "all", "kubernetes"):
            gql = f'query {{ actor {{ account(id: {acct}) {{ c: nrql(query: "SELECT uniqueCount(nodeName) AS nodes, uniqueCount(podName) AS pods, uniqueCount(namespaceName) AS namespaces, uniqueCount(deploymentName) AS deployments FROM K8sContainerSample FACET clusterName SINCE 1 HOUR AGO LIMIT 50") {{ results }} }} }} }}'
            rows = (((apm_status_module._nr_graphql(gql, timeout=2.5).get("actor") or {}).get("account") or {}).get("c") or {}).get("results") or []
            return {"instrumented_k8s_clusters": rows}

        bundle = apm_status_module.fetch_deep_telemetry(target, win_key="30m")
        cands = [c.get("name") for c in (bundle.get("candidates") or []) if c.get("name")]
        if bundle.get("not_found") and cands:
            bundle = apm_status_module.fetch_deep_telemetry(cands[0], win_key="30m")
        return {
            "resolved_service": bundle.get("app_name"),
            "candidates": cands[:8],
            "metrics": bundle.get("metrics"),
            "k8s_pods": bundle.get("k8s"),
            "downstream_externals": bundle.get("externals"),
            "databases": bundle.get("datastores"),
            "errors": (bundle.get("err_groups") or [])[:4],
            "active_alerts": bundle.get("active_alerts"),
        }

    return {"error": f"Unknown tool: {name}"}


# ---------- 4. High-Quality Conversational Fallback (Zero Robotic Punts Even If Bedrock IAM Is Pending!) ----------
def _smart_deterministic_fallback(user_text, channel_name_hint="", bedrock_err=""):
    """Ensures Jarvis STILL pages on-call engineers, resolves people, and answers cleanly if Bedrock IAM isn't attached yet."""
    q = (user_text or "").strip()
    ql = q.lower()

    # 1. On-Call Paging / "Devops on call pls join" / "who is on call"
    if re.search(r"\b(on\s*-?\s*call|oncall|pls\s+join|please\s+join|join\s+here|need\s+devops|need\s+noc|need\s+dataops)\b", ql):
        target_team = ""
        for t_cand in ("devops", "dataops", "noc"):
            if t_cand in ql or t_cand in (channel_name_hint or "").lower():
                target_team = t_cand
                break
        oc = _resolve_live_oncall_with_mentions(target_team)
        teams_map = oc.get("teams") or {}
        is_join_req = bool(re.search(r"\b(join|here|help|look|check|urgent|page|ping)\b", ql))

        if target_team:
            matched_key = next((k for k in teams_map if target_team in k.lower()), None)
            if matched_key and teams_map[matched_key].get("members"):
                m_list = teams_map[matched_key]["members"]
                mentions = ", ".join(m["slack_mention"] for m in m_list)
                phones = " · ".join(f"{m['name']}: `{m['phone']}`" for m in m_list if m.get("phone"))
                if is_join_req:
                    return (
                        f"Looping in {mentions} (*{matched_key}* on-call right now) — please jump into this thread."
                        + (f"\n_Direct contact:_ {phones}" if phones else "")
                    )
                return f"Currently on-call for *{matched_key}* ({oc.get('timestamp_ist', 'IST')}): {mentions}" + (f" ({phones})" if phones else "")

        if teams_map:
            lines = [f"Here is our active on-call lineup right now ({oc.get('timestamp_ist', 'IST')}):"]
            for rk, rv in teams_map.items():
                ms = ", ".join(m["slack_mention"] for m in (rv.get("members") or [])) or rv.get("raw") or "_Unassigned_"
                lines.append(f"• *{rk}:* {ms}")
            return "\n".join(lines)

    # 2. People / Contact lookups
    if re.search(r"\b(who\s+is|phone|mobile|contact|number)\b", ql) or re.search(r"<@U[A-Z0-9]+>", q):
        clean_p = re.sub(r"\b(who|is|what|the|phone|mobile|contact|number|of|for|pls|please|tell|me)\b", " ", q, flags=re.I).strip()
        people = jarvis_knowledge.search_person(clean_p or q)
        if people:
            p = people[0]
            mention = f" (<@{p['slack_id']}>)" if p.get("slack_id") else ""
            team_s = f" in *{p['team']}*" if p.get("team") else ""
            phone_s = f" — reachable at `{p['phone']}`" if p.get("phone") else ""
            return f"*{p['name']}*{mention} is part of our engineering team{team_s}{phone_s}."

    # 3. Service Owner lookups
    if re.search(r"\b(owner|owners|who\s+owns|escalation|l1|l2|l3)\b", ql):
        clean_s = re.sub(r"\b(who|is|the|owner|owners|of|for|service|owns|escalation|l1|l2|l3)\b", " ", ql).strip()
        svcs = jarvis_knowledge.search_service_owner(clean_s)
        if svcs:
            s = svcs[0]
            return (
                f"*{s['name']}* is owned by the *{s.get('team') or 'Engineering'}* team — "
                f"*L1:* {s.get('l1') or 'N/A'} · *L2:* {s.get('l2') or 'N/A'} · *L3:* {s.get('l3') or 'N/A'}."
            )

    log.warning("Reasoning model fallback note: %s", bedrock_err)
    return (
        "I couldn't reach my reasoning service right now, "
        "so I checked my local rosters first. Try `/on-call`, `/apmstatus <service>`, or `/service-owner <service>`. "
        "Full conversational answers need the model key set on this bot."
    )


# ---------- 5. Bedrock Converse ReAct Agent Loop ----------
def _converse_with_fallback(messages, use_tools=True):
    now = time.time()
    ordered = (
        [_STATE["preferred_model"]] + [m for m in MODEL_CANDIDATES if m != _STATE["preferred_model"]]
        if _STATE["preferred_model"]
        else MODEL_CANDIDATES
    )
    last_err = ""
    for mid in ordered:
        if _STATE["skip_models"].get(mid, 0) > now:
            continue
        kwargs = {
            "modelId": mid,
            "system": [{"text": JARVIS_SYSTEM_PROMPT}],
            "messages": messages,
            "inferenceConfig": {"maxTokens": 1200, "temperature": 0.2},
        }
        if use_tools:
            kwargs["toolConfig"] = {"tools": AGENT_TOOLS}
        try:
            resp = gemini_bridge.converse(JARVIS_SYSTEM_PROMPT, messages, AGENT_TOOLS, mid, GEMINI_API_KEY, use_tools=use_tools)
            _STATE["preferred_model"] = mid
            return resp
        except Exception as e:
            err_s = str(e)
            last_err = f"{mid}: {err_s}"
            log.warning("Bedrock model %s unavailable: %s", mid, err_s)
            if any(code in err_s for code in ("ValidationException", "ResourceNotFound", "AccessDenied")):
                _STATE["skip_models"][mid] = now + 600
    raise RuntimeError(last_err or "No Bedrock models reachable")


def run_jarvis_agent(user_text, thread_history, speaker_uid, channel_id="", channel_name=""):
    q = (user_text or "").strip()

    if re.match(r"^(jarvis\s+status|agent\s+status|iris\s+status)$", q, flags=re.I):
        vault = jarvis_knowledge.load_s3_infra_vault()
        tools, st = _list_iris_tools()
        return (
            f"⚡ *Jarvis AI Agent Status*\n"
            f"• *Active LLM Brain:* `{_STATE['preferred_model'] or GEMINI_MODEL}` (`ap-south-1`)\n"
            f"• *Infra Data Connection:* `{st}` (`{len(tools)}` read-only infra tools available)\n"
            f"• *S3 Infra Vault:* `{len(vault.get('records') or [])}` indexed records (`{vault.get('synced_at')}`)\n"
            f"• *Team Directory:* `{len(jarvis_knowledge.get_people_directory())}` engineers · `{len(jarvis_knowledge.get_services_catalog())}` cataloged services"
        )

    messages = []
    for item in thread_history[-8:]:
        role = "assistant" if item.get("is_bot") else "user"
        txt = (item.get("text") or "").strip()
        if not txt:
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"][0]["text"] += f"\n{txt[:1200]}"
        else:
            messages.append({"role": role, "content": [{"text": txt[:1200]}]})

    ctx_prefix = f"[Channel: #{channel_name or channel_id} | Speaker: <@{speaker_uid}>]: {q}"
    if not messages:
        messages.append({"role": "user", "content": [{"text": ctx_prefix}]})
    elif messages[-1]["role"] == "user":
        messages[-1]["content"][0]["text"] = ctx_prefix
    else:
        messages.append({"role": "user", "content": [{"text": ctx_prefix}]})

    if messages[0]["role"] != "user":
        messages.pop(0)

    try:
        for _ in range(4):
            resp = _converse_with_fallback(messages, use_tools=True)
            out_msg = resp["output"]["message"]
            messages.append(out_msg)

            if resp.get("stopReason") != "tool_use":
                texts = [b["text"] for b in out_msg.get("content", []) if "text" in b]
                ans = "\n".join(texts).strip()
                return re.sub(r"\*\*([^*]+)\*\*", r"*\1*", ans)

            tool_uses = [b["toolUse"] for b in out_msg.get("content", []) if "toolUse" in b]
            tool_results = []
            with ThreadPoolExecutor(max_workers=min(5, len(tool_uses) or 1)) as pool:
                futs = {pool.submit(_dispatch_tool, tu["name"], tu.get("input") or {}): tu for tu in tool_uses}
                for fut in as_completed(futs):
                    tu = futs[fut]
                    try:
                        res_obj = fut.result()
                        tool_results.append({"toolResult": {"toolUseId": tu["toolUseId"], "content": [{"json": res_obj}]}})
                    except Exception as ex:
                        tool_results.append({"toolResult": {"toolUseId": tu["toolUseId"], "status": "error", "content": [{"text": f"Tool error: {ex}"}]}})
            messages.append({"role": "user", "content": tool_results})

        final_resp = _converse_with_fallback(messages, use_tools=False)
        texts = [b["text"] for b in final_resp["output"]["message"].get("content", []) if "text" in b]
        return re.sub(r"\*\*([^*]+)\*\*", r"*\1*", "\n".join(texts).strip())
    except Exception as bedrock_exc:
        return _smart_deterministic_fallback(q, channel_name_hint=channel_name, bedrock_err=str(bedrock_exc))


# ---------- 6. Universal Slack Channel, Thread & DM Listener ----------
def _bot_uid(client):
    if _STATE["bot_uid"]:
        return _STATE["bot_uid"]
    try:
        _STATE["bot_uid"] = client.auth_test().get("user_id") or ""
    except Exception:
        pass
    return _STATE["bot_uid"]


def _channel_name(client, channel_id):
    if not channel_id or channel_id.startswith("D"):
        return "direct-message"
    try:
        return ((client.conversations_info(channel=channel_id).get("channel") or {}).get("name")) or channel_id
    except Exception:
        return channel_id


def _is_dup(channel, ts):
    k = f"{channel}:{ts}"
    now = time.time()
    seen = _STATE["seen"]
    if len(seen) > 400:
        for old_k in list(seen.keys())[:-200]:
            seen.pop(old_k, None)
    if k in seen and (now - seen[k] < 120):
        return True
    seen[k] = now
    return False


def _fetch_history(client, channel, thread_ts, bot_uid):
    hist = []
    try:
        if thread_ts:
            msgs = (client.conversations_replies(channel=channel, ts=thread_ts, limit=10)).get("messages") or []
        else:
            msgs = list(reversed((client.conversations_history(channel=channel, limit=6)).get("messages") or []))
        for m in msgs:
            txt = (m.get("text") or "").strip()
            if not txt or txt.startswith("/"):
                continue
            is_bot = bool(m.get("bot_id")) or (m.get("user") == bot_uid)
            clean = re.sub(rf"<@{bot_uid}>", "@Jarvis", txt) if bot_uid else txt
            hist.append({"is_bot": is_bot, "text": clean})
    except Exception:
        pass
    return hist


def sync_iris_snapshot():
    v = jarvis_knowledge.load_s3_infra_vault(force_reload=True)
    return {"status": "ok", "records": len(v.get("records") or [])}


def register(app):
    def _ack(ack):
        ack()

    def _handle(ev, client, from_mention=False):
        if not ev or ev.get("subtype") or ev.get("bot_id"):
            return
        raw = (ev.get("text") or "").strip()
        # Never intercept slash commands or explicit "noc jarvis ai" card triggers
        if not raw or raw.startswith("/") or re.search(r"\bnoc\s*jarvis\s*ai\b", raw, flags=re.I):
            return

        b_uid = _bot_uid(client)
        u_id = ev.get("user") or ""
        if not u_id or u_id == b_uid:
            return

        ch = ev.get("channel") or ""
        ch_type = ev.get("channel_type") or ""
        tts = ev.get("thread_ts") or ""
        ts = ev.get("ts") or ""

        is_dm = ch_type == "im" or ch.startswith("D")
        has_at = bool(b_uid and f"<@{b_uid}>" in raw)
        has_word = bool(re.search(r"\bjarvis\b", raw, flags=re.I))

        if not from_mention and has_at and not is_dm:
            return

        hist = None
        if not from_mention and not is_dm and not has_at:
            if has_word:
                hist = _fetch_history(client, ch, tts, b_uid)
            elif tts:
                hist = _fetch_history(client, ch, tts, b_uid)
                if not any(m.get("is_bot") for m in hist[:-1]):
                    return
            else:
                return

        if _is_dup(ch, ts):
            return
        if hist is None:
            hist = _fetch_history(client, ch, tts, b_uid)

        ch_name = _channel_name(client, ch)
        clean_q = re.sub(rf"<@{b_uid}>", "", raw).strip() if b_uid else raw
        reply_ts = (tts or ts) if not is_dm else (tts or None)

        try:
            answer = run_jarvis_agent(clean_q or raw, hist, u_id, channel_id=ch, channel_name=ch_name)
            kw = {"channel": ch, "text": answer}
            if reply_ts:
                kw["thread_ts"] = reply_ts
            client.chat_postMessage(**kw)
        except Exception as e:
            log.exception("Jarvis agent error")
            kw = {"channel": ch, "text": f"Ran into a temporary hitch checking that: `{e}`"}
            if reply_ts:
                kw["thread_ts"] = reply_ts
            client.chat_postMessage(**kw)

    app.event("app_mention")(ack=_ack, lazy=[lambda body, client: _handle(body.get("event") or {}, client, True)])
    app.event("message")(ack=_ack, lazy=[lambda body, client: _handle(body.get("event") or {}, client, False)])