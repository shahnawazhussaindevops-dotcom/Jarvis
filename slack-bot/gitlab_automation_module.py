import os
import re
import hmac
import json
import time
import hashlib
import logging
from urllib.parse import quote, urlparse
import boto3
from botocore.config import Config
import requests

log = logging.getLogger("gitlab_automation_module")

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
SELF_FUNCTION_NAME = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "lk-jarvis-slack-bot")
SELF_FUNCTION_URL = os.environ.get("JARVIS_SELF_FUNCTION_URL", "").strip().rstrip("/")
SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "").strip()

GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")

JIRA_BASE = os.environ.get("JIRA_BASE_URL", "https://valyoo.atlassian.net").rstrip("/")
if "lenskart.atlassian.net" in JIRA_BASE:
    JIRA_BASE = "https://valyoo.atlassian.net"
JIRA_EMAIL = (os.environ.get("JIRA_EMAIL", "") or os.environ.get("JIRA_USER", "")).strip()
JIRA_API_TOKEN = (os.environ.get("JIRA_API_TOKEN", "") or os.environ.get("JIRA_TOKEN", "")).strip()

DEFAULT_PROJECTS = {"SERVER", "DEVOPS", "SREN", "INFRA", "SRE", "NOC", "PLAT", "DO"}
ENV_PROJECTS = {
    p.strip().upper()
    for p in os.environ.get("DEVOPS_JIRA_PROJECTS", "").split(",")
    if p.strip()
}
ALLOWED_JIRA_PROJECTS = DEFAULT_PROJECTS | ENV_PROJECTS
JIRA_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,11}-\d{1,7})\b")

LEGACY_PIPELINE_CALLBACKS = []
LEGACY_CREATE_CALLBACKS = []

_HTTP = requests.Session()
_LAMBDA = None


def _lambda_client():
    global _LAMBDA
    if _LAMBDA is None:
        _LAMBDA = boto3.client(
            "lambda",
            region_name=AWS_REGION,
            config=Config(connect_timeout=0.8, read_timeout=1.5, retries={"max_attempts": 0}),
        )
    return _LAMBDA


def _candidate_gitlab_tokens():
    """Collects all configured GitLab API tokens (glpat-) in priority order for automatic project/group access fallback."""
    raw_list = [
        ("GITLAB_AUTOMATION_TOKEN", os.environ.get("GITLAB_AUTOMATION_TOKEN", "").strip()),
        ("GITLAB_ACCESS_TOKEN", os.environ.get("GITLAB_ACCESS_TOKEN", "").strip()),
        ("GITLAB_TOKEN", os.environ.get("GITLAB_TOKEN", "").strip()),
        ("GITLAB_ACCESS_TRIGGER_TOKEN", os.environ.get("GITLAB_ACCESS_TRIGGER_TOKEN", "").strip()),
    ]
    tokens, seen = [], set()
    for env_name, tok in raw_list:
        if not tok or tok.startswith("glptt-") or tok in seen:
            continue
        seen.add(tok)
        tokens.append((env_name, tok))
    return tokens


def _gl_request(method: str, api_path: str, preferred_token: str = "", params=None, json_body=None, timeout=(1.8, 5.0)):
    candidates = []
    if preferred_token:
        candidates.append(("preferred", preferred_token))
    for name, tok in _candidate_gitlab_tokens():
        if tok != preferred_token:
            candidates.append((name, tok))

    if not candidates:
        raise RuntimeError("No GitLab API token (`GITLAB_TOKEN` / `GITLAB_AUTOMATION_TOKEN`) configured in Lambda.")

    url = f"{GITLAB_BASE}/api/v4/{api_path.lstrip('/')}"
    last_resp = None
    used_tok = candidates[0][1]

    for _, tok in candidates:
        hdrs = {"PRIVATE-TOKEN": tok, "Content-Type": "application/json"}
        resp = _HTTP.request(method, url, headers=hdrs, params=params, json=json_body, timeout=timeout)
        last_resp = resp
        used_tok = tok
        if resp.status_code not in (401, 403, 404):
            return resp, used_tok
    return last_resp, used_tok


def _describe_token_identities():
    names = []
    for env_name, tok in _candidate_gitlab_tokens():
        try:
            r = _HTTP.get(f"{GITLAB_BASE}/api/v4/user", headers={"PRIVATE-TOKEN": tok}, timeout=(1.2, 2.5))
            if r.status_code == 200:
                u = r.json() or {}
                names.append(f"@{u.get('username')} ({env_name})")
            else:
                names.append(f"{env_name} (HTTP {r.status_code})")
        except Exception as e:
            names.append(f"{env_name} ({str(e)[:40]})")
    return names


def parse_and_validate_jira_fast(raw_ticket: str):
    txt = (raw_ticket or "").strip()
    if not txt:
        return False, "", "DevOps Jira ticket is required (e.g. `SERVER-38908`)."
    m = JIRA_KEY_RE.search(txt.upper())
    if not m:
        return False, "", "Enter a valid Jira ticket ID or URL (e.g. `SERVER-38908` or `https://valyoo.atlassian.net/browse/SERVER-38908`)."
    key = m.group(1)
    proj = key.split("-", 1)[0]
    if proj not in ALLOWED_JIRA_PROJECTS:
        allowed_str = ", ".join(sorted(ALLOWED_JIRA_PROJECTS))
        return False, key, f"Ticket `{key}` is not in an allowed DevOps Jira project (`{allowed_str}`)."
    return True, key, f"{JIRA_BASE}/browse/{key}"


