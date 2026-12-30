import os
import re
import hmac
import json
import time
import hashlib
import logging
from urllib.parse import quote
import boto3
from botocore.config import Config
import requests

log = logging.getLogger("gitlab_access_module")

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
SELF_FUNCTION_NAME = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "lk-jarvis-slack-bot")
SELF_FUNCTION_URL = os.environ.get(
    "JARVIS_SELF_FUNCTION_URL",
    "https://shmqexfyzm7dsdbq6w5waopfci0ycnhx.lambda-url.ap-south-1.on.aws",
).strip().rstrip("/")
SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "").strip()

GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
ACCESS_PROJECT = os.environ.get("GITLAB_ACCESS_PROJECT", "tech_infra/gitlab-access-automation").strip("/")
CONFIGURED_REF = os.environ.get("GITLAB_ACCESS_REF", "").strip()

CORE_HANDLED_VARS = {
    "ACTION",
    "USER_EMAIL",
    "EMAIL",
    "USER_NAME",
    "FULL_NAME",
    "NAME",
    "USERNAME",
    "GITLAB_USERNAME",
    "TARGET_TYPE",
    "RESOURCE_TYPE",
    "ACCESS_TYPE",
    "TARGET_PATH",
    "PROJECT_PATH",
    "GROUP_PATH",
    "REPO_PATH",
    "ROLE",
    "ACCESS_LEVEL",
    "ACCESS_LEVEL_ID",
    "DRY_RUN",
    "REQUESTED_BY",
    "REQUESTER",
    "SLACK_CHANNEL_ID",
    "GITLAB_URL",
    "GITLAB_ADMIN_TOKEN",
    "SLACK_BOT_TOKEN",
}

_HTTP = requests.Session()
_LAMBDA = None
_CACHE = {
    "spec": None,
    "spec_ts": 0,
    "minted_trigger_token": "",
}


def _lambda_client():
    global _LAMBDA
    if _LAMBDA is None:
        _LAMBDA = boto3.client(
            "lambda",
            region_name=AWS_REGION,
            config=Config(connect_timeout=0.8, read_timeout=1.5, retries={"max_attempts": 0}),
        )
    return _LAMBDA


def _api_tokens():
    candidates = [
        os.environ.get("GITLAB_ACCESS_TOKEN", "").strip(),
        os.environ.get("GITLAB_AUTOMATION_TOKEN", "").strip(),
        os.environ.get("GITLAB_TOKEN", "").strip(),
        os.environ.get("GITLAB_ACCESS_TRIGGER_TOKEN", "").strip(),
    ]
    out, seen = [], set()
    for t in candidates:
        if t and not t.startswith("glptt-") and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _configured_trigger_token():
    t = os.environ.get("GITLAB_ACCESS_TRIGGER_TOKEN", "").strip()
    if t and not t.startswith("glpat-"):
        return t
    return _CACHE["minted_trigger_token"]


def _gl_api(method: str, path: str, params=None, json_body=None, timeout=(1.8, 4.5)):
    tokens = _api_tokens()
    if not tokens:
        raise RuntimeError("No GitLab API token (`GITLAB_ACCESS_TOKEN` / `GITLAB_TOKEN`) configured in Lambda.")
    url = f"{GITLAB_BASE}/api/v4/{path.lstrip('/')}"
    last_resp = None
    for tok in tokens:
        r = _HTTP.request(
            method,
            url,
            headers={"PRIVATE-TOKEN": tok, "Content-Type": "application/json"},
            params=params,
            json=json_body,
            timeout=timeout,
        )
        last_resp = r
        if r.status_code not in (401, 403, 404):
            return r, tok
    return last_resp, tokens[0]


