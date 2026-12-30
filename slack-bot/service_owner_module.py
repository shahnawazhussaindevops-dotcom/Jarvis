import os
import re
import time
import logging
import requests
import yaml
from difflib import get_close_matches

log = logging.getLogger("service_owner_module")

GITLAB = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
PROJECT_ID = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
FILE_PATH = os.environ.get("GITLAB_OWNERS_FILE", "services.yaml")
USERS_FILE_PATH = os.environ.get("GITLAB_USERS_FILE", "user.yaml")
REF = os.environ.get("GITLAB_BRANCH", "main")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_cache = {"t": 0, "services": [], "users_map": {}}


def _fetch_gitlab_yaml(file_path):
    if not TOKEN:
        return None
    path = file_path.strip("/").replace("/", "%2F")
    url = f"{GITLAB}/api/v4/projects/{PROJECT_ID}/repository/files/{path}/raw"
    r = requests.get(
        url,
        headers={"PRIVATE-TOKEN": TOKEN},
        params={"ref": REF},
        timeout=10,
    )
    r.raise_for_status()
    return yaml.safe_load(r.text)


def _load_local_yaml(file_path):
    local_path = os.path.join(BASE_DIR, os.path.basename(file_path))
    if os.path.exists(local_path):
        with open(local_path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    return None


def _build_users_map(raw_users):
    """Maps normalized names, aliases, usernames, and Slack IDs -> Slack User ID (U...)."""
    lookup = {}
    if not raw_users:
        return lookup

    entries = []
    if isinstance(raw_users, dict):
        for container_key in ("users", "people", "members", "roster"):
            if isinstance(raw_users.get(container_key), (list, dict)):
                raw_users = raw_users[container_key]
                break

    if isinstance(raw_users, dict):
        for k, v in raw_users.items():
            if isinstance(v, dict):
                entries.append((v.get("name") or k, v.get("slack_id") or v.get("id") or v.get("slack"), v.get("aliases") or []))
            elif isinstance(v, str):
                entries.append((k, v, []))
    elif isinstance(raw_users, list):
        for item in raw_users:
            if isinstance(item, dict):
                entries.append((
                    item.get("name") or item.get("user") or item.get("full_name") or "",
                    item.get("slack_id") or item.get("id") or item.get("slack") or "",
                    item.get("aliases") or item.get("alias") or [],
                ))

    for name, uid, aliases in entries:
        uid_clean = str(uid or "").strip()
        if not re.match(r"^U[A-Z0-9]{6,}$", uid_clean):
            continue
        alias_list = [aliases] if isinstance(aliases, str) else list(aliases or [])
        for candidate in [name, uid_clean, *alias_list]:
            norm = re.sub(r"\s+", " ", str(candidate or "").strip().lower().lstrip("@"))
            if norm:
                lookup[norm] = uid_clean
                lookup[norm.replace(" ", ".")] = uid_clean

    return lookup


def load_services():
    now = time.time()
    if _cache["services"] and (now - _cache["t"] < 300):
        return _cache["services"]

    try:
        svc_doc = _fetch_gitlab_yaml(FILE_PATH)
    except Exception as e:
        log.warning("GitLab services fetch failed, trying local fallback: %s", e)
        svc_doc = _load_local_yaml(FILE_PATH)
        if not svc_doc and not _cache["services"]:
            raise

    try:
        usr_doc = _fetch_gitlab_yaml(USERS_FILE_PATH)
    except Exception as e:
        log.warning("GitLab user.yaml fetch failed, trying local fallback: %s", e)
        usr_doc = _load_local_yaml(USERS_FILE_PATH)

    services = svc_doc.get("services", []) if isinstance(svc_doc, dict) else (svc_doc or [])
    users_map = _build_users_map(usr_doc)

    _cache["services"] = services
    _cache["users_map"] = users_map
    _cache["t"] = now
    return services


def _resolve_person(entry, users_map):
    """Returns (display_text_with_mention, slack_uid_or_empty) for a single owner item."""
    raw_name = ""
    raw_uid = ""

    if isinstance(entry, dict):
        raw_name = str(
            entry.get("name")
            or entry.get("user")
            or entry.get("owner")
            or entry.get("handle")
            or ""
        ).strip()
        raw_uid = str(
            entry.get("slack_id")
            or entry.get("id")
            or entry.get("slack")
            or ""
        ).strip()
    else:
        token = str(entry or "").strip()
        if re.match(r"^<@(U[A-Z0-9]+)(?:\|[^>]+)?>$", token):
            m = re.match(r"^<@(U[A-Z0-9]+)", token)
            return token, m.group(1)
        if re.match(r"^U[A-Z0-9]{6,}$", token):
            return f"<@{token}>", token
        raw_name = token

    if not re.match(r"^U[A-Z0-9]{6,}$", raw_uid):
        for key in (raw_name, raw_uid):
            norm = re.sub(r"\s+", " ", str(key or "").strip().lower().lstrip("@"))
            if norm and norm in users_map:
                raw_uid = users_map[norm]
                break
            first = norm.split()[0] if norm else ""
            if first and first in users_map:
                raw_uid = users_map[first]
                break

    if raw_uid and re.match(r"^U[A-Z0-9]{6,}$", raw_uid):
        return f"<@{raw_uid}>", raw_uid
    return (raw_name or "Unknown"), ""


def _extract_tier_people(service_obj, tier, users_map):
    """Extracts all people for l1, l2, or l3 across single dicts, lists, or comma/slash strings."""
    candidates = []
    keys_for_tier = {
        "l1": ("l1", "l1s", "l1_owners", "l1_owner", "primary"),
        "l2": ("l2", "l2s", "l2_owners", "l2_owner", "secondary"),
        "l3": ("l3", "l3s", "l3_owners", "l3_owner", "escalation"),
    }.get(tier, (tier,))

    raw_val = None
    for k in keys_for_tier:
        if k in service_obj and service_obj[k] is not None:
            raw_val = service_obj[k]
            break

    if raw_val is None:
        return []

    def _collect(item):
        if item is None:
            return
        if isinstance(item, dict):
            # Could be {"name": ..., "slack_id": ...} OR {"members": [...]}
            if any(k in item for k in ("name", "user", "owner", "slack_id", "id", "slack")):
                candidates.append(item)
            for sub_k in ("members", "users", "owners", "list"):
                if sub_k in item:
                    _collect(item[sub_k])
        elif isinstance(item, list):
            for sub in item:
                _collect(sub)
        elif isinstance(item, str):
            for part in re.split(r"[,;/]+", item):
                part = part.strip()
                if part and part != "-":
                    candidates.append(part)

    _collect(raw_val)

    resolved = []
    seen_tokens = set()
    for c in candidates:
        tag_or_name, uid = _resolve_person(c, users_map)
        dedup_key = uid or tag_or_name.lower()
        if dedup_key and dedup_key not in seen_tokens:
            seen_tokens.add(dedup_key)
            resolved.append((tag_or_name, uid))
    return resolved


def find(query):
    q = query.strip().lower()
    services = load_services()
    names = {}
    for s in services:
        for n in [s.get("name", ""), *(s.get("aliases") or [])]:
            if n:
                names[str(n).lower()] = s
    if q in names:
        return names[q], []
    return None, get_close_matches(q, names.keys(), n=3, cutoff=0.5)


def build_blocks(s):
    users_map = _cache.get("users_map") or {}
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"Service: {s['name']}"[:150]}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Team:* {s.get('team', '-')}"
                    + (f"\n*Runbook:* <{s['runbook']}|link>" if s.get("runbook") else "")
                ),
            },
        },
    ]

    overflow_options = []
    for lvl in ("l1", "l2", "l3"):
        people = _extract_tier_people(s, lvl, users_map)
        if not people:
            continue

        formatted_mentions = ", ".join(disp for disp, _ in people)
        section = {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*{lvl.upper()}* - {formatted_mentions}"},
        }

        for disp, uid in people:
            if uid and uid.startswith("U") and len(overflow_options) <= 3:
                overflow_options.append({
                    "text": {"type": "plain_text", "text": f"DM {lvl.upper()} ({disp[:18]})"[:75]},
                    "value": f"dm|{uid}|{s['name']}",
                })
                if len(overflow_options) <= 4:
                    overflow_options.append({
                        "text": {"type": "plain_text", "text": f"Huddle {lvl.upper()} ({disp[:15]})"[:75]},
                        "value": f"huddle|{uid}|{s['name']}",
                    })

        blocks.append(section)

    if overflow_options:
        blocks.append({
            "type": "actions",
            "elements": [
                {
                    "type": "overflow",
                    "action_id": "so_overflow",
                    "options": overflow_options[:5],
                }
            ],
        })

    return blocks