def verify_jira_remote_optional(ticket_key: str):
    if not (JIRA_EMAIL and JIRA_API_TOKEN):
        return f"Accepted (`{ticket_key}`)"
    try:
        r = _HTTP.get(
            f"{JIRA_BASE}/rest/api/3/issue/{ticket_key}?fields=summary,status",
            auth=(JIRA_EMAIL, JIRA_API_TOKEN),
            timeout=(1.0, 1.8),
        )
        if r.status_code == 200:
            st = (((r.json() or {}).get("fields") or {}).get("status") or {}).get("name") or "Open"
            return f"Jira Verified (`{st}`)"
    except Exception:
        pass
    return f"Accepted (`{ticket_key}`)"


def clean_gitlab_target_and_hint(raw_input: str):
    s = (raw_input or "").strip()
    if not s:
        return "", ""
    if s.startswith("<") and ">" in s:
        s = s[1:s.index(">")].split("|", 1)[0].strip()

    hint_ref = ""
    if s.startswith(("http://", "https://")) or "gitlab.lenskart.com/" in s:
        if "://" not in s:
            s = "https://" + s
        parsed = urlparse(s)
        p = (parsed.path or "").strip("/")
    else:
        p = s.strip("/")

    if "/-/" in p:
        proj_part, tail = p.split("/-/", 1)
        m_pip = re.match(r"pipelines/(\d+)", tail)
        m_tree = re.match(r"(?:tree|commits)/([^/?#]+)", tail)
        m_com = re.match(r"commit/([0-9a-fA-F]{7,40})", tail)
        if m_pip:
            hint_ref = f"#{m_pip.group(1)}"
        elif m_com:
            hint_ref = m_com.group(1)
        elif m_tree:
            hint_ref = m_tree.group(1)
        p = proj_part.strip("/")

    if p.endswith(".git"):
        p = p[:-4]
    return p.strip().strip("/"), hint_ref


def clean_gitlab_target(raw_input: str) -> str:
    clean_p, _ = clean_gitlab_target_and_hint(raw_input)
    return clean_p


def is_prod_locked(env_val: str, ref_val: str = "") -> bool:
    for candidate in (env_val, ref_val):
        v = (candidate or "").strip().lower()
        if not v or "preprod" in v or "pre-prod" in v or "nonprod" in v or "non-prod" in v:
            continue
        if v in {"prod", "prod-in", "prod_in", "production", "master-prod", "live"}:
            return True
        if re.match(r"^prod(?:uction)?(?:[_/-]|$)", v):
            return True
    return False


def _is_prod_job(job: dict) -> bool:
    jname = (job.get("name") or "").lower()
    jstage = (job.get("stage") or "").lower()
    jenv = ((job.get("environment") or {}).get("name") if isinstance(job.get("environment"), dict) else str(job.get("environment") or "")).lower()
    for text in (jname, jstage, jenv):
        if "preprod" in text or "pre-prod" in text or "nonprod" in text:
            continue
        if re.search(r"\bprod(?:uction)?\b", text) or "prod-in" in text or "prod_in" in text:
            return True
    return False


def _resolve_gitlab_project(service_or_path: str):
    clean, _ = clean_gitlab_target_and_hint(service_or_path)
    if not clean:
        raise ValueError("Service Name or GitLab Path is empty.")

    if "/" in clean:
        r, tok = _gl_request("GET", f"projects/{quote(clean, safe='')}")
        if r.status_code == 200:
            return r.json(), tok

    leaf = clean.rsplit("/", 1)[-1]
    search_terms = [leaf] + ([leaf.split("-", 1)[1]] if "-" in leaf else [])
    for term in search_terms:
        r, tok = _gl_request("GET", "projects", params={"search": term, "per_page": 15, "order_by": "last_activity_at"})
        if r.status_code == 200:
            items = r.json() or []
            for p in items:
                if (p.get("path_with_namespace") or "").lower() == clean.lower() or (p.get("path") or "").lower() == leaf.lower():
                    return p, tok
            if items and "/" not in clean:
                return items[0], tok

    identities = ", ".join(f"`{x}`" for x in _describe_token_identities()) or "`GITLAB_TOKEN`"
    raise RuntimeError(
        f"GitLab project `{clean}` returned 404/403 for configured token(s): {identities}. "
        f"Grant **Developer** or **Maintainer** access on `{clean}` under *Project -> Members* (or via `/gitlab-access`) and retry."
    )


def _restart_via_pipeline_job(pid: int, pip_id: int, p_ref: str, tok: str):
    jr, _ = _gl_request("GET", f"projects/{pid}/pipelines/{pip_id}/jobs", preferred_token=tok, params={"per_page": 50})
    if jr.status_code != 200:
        return None, ""
    jobs = [j for j in (jr.json() or []) if not _is_prod_job(j)]
    if not jobs:
        return None, ""

    def _job_score(j):
        hay = f"{j.get('name','')} {j.get('stage','')}".lower()
        sc = 0
        if any(w in hay for w in ("preprod", "pre-prod", "staging", "uat", "qa")):
            sc += 50
        if "deploy" in hay or "release" in hay:
            sc += 25
        if j.get("status") in ("failed", "canceled"):
            sc += 15
        return sc

    target_job = sorted(jobs, key=_job_score, reverse=True)[0]
    jid = target_job["id"]
    jname = target_job.get("name") or f"job-{jid}"
    jst = target_job.get("status") or ""

    endpoint = f"projects/{pid}/jobs/{jid}/play" if jst == "manual" else f"projects/{pid}/jobs/{jid}/retry"
    act_r, _ = _gl_request("POST", endpoint, preferred_token=tok)
    if act_r.status_code in (200, 201):
        j_out = act_r.json() or {}
        pip_info = j_out.get("pipeline") or {"id": pip_id, "ref": p_ref, "status": "running", "sha": (j_out.get("commit") or {}).get("short_id", "")}
        verb = "Played manual preprod job" if jst == "manual" else "Restarted preprod job"
        return pip_info, f"{verb} `{jname}` on pipeline `#{pip_id}` (`{p_ref}`)"
    return None, ""