def _parse_ci_yaml_text(ci_text: str) -> dict:
    parsed_vars = {}
    rule_exprs = []
    local_includes = []

    for m_inc in re.finditer(r'local:\s*["\']?([^"\'\s\n]+)["\']?', ci_text):
        local_includes.append(m_inc.group(1).strip().lstrip("/"))

    try:
        import yaml  # type: ignore
        doc = yaml.safe_load(ci_text) or {}
        if isinstance(doc, dict):
            raw_vars = doc.get("variables") or {}
            if isinstance(raw_vars, dict):
                for k, v in raw_vars.items():
                    if isinstance(v, dict):
                        opts = v.get("options") or []
                        parsed_vars[str(k)] = {
                            "default": "" if v.get("value") is None else str(v.get("value")),
                            "options": [str(x) for x in opts] if isinstance(opts, list) else [],
                            "description": str(v.get("description") or ""),
                        }
                    else:
                        parsed_vars[str(k)] = {"default": "" if v is None else str(v), "options": [], "description": ""}

            wf = doc.get("workflow")
            if isinstance(wf, dict) and isinstance(wf.get("rules"), list):
                for r in wf["rules"]:
                    if isinstance(r, dict) and r.get("if"):
                        rule_exprs.append(str(r["if"]))

            for k, v in doc.items():
                if k in ("stages", "variables", "workflow", "include", "default"):
                    continue
                if isinstance(v, dict) and isinstance(v.get("rules"), list):
                    for r in v["rules"]:
                        if isinstance(r, dict) and r.get("if"):
                            rule_exprs.append(str(r["if"]))
            return {"variables": parsed_vars, "rules": rule_exprs, "local_includes": local_includes}
    except Exception:
        pass

    for m_if in re.finditer(r'-\s*if:\s*(.+)$', ci_text, flags=re.M):
        val = m_if.group(1).strip()
        if (val.startswith("'") and val.endswith("'")) or (val.startswith('"') and val.endswith('"')):
            val = val[1:-1]
        rule_exprs.append(val)

    lines = ci_text.splitlines()
    in_vars = False
    curr_var = None
    in_opts_list = False
    var_indent = None

    for ln in lines:
        raw_strip = ln.strip()
        if not raw_strip or raw_strip.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip(" "))

        if indent == 0:
            in_vars = bool(re.match(r"^variables:\s*$", raw_strip))
            curr_var = None
            in_opts_list = False
            var_indent = None
            continue

        if not in_vars:
            continue

        if var_indent is None and re.match(r"^[A-Za-z_][A-Za-z0-9_]*:\s*", raw_strip):
            var_indent = indent

        if var_indent is not None and indent == var_indent:
            m_var = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", raw_strip)
            if m_var:
                curr_var = m_var.group(1)
                rest = m_var.group(2).strip().strip('"').strip("'")
                parsed_vars[curr_var] = {"default": rest, "options": [], "description": ""}
                in_opts_list = False
            continue

        if curr_var and var_indent is not None and indent > var_indent:
            if in_opts_list and raw_strip.startswith("-"):
                opt_item = raw_strip[1:].strip().strip('"').strip("'")
                if opt_item:
                    parsed_vars[curr_var]["options"].append(opt_item)
                continue
            if ":" in raw_strip and not raw_strip.startswith("-"):
                in_opts_list = False
                k_sub, v_sub = raw_strip.split(":", 1)
                k_sub, v_sub = k_sub.strip(), v_sub.strip()
                if k_sub == "value":
                    parsed_vars[curr_var]["default"] = v_sub.strip('"').strip("'")
                elif k_sub == "description":
                    parsed_vars[curr_var]["description"] = v_sub.strip('"').strip("'")
                elif k_sub == "options":
                    if v_sub.startswith("[") and v_sub.endswith("]"):
                        opts = [x.strip().strip('"').strip("'") for x in v_sub[1:-1].split(",") if x.strip()]
                        parsed_vars[curr_var]["options"] = opts
                    elif not v_sub:
                        in_opts_list = True

    return {"variables": parsed_vars, "rules": rule_exprs, "local_includes": local_includes}


def _fetch_full_ci_for_ref(pid: int, ref_name: str, default_br: str) -> dict:
    cr, _ = _gl_api(
        "GET",
        f"projects/{pid}/repository/files/{quote('.gitlab-ci.yml', safe='')}/raw",
        params={"ref": ref_name},
    )
    if cr.status_code != 200 or not cr.text:
        return {}

    raw_ci = cr.text
    parsed = _parse_ci_yaml_text(raw_ci)
    merged_vars = dict(parsed["variables"])
    merged_rules = list(parsed["rules"])

    for inc_path in parsed.get("local_includes", [])[:4]:
        ir, _ = _gl_api(
            "GET",
            f"projects/{pid}/repository/files/{quote(inc_path, safe='')}/raw",
            params={"ref": ref_name},
        )
        if ir.status_code == 200 and ir.text:
            inc_parsed = _parse_ci_yaml_text(ir.text)
            for k, v in inc_parsed["variables"].items():
                merged_vars.setdefault(k, v)
            merged_rules.extend(inc_parsed["rules"])

    blob = "\n".join(merged_rules)
    allows_trigger = ('"trigger"' in blob or "'trigger'" in blob or "pipeline" in blob or not merged_rules)
    allows_api = ('"api"' in blob or "'api'" in blob)
    pinned = re.findall(r'\$CI_COMMIT_(?:BRANCH|REF_NAME)\s*==\s*["\']([^"\']+)["\']', blob)
    if "$CI_DEFAULT_BRANCH" in blob and default_br not in pinned:
        pinned.append(default_br)
    rule_vars = sorted(
        set(
            v
            for v in re.findall(r"\$([A-Z][A-Z0-9_]{1,40})\b", blob)
            if not v.startswith("CI_") and not v.startswith("GITLAB_")
        )
    )
    return {
        "ref": ref_name,
        "raw": raw_ci[:3500],
        "variables": merged_vars,
        "rules": merged_rules,
        "allows_trigger": allows_trigger,
        "allows_api": allows_api,
        "pinned_branches": pinned,
        "rule_vars": rule_vars,
    }