def register(app):
    def _handle_lookup(respond, command):
        q = (command.get("text") or "").strip()
        if not q:
            return respond("Usage: `/service-owner <service name>`")
        try:
            s, close = find(q)
        except Exception as e:
            return respond(f"Could not read owners from GitLab: {e}")
        if not s:
            hint = ("Did you mean: " + ", ".join(f"`{c}`" for c in close)) if close else "No match."
            return respond(f"Service `{q}` not found. {hint}")
        respond(blocks=build_blocks(s), text=f"Owners for {s['name']}", response_type="ephemeral")

    @app.command("/service-owner")
    def cmd(ack, respond, command):
        ack()
        _handle_lookup(respond, command)

    @app.command("/service-owners")
    def cmd_plural(ack, respond, command):
        ack()
        _handle_lookup(respond, command)

    @app.action("so_overflow")
    def act(ack, body, client):
        ack()
        kind, uid, svc = body["actions"][0]["selected_option"]["value"].split("|")
        me = body["user"]["id"]
        dm = client.conversations_open(users=uid)["channel"]["id"]
        ch = body.get("channel", {}).get("id") or me
        if kind == "dm":
            client.chat_postMessage(channel=dm, text=f"<@{me}> is reaching out about *{svc}*. Please check.")
            client.chat_postEphemeral(channel=ch, user=me, text=f"Pinged <@{uid}> about {svc}.")
        else:
            client.chat_postMessage(channel=dm, text=f"<@{me}> wants a huddle about *{svc}*. Please join them.")
            client.chat_postEphemeral(
                channel=ch,
                user=me,
                text=f"Open your DM with <@{uid}> and click the headphone icon to start the huddle.",
            )