def _trigger_new_pipeline_smart(pid: int, ref: str, jira_key: str, tok: str, fallback_pip_id=None):
    r, tok = _gl_request(
        "POST",
        f"projects/{pid}/pipeline",
        preferred_token=tok,
        json_body={
            "ref": ref,
            "variables": [
                {"key": "DEPLOY_ENV", "value": "preprod"},
                {"key": "JIRA_TICKET", "value": jira_key},
            ],
        },
    )
    if r.status_code in (200, 201):
        return r.json(), f"Started new Preprod pipeline on `{ref}`"

    r2, tok = _gl_request("POST", f"projects/{pid}/pipeline", preferred_token=tok, json_body={"ref": ref})
    if r2.status_code in (200, 201):
        return r2.json(), f"Started new pipeline on `{ref}`"

    if fallback_pip_id:
        job_pip, job_msg = _restart_via_pipeline_job(pid, fallback_pip_id, ref, tok)
        if job_pip is not None:
            return job_pip, job_msg

    if r2.status_code == 400 and "empty" in (r2.text or "").lower():
        raise RuntimeError(
            f"GitLab `.gitlab-ci.yml` on `{ref}` has push/MR-only `rules:` (`resulting pipeline would have been empty`) and no retryable non-prod job was found."
        )
    if r2.status_code in (401, 403):
        identities = ", ".join(f"`{x}`" for x in _describe_token_identities())
        raise RuntimeError(
            f"GitLab `HTTP {r2.status_code}` triggering `{ref}` (Token: {identities}) — ensure the bot has **Developer/Maintainer** access (and permission on protected branch `{ref}`)."
        )
    raise RuntimeError(f"GitLab HTTP {r2.status_code} on `{ref}`: `{(r2.text or '')[:200]}`")