def discover_live_pipeline_spec(force_refresh=False) -> dict:
    now = time.time()
    if not force_refresh and _CACHE["spec"] and (now - _CACHE["spec_ts"] < 60):
        return _CACHE["spec"]

    enc_proj = quote(ACCESS_PROJECT, safe="")
    spec = {
        "project_id": None,
        "default_branch": "main",
        "active_ref": CONFIGURED_REF or "main",
        "branches_by_recency": [],
        "ci_by_ref": {},
        "variables": {},
        "rules": [],
        "allows_trigger": True,
        "allows_api": False,
        "pinned_branches": [],
        "rule_vars": [],
        "ci_raw_excerpt": "",
    }

    try:
        pr, _ = _gl_api("GET", f"projects/{enc_proj}")
        if pr.status_code == 200:
            p_obj = pr.json() or {}
            pid = p_obj.get("id")
            default_br = p_obj.get("default_branch") or "main"
            spec["project_id"] = pid
            spec["default_branch"] = default_br

            br_r, _ = _gl_api("GET", f"projects/{pid}/repository/branches", params={"per_page": 20})
            branches = br_r.json() if br_r.status_code == 200 and isinstance(br_r.json(), list) else []
            branches_sorted = sorted(
                branches,
                key=lambda b: ((b.get("commit") or {}).get("committed_date") or ""),
                reverse=True,
            )
            spec["branches_by_recency"] = [
                {
                    "name": b.get("name"),
                    "committed_date": (b.get("commit") or {}).get("committed_date"),
                    "title": (b.get("commit") or {}).get("title"),
                }
                for b in branches_sorted
                if b.get("name")
            ]
            branch_names = [b["name"] for b in spec["branches_by_recency"]]

            refs_to_inspect = []
            for r_cand in (
                ([branch_names[0]] if branch_names else [])
                + [default_br]
                + ([CONFIGURED_REF] if CONFIGURED_REF and (not branch_names or CONFIGURED_REF in branch_names) else [])
                + branch_names[:3]
            ):
                if r_cand and r_cand not in refs_to_inspect:
                    refs_to_inspect.append(r_cand)

            ci_by_ref = {}
            for r_name in refs_to_inspect[:4]:
                info = _fetch_full_ci_for_ref(pid, r_name, default_br)
                if info:
                    ci_by_ref[r_name] = info
            spec["ci_by_ref"] = ci_by_ref

            chosen_ref = default_br if default_br in ci_by_ref else (next(iter(ci_by_ref.keys()), default_br))
            if branch_names and branch_names[0] in ci_by_ref:
                newest_name = branch_names[0]
                newest_ci = ci_by_ref[newest_name]
                if newest_ci["pinned_branches"] and newest_ci["pinned_branches"][0] in ci_by_ref:
                    chosen_ref = newest_ci["pinned_branches"][0]
                else:
                    chosen_ref = newest_name

            if chosen_ref in ci_by_ref:
                active_ci = ci_by_ref[chosen_ref]
                spec["active_ref"] = chosen_ref
                spec["variables"] = active_ci["variables"]
                spec["rules"] = active_ci["rules"]
                spec["allows_trigger"] = active_ci["allows_trigger"]
                spec["allows_api"] = active_ci["allows_api"]
                spec["pinned_branches"] = active_ci["pinned_branches"]
                spec["rule_vars"] = active_ci["rule_vars"]
                spec["ci_raw_excerpt"] = active_ci["raw"]

            if not _configured_trigger_token() and pid:
                tr_list, _ = _gl_api("GET", f"projects/{pid}/triggers")
                if tr_list.status_code == 200 and isinstance(tr_list.json(), list):
                    for t_obj in tr_list.json():
                        tok_val = (t_obj.get("token") or "").strip()
                        if tok_val and len(tok_val) >= 12 and "*" not in tok_val:
                            _CACHE["minted_trigger_token"] = tok_val
                            break
                if not _configured_trigger_token():
                    tr_create, _ = _gl_api(
                        "POST",
                        f"projects/{pid}/triggers",
                        json_body={"description": "jarvis-slack-access-automation"},
                    )
                    if tr_create.status_code in (200, 201):
                        tok_val = ((tr_create.json() or {}).get("token") or "").strip()
                        if tok_val:
                            _CACHE["minted_trigger_token"] = tok_val
    except Exception as e:
        log.warning("Live pipeline spec discovery note: %s", e)

    _CACHE["spec"] = spec
    _CACHE["spec_ts"] = now
    return spec


def _clean_target_path(raw_path: str) -> str:
    s = (raw_path or "").strip()
    if s.startswith("<") and ">" in s:
        s = s[1:s.index(">")].split("|", 1)[0].strip()
    if "gitlab.lenskart.com/" in s:
        s = s.split("gitlab.lenskart.com/", 1)[1].split("/-/", 1)[0]
    if s.endswith(".git"):
        s = s[:-4]
    return s.strip().strip("/")


def _autodetect_target_type(clean_path: str, user_selected: str) -> str:
    if not clean_path:
        return user_selected or "project"
    enc = quote(clean_path, safe="")
    try:
        if user_selected == "project":
            pr, _ = _gl_api("GET", f"projects/{enc}")
            if pr.status_code == 200:
                return "project"
            gr, _ = _gl_api("GET", f"groups/{enc}")
            if gr.status_code == 200:
                return "group"
        else:
            gr, _ = _gl_api("GET", f"groups/{enc}")
            if gr.status_code == 200:
                return "group"
            pr, _ = _gl_api("GET", f"projects/{enc}")
            if pr.status_code == 200:
                return "project"
    except Exception:
        pass
    if "/" not in clean_path:
        return "group"
    return user_selected or "project"


def _align_option_value(val: str, allowed_options: list) -> str:
    if not allowed_options or val in allowed_options:
        return val
    norm_val = re.sub(r"[-_\s]+", "", val.lower())
    for opt in allowed_options:
        if re.sub(r"[-_\s]+", "", opt.lower()) == norm_val:
            return opt
    first_word = re.split(r"[-_\s]+", val.lower())[0]
    for opt in allowed_options:
        if re.split(r"[-_\s]+", opt.lower())[0] == first_word:
            return opt
    return allowed_options[0]


def _build_vars_for_ref_ci(
    ref_ci: dict,
    action: str,
    user_email: str,
    user_name: str,
    username: str,
    verified_type: str,
    clean_path: str,
    role: str,
    dry_run: str,
    requested_by: str,
    slack_channel_id: str,
    extra_vars: dict,
):
    ci_vars = ref_ci.get("variables") or {}
    final_vars = {}
    for k, meta in ci_vars.items():
        if meta.get("default") != "" and k not in ("GITLAB_ADMIN_TOKEN", "SLACK_BOT_TOKEN"):
            final_vars[k] = str(meta["default"])

    action_aligned = _align_option_value(action, (ci_vars.get("ACTION") or {}).get("options") or [])
    role_opts = (ci_vars.get("ROLE") or ci_vars.get("ACCESS_LEVEL") or {}).get("options") or []
    role_aligned = _align_option_value(role, role_opts)
    type_opts = (ci_vars.get("TARGET_TYPE") or ci_vars.get("RESOURCE_TYPE") or {}).get("options") or []
    type_aligned = _align_option_value(verified_type, type_opts)
    dry_opts = (ci_vars.get("DRY_RUN") or {}).get("options") or []
    dry_aligned = _align_option_value(dry_run, dry_opts)

    role_num = {"guest": "10", "reporter": "20", "developer": "30", "maintainer": "40", "owner": "50"}

    final_vars.update({
        "ACTION": action_aligned,
        "USER_EMAIL": user_email,
        "USER_NAME": user_name,
        "USERNAME": username,
        "TARGET_TYPE": type_aligned,
        "TARGET_PATH": clean_path,
        "ROLE": role_aligned,
        "DRY_RUN": dry_aligned,
        "REQUESTED_BY": requested_by,
        "SLACK_CHANNEL_ID": slack_channel_id,
    })

    aliases = {
        "EMAIL": user_email,
        "FULL_NAME": user_name,
        "NAME": user_name,
        "GITLAB_USERNAME": username,
        "RESOURCE_TYPE": type_aligned,
        "ACCESS_TYPE": type_aligned,
        "PROJECT_PATH": clean_path,
        "GROUP_PATH": clean_path,
        "REPO_PATH": clean_path,
        "ACCESS_LEVEL": role_aligned,
        "ACCESS_LEVEL_ID": role_num.get(role_aligned.lower(), "30"),
        "REQUESTER": requested_by,
    }
    referenced = set(ci_vars.keys()) | set(ref_ci.get("rule_vars") or [])
    for ak, av in aliases.items():
        if ak in referenced:
            final_vars[ak] = av

    if extra_vars:
        for ek, ev in extra_vars.items():
            if ev is not None and str(ev).strip() != "":
                final_vars[str(ek)] = str(ev).strip()

    rules_blob = "\n".join(ref_ci.get("rules") or [])
    for m_req in re.finditer(r'\$([A-Z][A-Z0-9_]{1,40})\s*==\s*["\']([^"\']+)["\']', rules_blob):
        rk, rv = m_req.group(1), m_req.group(2)
        if not rk.startswith("CI_") and rk not in final_vars:
            final_vars[rk] = rv

    return final_vars, action_aligned, type_aligned