def execute_pipeline_action(service_input, env_val, mode, ref_input, raw_jira, actor_uid=""):
    ok_jira, jira_key, jira_url_or_err = parse_and_validate_jira_fast(raw_jira)
    if not ok_jira:
        return {"ok": False, "message": f":warning: {jira_url_or_err}"}

    clean_svc, url_hint_ref = clean_gitlab_target_and_hint(service_input)
    clean_ref = (ref_input or "").strip() or url_hint_ref

    if is_prod_locked(env_val, clean_ref):
        return {
            "ok": False,
            "message": ":lock: *Production Pipeline Trigger Locked:* `prod` / `prod-in` restarts are blocked in Jarvis. Use `/ccb` for production changes.",
        }

    try:
        proj, tok = _resolve_gitlab_project(clean_svc)
        pid = proj["id"]
        proj_path = proj.get("path_with_namespace") or clean_svc
        default_branch = proj.get("default_branch") or "main"
        jira_note = verify_jira_remote_optional(jira_key)

        mode_key = (mode or "retry_latest").strip().lower()
        pip_obj = None
        action_summary = ""

        pip_id_match = re.match(r"^#?(\d{3,10})$", clean_ref)
        if pip_id_match and mode_key in ("retry_latest", "pipeline_id"):
            target_pip_id = int(pip_id_match.group(1))
            pr, _ = _gl_request("GET", f"projects/{pid}/pipelines/{target_pip_id}", preferred_token=tok)
            if pr.status_code != 200:
                return {"ok": False, "message": f":warning: Pipeline `#{target_pip_id}` not found on `{proj_path}` (`HTTP {pr.status_code}`)."}
            existing = pr.json()
            existing_ref = existing.get("ref") or default_branch
            if is_prod_locked("preprod", existing_ref):
                return {"ok": False, "message": f":lock: Pipeline `#{target_pip_id}` ran on locked prod ref `{existing_ref}`."}
            if existing.get("status") in ("failed", "canceled"):
                rr, _ = _gl_request("POST", f"projects/{pid}/pipelines/{target_pip_id}/retry", preferred_token=tok)
                if rr.status_code in (200, 201):
                    pip_obj = rr.json()
                    action_summary = f"Retried failed/canceled jobs on pipeline `#{target_pip_id}` (`{existing_ref}`)"
            if pip_obj is None:
                pip_obj, action_summary = _trigger_new_pipeline_smart(pid, existing_ref, jira_key, tok, fallback_pip_id=target_pip_id)

        elif mode_key == "commit_ref" or (clean_ref and re.match(r"^[0-9a-f]{7,40}$", clean_ref.lower())):
            cr, _ = _gl_request("GET", f"projects/{pid}/pipelines", preferred_token=tok, params={"per_page": 25})
            pips = cr.json() if cr.status_code == 200 else []
            q_low = clean_ref.lower()
            matched_pip = next((p for p in pips if (p.get("sha") or "").lower().startswith(q_low)), None)
            if not matched_pip and clean_ref:
                cmr, _ = _gl_request("GET", f"projects/{pid}/repository/commits", preferred_token=tok, params={"per_page": 20})
                for c in (cmr.json() if cmr.status_code == 200 else []):
                    if q_low in (c.get("title") or "").lower() or (c.get("id") or "").lower().startswith(q_low):
                        matched_pip = next((p for p in pips if p.get("sha") == c.get("id")), None)
                        if not matched_pip:
                            pip_obj, action_summary = _trigger_new_pipeline_smart(pid, default_branch, jira_key, tok)
                        break
            if matched_pip and pip_obj is None:
                m_ref = matched_pip.get("ref") or default_branch
                if is_prod_locked("preprod", m_ref):
                    return {"ok": False, "message": f":lock: Matched commit pipeline is on locked prod ref `{m_ref}`."}
                if matched_pip.get("status") in ("failed", "canceled"):
                    rr, _ = _gl_request("POST", f"projects/{pid}/pipelines/{matched_pip['id']}/retry", preferred_token=tok)
                    if rr.status_code in (200, 201):
                        pip_obj = rr.json()
                        action_summary = f"Retried pipeline `#{matched_pip['id']}` for commit `{clean_ref[:10]}`"
                if pip_obj is None:
                    pip_obj, action_summary = _trigger_new_pipeline_smart(pid, m_ref, jira_key, tok, fallback_pip_id=matched_pip["id"])
            if pip_obj is None:
                return {"ok": False, "message": f":warning: No matching commit or pipeline found for `{clean_ref}` on `{proj_path}`."}

        elif clean_ref or mode_key in ("new_branch", "date_tag"):
            target_ref = clean_ref
            if not target_ref:
                br, _ = _gl_request("GET", f"projects/{pid}/repository/branches/preprod", preferred_token=tok)
                target_ref = "preprod" if br.status_code == 200 else default_branch
            lr, _ = _gl_request("GET", f"projects/{pid}/pipelines", preferred_token=tok, params={"ref": target_ref, "per_page": 3})
            ref_pips = lr.json() if lr.status_code == 200 else []
            fb_id = ref_pips[0]["id"] if ref_pips else None
            pip_obj, action_summary = _trigger_new_pipeline_smart(pid, target_ref, jira_key, tok, fallback_pip_id=fb_id)

        else:
            lr, _ = _gl_request("GET", f"projects/{pid}/pipelines", preferred_token=tok, params={"per_page": 20})
            pips = lr.json() if lr.status_code == 200 else []
            non_prod = [p for p in pips if not is_prod_locked("preprod", p.get("ref") or "")]
            preferred = next(
                (p for p in non_prod if any(k in (p.get("ref") or "").lower() for k in ("preprod", "pre-prod", "staging", "uat", "qa", "dev"))),
                non_prod[0] if non_prod else None,
            )
            if preferred:
                p_id = preferred["id"]
                p_ref = preferred.get("ref") or default_branch
                if preferred.get("status") in ("failed", "canceled"):
                    rr, _ = _gl_request("POST", f"projects/{pid}/pipelines/{p_id}/retry", preferred_token=tok)
                    if rr.status_code in (200, 201):
                        pip_obj = rr.json()
                        action_summary = f"Retried failed/canceled jobs on latest pipeline `#{p_id}` (`{p_ref}`)"
                if pip_obj is None:
                    pip_obj, action_summary = _trigger_new_pipeline_smart(pid, p_ref, jira_key, tok, fallback_pip_id=p_id)
            else:
                br, _ = _gl_request("GET", f"projects/{pid}/repository/branches/preprod", preferred_token=tok)
                target_ref = "preprod" if br.status_code == 200 else default_branch
                pip_obj, action_summary = _trigger_new_pipeline_smart(pid, target_ref, jira_key, tok)

        web_url = pip_obj.get("web_url") or f"{GITLAB_BASE}/{proj_path}/-/pipelines/{pip_obj.get('id', '')}".rstrip("/")
        return {
            "ok": True,
            "project": proj_path,
            "pipeline_id": pip_obj.get("id"),
            "status": pip_obj.get("status") or "running",
            "ref": pip_obj.get("ref") or clean_ref or default_branch,
            "sha": (pip_obj.get("sha") or "")[:8],
            "web_url": web_url,
            "ticket": jira_key,
            "jira_url": f"{JIRA_BASE}/browse/{jira_key}",
            "jira_note": jira_note,
            "action_summary": action_summary,
        }
    except Exception as e:
        log.exception("execute_pipeline_action failed")
        return {"ok": False, "message": f":warning: *GitLab Pipeline Trigger Failed:* {e}"}


STARTER_GITLAB_CI = """stages:
  - build
  - deploy_preprod
  - deploy_prod

build_artifact:
  stage: build
  script:
    - echo "Building service artifact..."

deploy_preprod:
  stage: deploy_preprod
  environment:
    name: preprod
  rules:
    - if: '$CI_COMMIT_BRANCH == "preprod" || $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH'
  script:
    - echo "Deploying to Lenskart Preprod..."

deploy_prod:
  stage: deploy_prod
  environment:
    name: prod
  when: manual
  rules:
    - if: '$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH'
  script:
    - echo "Manual Checkpoint CCB gated Production deploy"
"""