def trigger_access_pipeline(
    action: str,
    user_email: str,
    user_name: str,
    username: str,
    target_type: str,
    target_path: str,
    role: str,
    dry_run: str,
    requested_by: str,
    slack_channel_id: str,
    extra_vars: dict = None,
):
    spec = discover_live_pipeline_spec(force_refresh=True)
    clean_path = _clean_target_path(target_path)
    verified_type = _autodetect_target_type(clean_path, target_type)

    ci_by_ref = spec.get("ci_by_ref") or {}
    refs_order = []
    for r_cand in (
        list(spec.get("pinned_branches") or [])
        + [spec.get("active_ref"), spec.get("default_branch")]
        + [b["name"] for b in (spec.get("branches_by_recency") or [])[:3]]
        + [CONFIGURED_REF, "main"]
    ):
        if r_cand and r_cand not in refs_order:
            refs_order.append(r_cand)

    trig_tok = _configured_trigger_token()
    api_toks = _api_tokens()
    enc_proj = quote(ACCESS_PROJECT, safe="")
    attempt_errors = []

    for ref_try in refs_order[:4]:
        ref_ci = ci_by_ref.get(ref_try) or spec
        final_vars, action_aligned, type_aligned = _build_vars_for_ref_ci(
            ref_ci,
            action,
            user_email,
            user_name,
            username,
            verified_type,
            clean_path,
            role,
            dry_run,
            requested_by,
            slack_channel_id,
            extra_vars or {},
        )

        modes_order = (
            ["api", "trigger"]
            if (ref_ci.get("allows_api") and not ref_ci.get("allows_trigger"))
            else ["trigger", "api"]
        )

        for mode in modes_order:
            if mode == "trigger":
                if not trig_tok:
                    continue
                url = f"{GITLAB_BASE}/api/v4/projects/{enc_proj}/trigger/pipeline"
                form_data = {"token": trig_tok, "ref": ref_try}
                for k, v in final_vars.items():
                    form_data[f"variables[{k}]"] = str(v)
                resp = _HTTP.post(url, data=form_data, timeout=(2.0, 8.0))
            else:
                if not api_toks:
                    continue
                url = f"{GITLAB_BASE}/api/v4/projects/{enc_proj}/pipeline"
                payload = {
                    "ref": ref_try,
                    "variables": [{"key": k, "value": str(v)} for k, v in final_vars.items()],
                }
                resp = _HTTP.post(
                    url,
                    headers={"PRIVATE-TOKEN": api_toks[0], "Content-Type": "application/json"},
                    json=payload,
                    timeout=(2.0, 8.0),
                )

            if resp.status_code in (200, 201):
                out = resp.json()
                out["_used_ref"] = ref_try
                out["_used_mode"] = mode
                out["_verified_target_type"] = type_aligned
                out["_clean_target_path"] = clean_path
                out["_aligned_action"] = action_aligned
                return out

            attempt_errors.append(f"`{mode}` on `{ref_try}` -> HTTP {resp.status_code}: `{(resp.text or '')[:180]}`")

    rules_hint = "\n".join(f"• `{r}`" for r in (spec.get("rules") or [])[:6]) or "_No explicit rules parsed_"
    raise RuntimeError(
        "GitLab rejected pipeline creation across tested branches/sources:\n"
        + "\n".join(f"• {e}" for e in attempt_errors[:4])
        + f"\n*Active `.gitlab-ci.yml` rules on `{spec.get('active_ref')}`:*\n{rules_hint}"
    )


def _resolve_slack_profile(client, user_id):
    try:
        info = client.users_info(user=user_id) or {}
        u = info.get("user") or {}
        prof = u.get("profile") or {}
        email = (prof.get("email") or "").strip().lower()
        name = (prof.get("real_name") or prof.get("display_name") or u.get("name") or "").strip()
        username = email.split("@")[0] if "@" in email else (u.get("name") or "").strip().lower()
        return email, name, username
    except Exception as e:
        log.warning("Slack profile lookup skipped for %s: %s", user_id, e)
        return "", "", ""


def _deliver_slack_msg(client, origin_ch, rurl, actor_uid, text):
    if origin_ch and not origin_ch.startswith("D"):
        try:
            client.chat_postMessage(channel=origin_ch, text=text)
            return
        except Exception as e:
            log.info("Channel post to %s skipped (%s), using response_url / DM", origin_ch, e)

    if rurl and rurl.startswith("https://hooks.slack.com"):
        try:
            r = _HTTP.post(rurl, json={"response_type": "ephemeral", "replace_original": False, "text": text}, timeout=(1.2, 3.0))
            if r.status_code == 200:
                return
        except Exception:
            pass

    if actor_uid:
        try:
            dm_id = ((client.conversations_open(users=actor_uid).get("channel") or {}).get("id")) or ""
            if dm_id:
                client.chat_postMessage(channel=dm_id, text=text)
        except Exception as dm_err:
            log.error("DM fallback failed for %s: %s", actor_uid, dm_err)


def _dispatch_access_async(payload: dict, slack_client):
    event_obj = {"source": "jarvis.gitlab_access_async", **payload}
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

    handle_async_gitlab_access_event(event_obj, slack_client)


def _build_loading_shell_modal(meta_str: str):
    return {
        "type": "modal",
        "callback_id": "gitlab_access_submit",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "GitLab Access"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "⏳ *Syncing latest `gitlab-access-automation` pipeline schema…*"},
            }
        ],
    }


def _make_select_options(opts: list, default_val: str, friendly_map: dict = None):
    friendly_map = friendly_map or {}
    slack_opts = []
    init_opt = None
    for o in opts[:25]:
        lbl = friendly_map.get(o, o.replace("-", " ").replace("_", " ").title())[:70]
        item = {"text": {"type": "plain_text", "text": lbl or o}, "value": o}
        slack_opts.append(item)
        if o.lower() == (default_val or "").lower():
            init_opt = item
    if not init_opt and slack_opts:
        init_opt = slack_opts[0]
    return slack_opts, init_opt


def _build_dynamic_modal(meta_str: str, email: str, name: str, username: str, prefill_path: str = "", prefill_jira: str = ""):
    spec = discover_live_pipeline_spec(force_refresh=False)
    ci_vars = spec.get("variables") or {}
    rule_vars = set(spec.get("rule_vars") or [])

    act_opts_raw = (ci_vars.get("ACTION") or {}).get("options") or ["grant-access", "revoke-access", "audit-access"]
    act_opts, act_init = _make_select_options(act_opts_raw, act_opts_raw[0])

    type_opts_raw = (ci_vars.get("TARGET_TYPE") or ci_vars.get("RESOURCE_TYPE") or {}).get("options") or ["project", "group"]
    type_opts, type_init = _make_select_options(
        type_opts_raw,
        "project" if "project" in type_opts_raw else type_opts_raw[0],
        {"project": "Project (Repository)", "group": "Group / Subgroup"},
    )

    role_opts_raw = (ci_vars.get("ROLE") or ci_vars.get("ACCESS_LEVEL") or {}).get("options") or ["guest", "reporter", "developer", "maintainer"]
    role_opts, role_init = _make_select_options(role_opts_raw, "developer")

    dry_opts_raw = (ci_vars.get("DRY_RUN") or {}).get("options") or ["false", "true"]
    dry_opts, dry_init = _make_select_options(
        dry_opts_raw,
        "false",
        {"false": "Apply Changes Live (DRY_RUN=false)", "true": "Preview Only (DRY_RUN=true)"},
    )

    blocks = [
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"🔗 Synced with `{ACCESS_PROJECT}` (`{spec.get('active_ref', 'main')}`) · Target type (`group` vs `project`) is auto-verified.",
                }
            ],
        },
        {
            "type": "input",
            "block_id": "gla_action_blk",
            "label": {"type": "plain_text", "text": "Action"},
            "element": {"type": "static_select", "action_id": "action_sel", "initial_option": act_init, "options": act_opts},
        },
        {
            "type": "input",
            "block_id": "gla_email_blk",
            "label": {"type": "plain_text", "text": "User Email"},
            "element": {"type": "plain_text_input", "action_id": "email_in", "initial_value": email, "placeholder": {"type": "plain_text", "text": "engineer@lenskart.com"}},
        },
        {
            "type": "input",
            "block_id": "gla_name_blk",
            "label": {"type": "plain_text", "text": "Full Display Name"},
            "element": {"type": "plain_text_input", "action_id": "name_in", "initial_value": name, "placeholder": {"type": "plain_text", "text": "Engineer Name"}},
        },
        {
            "type": "input",
            "block_id": "gla_user_blk",
            "label": {"type": "plain_text", "text": "GitLab Username"},
            "element": {"type": "plain_text_input", "action_id": "user_in", "initial_value": username, "placeholder": {"type": "plain_text", "text": "firstname.lastname"}},
        },
        {
            "type": "input",
            "block_id": "gla_type_blk",
            "label": {"type": "plain_text", "text": "Target Type"},
            "element": {"type": "static_select", "action_id": "type_sel", "initial_option": type_init, "options": type_opts},
        },
        {
            "type": "input",
            "block_id": "gla_path_blk",
            "label": {"type": "plain_text", "text": "Target Group or Project Path / URL"},
            "element": {"type": "plain_text_input", "action_id": "path_in", "initial_value": prefill_path, "placeholder": {"type": "plain_text", "text": "e.g. tech_infra or tech_infra/my-app"}},
        },
        {
            "type": "input",
            "block_id": "gla_role_blk",
            "label": {"type": "plain_text", "text": "Role / Access Level"},
            "element": {"type": "static_select", "action_id": "role_sel", "initial_option": role_init, "options": role_opts},
        },
        {
            "type": "input",
            "block_id": "gla_dry_blk",
            "label": {"type": "plain_text", "text": "Execution Mode (DRY_RUN)"},
            "element": {"type": "static_select", "action_id": "dry_sel", "initial_option": dry_init, "options": dry_opts},
        },
    ]

    extra_keys = [k for k in ci_vars.keys() if k not in CORE_HANDLED_VARS]
    for rk in rule_vars:
        if rk not in CORE_HANDLED_VARS and rk not in extra_keys:
            extra_keys.append(rk)

    for ek in extra_keys[:6]:
        vmeta = ci_vars.get(ek) or {"default": "", "options": [], "description": ""}
        label_txt = (vmeta.get("description") or ek.replace("_", " ").title())[:70]
        is_required_by_rule = ek in rule_vars
        blk_id = f"gla_extra__{ek}"
        if vmeta.get("options"):
            e_opts, e_init = _make_select_options(vmeta["options"], vmeta.get("default") or vmeta["options"][0])
            blocks.append({
                "type": "input",
                "block_id": blk_id,
                "optional": not is_required_by_rule,
                "label": {"type": "plain_text", "text": f"{ek}: {label_txt}"[:75]},
                "element": {"type": "static_select", "action_id": "extra_sel", "initial_option": e_init, "options": e_opts},
            })
        else:
            init_v = prefill_jira if ("JIRA" in ek or "TICKET" in ek) and prefill_jira else (vmeta.get("default") or "")
            blocks.append({
                "type": "input",
                "block_id": blk_id,
                "optional": not is_required_by_rule,
                "label": {"type": "plain_text", "text": f"{ek} ({label_txt})"[:75] if label_txt != ek else ek},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "extra_in",
                    "initial_value": init_v,
                    "placeholder": {"type": "plain_text", "text": f"Enter {ek}"},
                },
            })

    return {
        "type": "modal",
        "callback_id": "gitlab_access_submit",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "GitLab Access"},
        "submit": {"type": "plain_text", "text": "Run Pipeline"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": blocks,
    }