def _ensure_gitlab_group_path(group_full_path: str):
    clean_grp = clean_gitlab_target(group_full_path)
    if not clean_grp:
        raise ValueError("GitLab Group Path is required (e.g. `infra-platform/multiverse-apps`).")
    r, tok = _gl_request("GET", f"groups/{quote(clean_grp, safe='')}")
    if r.status_code == 200:
        return r.json(), tok

    parts = [p for p in clean_grp.split("/") if p]
    parent_id, curr_path, last_grp = None, "", None
    for idx, seg in enumerate(parts):
        curr_path = f"{curr_path}/{seg}".strip("/")
        gr, tok = _gl_request("GET", f"groups/{quote(curr_path, safe='')}", preferred_token=tok)
        if gr.status_code == 200:
            last_grp = gr.json()
            parent_id = last_grp["id"]
        else:
            if idx == 0 and parent_id is None:
                raise RuntimeError(f"Top-level GitLab group `{seg}` not found or bot lacks permission (`HTTP {gr.status_code}`).")
            cr, tok = _gl_request(
                "POST",
                "groups",
                preferred_token=tok,
                json_body={"name": seg, "path": seg.lower().replace(" ", "-"), "parent_id": parent_id, "visibility": "private"},
            )
            if cr.status_code not in (200, 201):
                raise RuntimeError(f"Failed creating subgroup `{curr_path}` (`HTTP {cr.status_code}`): `{(cr.text or '')[:180]}`")
            last_grp = cr.json()
            parent_id = last_grp["id"]
    return last_grp, tok


def create_group_repo_and_wire_pipeline(group_path, repo_name, team_name, raw_jira, wire_ci=True):
    ok_jira, jira_key, jira_url_or_err = parse_and_validate_jira_fast(raw_jira)
    if not ok_jira:
        return {"ok": False, "message": f":warning: {jira_url_or_err}"}

    clean_repo = re.sub(r"[^a-zA-Z0-9._-]", "-", (repo_name or "").strip()).strip("-")
    if not clean_repo:
        return {"ok": False, "message": ":warning: Valid Repository / Service Name is required."}

    try:
        grp, tok = _ensure_gitlab_group_path(group_path)
        grp_id = grp["id"]
        grp_full = grp.get("full_path") or clean_gitlab_target(group_path)
        full_proj_path = f"{grp_full}/{clean_repo}"

        pr, _ = _gl_request("GET", f"projects/{quote(full_proj_path, safe='')}", preferred_token=tok)
        if pr.status_code == 200:
            proj, created_new = pr.json(), False
        else:
            cr, _ = _gl_request(
                "POST",
                "projects",
                preferred_token=tok,
                json_body={
                    "name": clean_repo,
                    "path": clean_repo,
                    "namespace_id": grp_id,
                    "visibility": "private",
                    "initialize_with_readme": True,
                    "description": f"Owned by {team_name or 'Lenskart Engineering'} · Created via Jarvis ({jira_key})",
                },
            )
            if cr.status_code not in (200, 201):
                return {"ok": False, "message": f":warning: GitLab Repo Create Failed (`HTTP {cr.status_code}`): `{(cr.text or '')[:200]}`"}
            proj, created_new = cr.json(), True

        pid = proj["id"]
        default_br = proj.get("default_branch") or "main"
        _gl_request("POST", f"projects/{pid}/repository/branches", preferred_token=tok, json_body={"branch": "preprod", "ref": default_br})

        ci_wired = False
        if wire_ci:
            ci_chk, _ = _gl_request("GET", f"projects/{pid}/repository/files/{quote('.gitlab-ci.yml', safe='')}", preferred_token=tok, params={"ref": default_br})
            if ci_chk.status_code == 404:
                ci_post, _ = _gl_request(
                    "POST",
                    f"projects/{pid}/repository/files/{quote('.gitlab-ci.yml', safe='')}",
                    preferred_token=tok,
                    json_body={"branch": default_br, "content": STARTER_GITLAB_CI, "commit_message": f"ci: wire starter preprod pipeline via Jarvis ({jira_key})"},
                )
                ci_wired = ci_post.status_code in (200, 201)

        return {
            "ok": True,
            "created_new": created_new,
            "ci_wired": ci_wired,
            "group_full_path": grp_full,
            "project_path": proj.get("path_with_namespace") or full_proj_path,
            "web_url": proj.get("web_url") or f"{GITLAB_BASE}/{full_proj_path}",
            "ticket": jira_key,
            "jira_url": f"{JIRA_BASE}/browse/{jira_key}",
        }
    except Exception as e:
        log.exception("create_group_repo_and_wire_pipeline failed")
        return {"ok": False, "message": f":warning: *GitLab Create Failed:* {e}"}


def _deliver_result(slack_client, origin_ch, response_url, actor_uid, text):
    if origin_ch and not origin_ch.startswith("D"):
        try:
            slack_client.chat_postMessage(channel=origin_ch, text=text)
            return
        except Exception as e:
            log.info("Channel post to %s skipped (%s), using response_url / DM", origin_ch, e)

    if response_url and response_url.startswith("https://hooks.slack.com"):
        try:
            r = _HTTP.post(response_url, json={"response_type": "ephemeral", "replace_original": False, "text": text}, timeout=(1.2, 3.0))
            if r.status_code == 200:
                return
        except Exception as e:
            log.info("response_url post note: %s", e)

    if actor_uid:
        try:
            dm_id = ((slack_client.conversations_open(users=actor_uid).get("channel") or {}).get("id")) or ""
            if dm_id:
                slack_client.chat_postMessage(channel=dm_id, text=text)
                return
        except Exception as e:
            log.warning("Fallback Jarvis DM failed for %s: %s", actor_uid, e)


def _dispatch_gitlab_async(payload: dict, slack_client):
    event_obj = {"source": "jarvis.gitlab_async", **payload}
    raw_json = json.dumps(event_obj)

    try:
        _lambda_client().invoke(
            FunctionName=SELF_FUNCTION_NAME,
            InvocationType="Event",
            Payload=raw_json.encode("utf-8"),
        )
        return
    except Exception as e:
        log.warning("Lambda self-invoke unavailable (%s), trying HMAC Function URL async trigger", e)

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
        except Exception as url_err:
            log.warning("Function URL async fallback failed (%s), running inline", url_err)

    handle_async_gitlab_event(event_obj, slack_client)