def handle_async_gitlab_access_event(event: dict, slack_client):
    task = event.get("task")

    if task == "diagnose":
        spec = discover_live_pipeline_spec(force_refresh=True)
        tok = _configured_trigger_token()
        return {
            "ok": True,
            "project": ACCESS_PROJECT,
            "project_id": spec.get("project_id"),
            "default_branch": spec.get("default_branch"),
            "active_ref": spec.get("active_ref"),
            "recent_branches": (spec.get("branches_by_recency") or [])[:5],
            "allows_trigger": spec.get("allows_trigger"),
            "allows_api": spec.get("allows_api"),
            "pinned_branches": spec.get("pinned_branches"),
            "rule_vars": spec.get("rule_vars"),
            "variables": spec.get("variables"),
            "rules": spec.get("rules"),
            "resolved_trigger_token": tok,
            "has_glptt_trigger_token": bool(tok),
            "ci_raw_excerpt": spec.get("ci_raw_excerpt", "")[:1800],
        }

    if task == "hydrate_modal":
        vid = event.get("view_id") or ""
        uid = event.get("uid") or ""
        meta_str = event.get("meta_str") or ""
        prefill_path = event.get("prefill_path") or ""
        prefill_jira = event.get("prefill_jira") or ""
        if vid:
            email, name, username = _resolve_slack_profile(slack_client, uid)
            slack_client.views_update(
                view_id=vid,
                view=_build_dynamic_modal(meta_str, email, name, username, prefill_path, prefill_jira),
            )
        return {"ok": True, "hydrated": vid}

    if task == "submit_access":
        uid = event.get("uid") or ""
        actor_name = event.get("actor_name") or uid
        origin_ch = event.get("origin_ch") or ""
        rurl = event.get("rurl") or ""

        callback_ch = origin_ch
        if not callback_ch or callback_ch.startswith("D"):
            try:
                dm_res = slack_client.conversations_open(users=uid)
                dm_id = ((dm_res.get("channel") or {}).get("id")) or ""
                if dm_id:
                    callback_ch = dm_id
            except Exception:
                pass

        try:
            pip = trigger_access_pipeline(
                action=event.get("action", "grant-access"),
                user_email=event.get("email", ""),
                user_name=event.get("name", ""),
                username=event.get("username", ""),
                target_type=event.get("target_type", "project"),
                target_path=event.get("target_path", ""),
                role=event.get("role", "developer"),
                dry_run=event.get("dry_run", "false"),
                requested_by=actor_name,
                slack_channel_id=callback_ch,
                extra_vars=event.get("extra_vars") or {},
            )
            pid = pip.get("id")
            web_url = pip.get("web_url") or f"{GITLAB_BASE}/{ACCESS_PROJECT}/-/pipelines/{pid}"
            dry_v = str(event.get("dry_run", "false")).lower()
            mode_lbl = "Preview (`DRY_RUN=true`)" if dry_v == "true" else "Live Apply (`DRY_RUN=false`)"
            v_type = pip.get("_verified_target_type") or event.get("target_type")
            c_path = pip.get("_clean_target_path") or event.get("target_path")
            u_ref = pip.get("_used_ref") or "main"

            msg = (
                f":key: *GitLab Access Automation Triggered*\n"
                f"• *Action:* `{pip.get('_aligned_action') or event.get('action')}`  ·  *Mode:* {mode_lbl}\n"
                f"• *User:* `{event.get('name')}` (`{event.get('email')}` / `{event.get('username')}`)\n"
                f"• *Target:* `{v_type}` → `{c_path}` (*{event.get('role')}*)\n"
                f"• *Pipeline:* <{web_url}|#{pid}> (`{u_ref}`) _(requested by <@{uid}>)_"
            )
            _deliver_slack_msg(slack_client, origin_ch, rurl, uid, msg)
            return {"ok": True, "pipeline_id": pid, "web_url": web_url}
        except Exception as e:
            log.exception("/gitlab-access pipeline trigger failed")
            _deliver_slack_msg(slack_client, origin_ch, rurl, uid, f":warning: *GitLab Access Trigger Failed:* {e}")
            return {"ok": False, "error": str(e)}

    return {"ok": False, "error": f"Unknown task {task}"}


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