def handle_async_gitlab_event(event: dict, slack_client):
    task = event.get("task")
    origin_ch = event.get("origin_ch") or ""
    rurl = event.get("rurl") or ""
    uid = event.get("uid") or ""

    if task == "diagnose":
        target_proj = event.get("project") or "infra-platform/multiverse-apps/revenue-assurance-pg-uploader-automation"
        identities = _describe_token_identities()
        try:
            proj, tok = _resolve_gitlab_project(target_proj)
            pid = proj["id"]
            br_r, _ = _gl_request("GET", f"projects/{pid}/repository/branches", preferred_token=tok, params={"per_page": 15})
            pip_r, _ = _gl_request("GET", f"projects/{pid}/pipelines", preferred_token=tok, params={"per_page": 3})
            branches = [b.get("name") for b in (br_r.json() if br_r.status_code == 200 else [])]
            pips = [{"id": p.get("id"), "ref": p.get("ref"), "status": p.get("status")} for p in (pip_r.json() if pip_r.status_code == 200 else [])]
            proj_info = {"accessible": True, "id": pid, "path": proj.get("path_with_namespace"), "branches": branches, "recent_pipelines": pips}
        except Exception as pe:
            proj_info = {"accessible": False, "error": str(pe)}
        return {"ok": True, "tokens": identities, "target_project_check": proj_info}

    if task == "run_pipeline":
        res = execute_pipeline_action(
            service_input=event.get("service", ""),
            env_val=event.get("env", "preprod"),
            mode=event.get("mode", "retry_latest"),
            ref_input=event.get("ref", ""),
            raw_jira=event.get("jira", ""),
            actor_uid=uid,
        )
        if not res.get("ok"):
            _deliver_result(slack_client, origin_ch, rurl, uid, res.get("message") or ":warning: Pipeline trigger failed.")
            return res

        msg = (
            f"🚀 *Preprod GitLab Pipeline Triggered*\n"
            f"• *Project:* `{res['project']}`\n"
            f"• *Action:* {res['action_summary']}\n"
            f"• *Pipeline:* <{res['web_url']}|#{res['pipeline_id']}>  ·  *Status:* `{res['status']}`\n"
            f"• *Ref:* `{res['ref']}`" + (f"  ·  *Commit:* `{res['sha']}`" if res.get("sha") else "") + "\n"
            f"• *Jira Ticket:* <{res['jira_url']}|{res['ticket']}> ({res['jira_note']})  ·  *By:* <@{uid}>"
        )
        _deliver_result(slack_client, origin_ch, rurl, uid, msg)
        return res

    if task == "create_repo":
        res = create_group_repo_and_wire_pipeline(
            group_path=event.get("group", ""),
            repo_name=event.get("repo", ""),
            team_name=event.get("team", ""),
            raw_jira=event.get("jira", ""),
            wire_ci=bool(event.get("wire_ci", True)),
        )
        if not res.get("ok"):
            _deliver_result(slack_client, origin_ch, rurl, uid, res.get("message") or ":warning: Repo creation failed.")
            return res

        state_lbl = "Created New Private Repo" if res.get("created_new") else "Verified Existing Repo"
        ci_lbl = "Starter `.gitlab-ci.yml` + `preprod` branch wired" if res.get("ci_wired") else "`preprod` branch verified"
        msg = (
            f"✅ *GitLab Repository & Preprod CI Ready* ({state_lbl})\n"
            f"• *Repository:* <{res['web_url']}|{res['project_path']}>\n"
            f"• *Group:* `{res['group_full_path']}`  ·  *CI Setup:* {ci_lbl}\n"
            f"• *Jira Ticket:* <{res['jira_url']}|{res['ticket']}>  ·  *By:* <@{uid}>"
        )
        _deliver_result(slack_client, origin_ch, rurl, uid, msg)
        return res

    return {"ok": False, "error": f"Unknown task {task}"}


def _encode_meta(channel_id: str, response_url: str) -> str:
    return json.dumps({"ch": channel_id or "", "rurl": response_url or ""})[:2900]


def _decode_meta(raw_meta: str):
    if not raw_meta:
        return "", ""
    if raw_meta.strip().startswith("{"):
        try:
            obj = json.loads(raw_meta)
            return obj.get("ch") or obj.get("channel") or "", obj.get("rurl") or obj.get("response_url") or ""
        except Exception:
            pass
    return raw_meta, ""


def _extract_field_and_block(vals: dict, preferred_bid: str, hints: tuple):
    if preferred_bid in vals:
        for _, aobj in (vals[preferred_bid] or {}).items():
            if "selected_option" in aobj and aobj["selected_option"]:
                return preferred_bid, (aobj["selected_option"].get("value") or "")
            if "value" in aobj:
                return preferred_bid, (aobj.get("value") or "")
    for bid, actions in vals.items():
        bl = bid.lower()
        for aid, aobj in (actions or {}).items():
            hay = f"{bl} {aid.lower()}"
            if any(h in hay for h in hints):
                if "selected_option" in aobj and aobj["selected_option"]:
                    return bid, (aobj["selected_option"].get("value") or "")
                if "value" in aobj:
                    return bid, (aobj.get("value") or "")
    return preferred_bid, ""


def _build_pipeline_modal(meta_str: str, prefill_svc="", prefill_jira="", prefill_ref=""):
    return {
        "type": "modal",
        "callback_id": "gitlab_pipeline_ops_modal",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "GitLab Pipeline Ops"},
        "submit": {"type": "plain_text", "text": "Run Preprod Pipeline"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": ":shield: *Preprod GitLab Pipeline Automation*\nProvide the service name or GitLab URL/path and a *DevOps Jira ticket* (e.g. `SERVER-38908`). _(`prod` / `prod-in` restarts are locked.)_",
                },
            },
            {
                "type": "input",
                "block_id": "glp_svc_blk",
                "label": {"type": "plain_text", "text": "Service Name or Exact GitLab Path / URL"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "svc_in",
                    "initial_value": prefill_svc,
                    "placeholder": {"type": "plain_text", "text": "e.g. infra-platform/multiverse-apps/revenue-assurance-pg-uploader-automation"},
                },
            },
            {
                "type": "input",
                "block_id": "glp_jira_blk",
                "label": {"type": "plain_text", "text": "DevOps Workspace Jira Ticket (Required)"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "jira_in",
                    "initial_value": prefill_jira,
                    "placeholder": {"type": "plain_text", "text": "e.g. SERVER-38908 or https://valyoo.atlassian.net/browse/SERVER-38908"},
                },
            },
            {
                "type": "input",
                "block_id": "glp_env_blk",
                "label": {"type": "plain_text", "text": "Target Environment"},
                "element": {
                    "type": "static_select",
                    "action_id": "env_sel",
                    "initial_option": {"text": {"type": "plain_text", "text": "PREPROD (Allowed)"}, "value": "preprod"},
                    "options": [
                        {"text": {"type": "plain_text", "text": "PREPROD (Allowed)"}, "value": "preprod"},
                        {"text": {"type": "plain_text", "text": "PROD / PROD-IN (Locked)"}, "value": "prod"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "glp_mode_blk",
                "label": {"type": "plain_text", "text": "Restart / Trigger Method"},
                "element": {
                    "type": "static_select",
                    "action_id": "mode_sel",
                    "initial_option": {"text": {"type": "plain_text", "text": "Retry Latest / Pipeline #ID"}, "value": "retry_latest"},
                    "options": [
                        {"text": {"type": "plain_text", "text": "Retry Latest / Pipeline #ID"}, "value": "retry_latest"},
                        {"text": {"type": "plain_text", "text": "Run New Pipeline on Branch"}, "value": "new_branch"},
                        {"text": {"type": "plain_text", "text": "Run Date-Tag / Release Tag"}, "value": "date_tag"},
                        {"text": {"type": "plain_text", "text": "Restart by Commit SHA or Title"}, "value": "commit_ref"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "glp_ref_blk",
                "optional": True,
                "label": {"type": "plain_text", "text": "Branch / Date-Tag / Commit SHA or Title / Pipeline #ID"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "ref_in",
                    "initial_value": prefill_ref,
                    "placeholder": {"type": "plain_text", "text": "Leave blank for auto-preprod, or enter: preprod | main | 9d77ca3c | #392275"},
                },
            },
        ],
    }


def _build_create_modal(meta_str: str, prefill_grp="", prefill_repo="", prefill_jira=""):
    return {
        "type": "modal",
        "callback_id": "gitlab_create_repo_modal",
        "private_metadata": meta_str,
        "title": {"type": "plain_text", "text": "Create GitLab Repo"},
        "submit": {"type": "plain_text", "text": "Create & Wire CI"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "input",
                "block_id": "glc_team_blk",
                "label": {"type": "plain_text", "text": "Owning Team Name"},
                "element": {"type": "plain_text_input", "action_id": "team_in", "placeholder": {"type": "plain_text", "text": "e.g. Multiverse / Juno Backend"}},
            },
            {
                "type": "input",
                "block_id": "glc_grp_blk",
                "label": {"type": "plain_text", "text": "GitLab Group / Subgroup Path"},
                "element": {"type": "plain_text_input", "action_id": "grp_in", "initial_value": prefill_grp, "placeholder": {"type": "plain_text", "text": "e.g. infra-platform/multiverse-apps"}},
            },
            {
                "type": "input",
                "block_id": "glc_repo_blk",
                "label": {"type": "plain_text", "text": "New Repository / Service Name"},
                "element": {"type": "plain_text_input", "action_id": "repo_in", "initial_value": prefill_repo, "placeholder": {"type": "plain_text", "text": "e.g. pg-recon-worker"}},
            },
            {
                "type": "input",
                "block_id": "glc_jira_blk",
                "label": {"type": "plain_text", "text": "DevOps Workspace Jira Ticket (Required)"},
                "element": {"type": "plain_text_input", "action_id": "jira_in", "initial_value": prefill_jira, "placeholder": {"type": "plain_text", "text": "e.g. SERVER-38908 or https://valyoo.atlassian.net/browse/SERVER-38908"}},
            },
        ],
    }


def register(app):
    @app.command("/gitlab-pipeline")
    def _cmd_gitlab_pipeline(ack, body, command, client, respond):
        ack()
        raw = (command.get("text") or "").strip()
        ch = command.get("channel_id") or ""
        rurl = command.get("response_url") or ""

        jm = JIRA_KEY_RE.search(raw.upper())
        jira_prefill = jm.group(1) if jm else ""
        cleaned_tokens = [t for t in raw.split() if not (jm and jm.group(1) in t.upper())]
        svc_prefill = cleaned_tokens[0] if cleaned_tokens else ""
        ref_prefill = cleaned_tokens[1] if len(cleaned_tokens) > 1 else ""

        trig = body.get("trigger_id") or ""
        if not trig or trig == "CLI_SYNTHETIC_TEST":
            return

        try:
            client.views_open(
                trigger_id=trig,
                view=_build_pipeline_modal(_encode_meta(ch, rurl), svc_prefill, jira_prefill, ref_prefill),
            )
        except Exception as e:
            log.exception("/gitlab-pipeline modal open failed")
            if rurl.startswith("https://hooks.slack.com"):
                respond(response_type="ephemeral", text=f":warning: Could not open GitLab Pipeline modal: `{e}`")

    @app.command("/gitlab-create")
    def _cmd_gitlab_create(ack, body, command, client, respond):
        ack()
        raw = (command.get("text") or "").strip()
        ch = command.get("channel_id") or ""
        rurl = command.get("response_url") or ""

        jm = JIRA_KEY_RE.search(raw.upper())
        jira_prefill = jm.group(1) if jm else ""
        cleaned = [t for t in raw.split() if not (jm and jm.group(1) in t.upper())]
        grp_prefill, repo_prefill = "", ""
        if cleaned and "/" in cleaned[0]:
            full_p = clean_gitlab_target(cleaned[0])
            if "/" in full_p:
                grp_prefill, repo_prefill = full_p.rsplit("/", 1)

        trig = body.get("trigger_id") or ""
        if not trig or trig == "CLI_SYNTHETIC_TEST":
            return

        try:
            client.views_open(
                trigger_id=trig,
                view=_build_create_modal(_encode_meta(ch, rurl), grp_prefill, repo_prefill, jira_prefill),
            )
        except Exception as e:
            log.exception("/gitlab-create modal open failed")
            if rurl.startswith("https://hooks.slack.com"):
                respond(response_type="ephemeral", text=f":warning: Could not open GitLab Create modal: `{e}`")

    def _handle_pipeline_view_submit(ack, body, view, client):
        vals = (view.get("state") or {}).get("values") or {}
        svc_bid, svc = _extract_field_and_block(vals, "glp_svc_blk", ("svc", "service", "path", "project"))
        jira_bid, jira = _extract_field_and_block(vals, "glp_jira_blk", ("jira", "ticket"))
        env_bid, env_val = _extract_field_and_block(vals, "glp_env_blk", ("env",))
        _, mode_val = _extract_field_and_block(vals, "glp_mode_blk", ("mode", "method", "action"))
        _, ref_val = _extract_field_and_block(vals, "glp_ref_blk", ("ref", "branch", "tag", "sha"))

        svc, jira = svc.strip(), jira.strip()
        env_val = env_val.strip() or "preprod"
        mode_val = mode_val.strip() or "retry_latest"
        ref_val = ref_val.strip()

        errors = {}
        if not clean_gitlab_target(svc) and svc_bid in vals:
            errors[svc_bid] = "Enter a valid service name or GitLab repository URL/path."
        ok_j, jira_key, j_err = parse_and_validate_jira_fast(jira)
        if not ok_j and jira_bid in vals:
            errors[jira_bid] = j_err
        if is_prod_locked(env_val, ref_val) and env_bid in vals:
            errors[env_bid] = "PROD / PROD-IN restarts are locked. Select PREPROD (use /ccb for Production)."

        if errors:
            ack(response_action="errors", errors=errors)
            return

        ack()

        uid = ((body.get("user") or {}).get("id")) or ""
        origin_ch, rurl = _decode_meta(view.get("private_metadata") or "")

        _dispatch_gitlab_async(
            {
                "task": "run_pipeline",
                "service": svc,
                "jira": jira_key,
                "env": env_val,
                "mode": mode_val,
                "ref": ref_val,
                "uid": uid,
                "origin_ch": origin_ch,
                "rurl": rurl,
            },
            client,
        )

    def _handle_create_view_submit(ack, body, view, client):
        vals = (view.get("state") or {}).get("values") or {}
        _, team = _extract_field_and_block(vals, "glc_team_blk", ("team",))
        grp_bid, grp = _extract_field_and_block(vals, "glc_grp_blk", ("grp", "group", "namespace"))
        repo_bid, repo = _extract_field_and_block(vals, "glc_repo_blk", ("repo", "name", "project"))
        jira_bid, jira = _extract_field_and_block(vals, "glc_jira_blk", ("jira", "ticket"))

        team, grp, repo, jira = team.strip(), grp.strip(), repo.strip(), jira.strip()
        errors = {}
        if not clean_gitlab_target(grp) and grp_bid in vals:
            errors[grp_bid] = "Enter a valid GitLab group/subgroup path."
        if not repo and repo_bid in vals:
            errors[repo_bid] = "Enter a new repository name."
        ok_j, jira_key, j_err = parse_and_validate_jira_fast(jira)
        if not ok_j and jira_bid in vals:
            errors[jira_bid] = j_err

        if errors:
            ack(response_action="errors", errors=errors)
            return

        ack()

        uid = ((body.get("user") or {}).get("id")) or ""
        origin_ch, rurl = _decode_meta(view.get("private_metadata") or "")

        _dispatch_gitlab_async(
            {
                "task": "create_repo",
                "team": team,
                "group": grp,
                "repo": repo,
                "jira": jira_key,
                "wire_ci": True,
                "uid": uid,
                "origin_ch": origin_ch,
                "rurl": rurl,
            },
            client,
        )

    for _cid in set(["gitlab_pipeline_ops_modal"] + list(LEGACY_PIPELINE_CALLBACKS)):
        app.view(_cid)(_handle_pipeline_view_submit)

    for _cid in set(["gitlab_create_repo_modal"] + list(LEGACY_CREATE_CALLBACKS)):
        app.view(_cid)(_handle_create_view_submit)