def register(app):
    @app.command("/gitlab-access")
    def _cmd_gitlab_access(ack, body, command, client, respond):
        ack()
        uid = command.get("user_id") or ""
        ch = command.get("channel_id") or ""
        rurl = command.get("response_url") or ""
        raw = (command.get("text") or "").strip()

        jm = re.search(r"\b([A-Z][A-Z0-9]{1,11}-\d{1,7})\b", raw.upper())
        prefill_jira = jm.group(1) if jm else ""
        tokens = [t for t in raw.split() if not (jm and jm.group(1) in t.upper())]
        prefill_path = _clean_target_path(tokens[0]) if tokens else ""

        trig = body.get("trigger_id") or ""
        if not trig or trig == "CLI_SYNTHETIC_TEST":
            return

        meta_str = _encode_meta(ch, rurl)
        try:
            opened = client.views_open(trigger_id=trig, view=_build_loading_shell_modal(meta_str))
            vid = ((opened.get("view") or {}).get("id")) or ""
            if vid:
                _dispatch_access_async(
                    {
                        "task": "hydrate_modal",
                        "view_id": vid,
                        "uid": uid,
                        "meta_str": meta_str,
                        "prefill_path": prefill_path,
                        "prefill_jira": prefill_jira,
                    },
                    client,
                )
        except Exception as e:
            log.exception("/gitlab-access modal open failed")
            if rurl.startswith("https://hooks.slack.com"):
                respond(text=f":warning: Could not open `/gitlab-access` modal: `{e}`", response_type="ephemeral")

    @app.view("gitlab_access_submit")
    def _submit_gitlab_access(ack, body, view, client):
        vals = (view.get("state") or {}).get("values") or {}
        if "gla_email_blk" not in vals:
            ack()
            return

        action = vals["gla_action_blk"]["action_sel"]["selected_option"]["value"]
        email = (vals["gla_email_blk"]["email_in"].get("value") or "").strip().lower()
        name = (vals["gla_name_blk"]["name_in"].get("value") or "").strip()
        username = (vals["gla_user_blk"]["user_in"].get("value") or "").strip().lower()
        target_type = vals["gla_type_blk"]["type_sel"]["selected_option"]["value"]
        target_path = (vals["gla_path_blk"]["path_in"].get("value") or "").strip()
        role = vals["gla_role_blk"]["role_sel"]["selected_option"]["value"]
        dry_run = vals["gla_dry_blk"]["dry_sel"]["selected_option"]["value"]

        extra_vars = {}
        for bid, actions in vals.items():
            if bid.startswith("gla_extra__"):
                vkey = bid[len("gla_extra__"):]
                for _, aobj in (actions or {}).items():
                    if "selected_option" in aobj and aobj["selected_option"]:
                        extra_vars[vkey] = aobj["selected_option"].get("value") or ""
                    elif "value" in aobj:
                        extra_vars[vkey] = (aobj.get("value") or "").strip()

        errors = {}
        if not email.endswith("@lenskart.com"):
            errors["gla_email_blk"] = "Please enter a valid @lenskart.com email."
        if "audit" not in action.lower() and "list" not in action.lower() and not _clean_target_path(target_path):
            errors["gla_path_blk"] = "Target group or project path is required."
        if errors:
            ack(response_action="errors", errors=errors)
            return

        ack()

        user_obj = body.get("user") or {}
        actor_uid = user_obj.get("id") or ""
        actor_name = user_obj.get("username") or user_obj.get("name") or actor_uid
        origin_ch, rurl = _decode_meta(view.get("private_metadata") or "")

        _dispatch_access_async(
            {
                "task": "submit_access",
                "action": action,
                "email": email,
                "name": name or email.split("@")[0],
                "username": username or email.split("@")[0],
                "target_type": target_type,
                "target_path": target_path,
                "role": role,
                "dry_run": dry_run,
                "extra_vars": extra_vars,
                "uid": actor_uid,
                "actor_name": actor_name,
                "origin_ch": origin_ch,
                "rurl": rurl,
            },
            client,
        )