import os, re, json, time, logging, threading
from urllib.parse import quote
from datetime import datetime, date
from zoneinfo import ZoneInfo
import requests, yaml

log = logging.getLogger("noc_templates")
IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "/tmp/noc_posts_state.json"

GL_BASE = os.environ.get(
    "NOC_GITLAB_API",
    "https://gitlab.lenskart.com/api/v4/projects/tech_infra%2Fjarvis/repository/files/{}/raw?ref=main",
)

SOURCES = ["SLACK", "IRIS", "SPOG", "WHATSAPP", "NEWRELIC", "CUSTOMER", "STORE"]
SEVS = ["P0", "P1", "P2"]
ESC = ["Pending", "Acknowledged", "Working", "Resolved", "Not Picking Call"]
TRIAGE_ST = ["Not started", "In progress", "Done"]
IRIS_ST = ["Pending", "In progress", "Done"]
ALERT_ST = ["Open", "Acknowledged", "Muted", "Resolved"]

_cache = {}
_slack_users = {"ts": 0, "items": []}
_state_lock = threading.Lock()


def _token():
    for k in ("GITLAB_TOKEN", "GITLAB_PRIVATE_TOKEN", "GITLAB_API_TOKEN"):
        if os.environ.get(k):
            return os.environ[k].strip()
    return ""


def _load(name, ttl=300, fast_local_only=False):
    c = _cache.get(name)
    if c and time.time() - c[0] < ttl:
        return c[1]
    if not fast_local_only:
        tok = _token()
        try:
            url = GL_BASE.format(quote(name, safe=""))
            r = requests.get(
                url,
                headers={"PRIVATE-TOKEN": tok, "Authorization": f"Bearer {tok}"},
                timeout=4,
            )
            if r.status_code == 200 and "<html" not in r.text[:300].lower():
                data = yaml.safe_load(r.text)
                _cache[name] = (time.time(), data)
                return data
            log.warning("gitlab load %s unexpected status=%s", name, r.status_code)
        except Exception as e:
            log.warning("gitlab load %s failed: %s", name, e)
    if c:
        return c[1]
    local_p = os.path.join(BASE_DIR, name)
    if os.path.exists(local_p):
        try:
            with open(local_p, encoding="utf-8") as f:
                data = yaml.safe_load(f)
                if fast_local_only:
                    return data
                _cache[name] = (time.time(), data)
                return data
        except Exception:
            pass
    return None


def _refresh_slack_users_sync(client):
    """Synchronous Slack user cache refresh—safe on AWS Lambda (only called inside lazy/options handlers)."""
    if not client or time.time() - _slack_users["ts"] < 1800:
        return
    _slack_users["ts"] = time.time()
    try:
        items = []
        cursor = None
        for _ in range(3):
            resp = client.users_list(limit=200, cursor=cursor) if cursor else client.users_list(limit=200)
            for m in resp.get("members", []):
                if m.get("deleted") or m.get("is_bot") or m.get("id") == "USLACKBOT":
                    continue
                uid = m.get("id", "")
                prof = m.get("profile") or {}
                disp = (prof.get("real_name") or m.get("real_name") or m.get("name") or "").strip()
                handle = (prof.get("display_name") or m.get("name") or "").strip()
                if uid and disp:
                    items.append((disp, handle, uid))
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        if items:
            _slack_users["items"] = items
    except Exception as e:
        log.debug("users_list skip: %s", e)


def _people_map(client=None, fast_local_only=False):
    if not fast_local_only and client:
        _refresh_slack_users_sync(client)
    by_key = {}
    sid_to_name = {}
    directory = []
    seen_dir = set()

    def _add(name, sid, aliases=None):
        name = str(name or "").strip()
        sid = str(sid or "").strip() if sid else ""
        if sid.lower() in ("none", "null", "-"):
            sid = ""
        if not name and not sid:
            return
        disp = name or sid
        if sid:
            sid_to_name.setdefault(sid, disp)
        for k in [disp] + list(aliases or []):
            kn = str(k or "").strip().lower().lstrip("@")
            if kn:
                if kn not in by_key or (sid and not by_key[kn][1]):
                    by_key[kn] = (disp, sid)
                kn_dot = kn.replace(" ", ".")
                if kn_dot not in by_key or (sid and not by_key[kn_dot][1]):
                    by_key[kn_dot] = (disp, sid)
        dkey = (disp.lower(), sid)
        if dkey not in seen_dir:
            seen_dir.add(dkey)
            directory.append((disp, sid))

    for fname in ("jsn.user.yaml", "user.yaml"):
        d = _load(fname, fast_local_only=fast_local_only)
        if not d:
            continue
        root = d
        if isinstance(d, dict):
            for k in ("people", "users", "members", "roster"):
                if isinstance(d.get(k), (dict, list)):
                    root = d[k]
                    break
        if isinstance(root, dict):
            for k, v in root.items():
                if isinstance(v, dict):
                    sid = v.get("slack_id") or v.get("slack") or v.get("id") or ""
                    als = v.get("aliases") or v.get("alias") or []
                    if isinstance(als, str):
                        als = [als]
                    _add(v.get("name") or k, sid, [k] + list(als))
                elif isinstance(v, str):
                    _add(k, v if re.match(r"^U[A-Z0-9]{6,}$", v.strip()) else "")
        elif isinstance(root, list):
            for it in root:
                if isinstance(it, dict):
                    nm = it.get("name") or it.get("user") or it.get("full_name") or ""
                    sid = it.get("slack_id") or it.get("slack") or it.get("id") or ""
                    als = it.get("aliases") or it.get("alias") or []
                    if isinstance(als, str):
                        als = [als]
                    _add(nm, sid, als)

    for disp, handle, uid in _slack_users["items"]:
        _add(disp, uid, [handle] if handle else [])

    return by_key, sid_to_name, directory


def _fmt_person_ref(raw, by_key):
    s = str(raw or "").strip()
    if not s or s == "-":
        return ""
    if re.match(r"^<@U[A-Z0-9]+(?:\|[^>]+)?>$", s):
        return s
    if re.match(r"^U[A-Z0-9]{6,}$", s):
        return f"<@{s}>"
    lookup = s.lower().lstrip("@").strip()
    if lookup in by_key and by_key[lookup][1]:
        return f"<@{by_key[lookup][1]}>"
    first = lookup.split()[0] if lookup else ""
    if first and first in by_key and by_key[first][1]:
        return f"<@{by_key[first][1]}>"
    return s


def _services(client=None):
    d = _load("services.yaml")
    by_key, _, _ = _people_map(client, fast_local_only=True)
    out = {}
    if not d:
        return out

    OWNER_KEYS = (
        "service_owner", "service_owners", "owner", "owners", "owner_name",
        "primary_owner", "primary", "secondary_owner", "spoc", "poc",
        "l1", "l1_owner", "lead", "tech_lead", "dev_owner", "engineering_owner",
        "maintainer", "slack_id", "owner_slack_id", "slack", "contact", "contacts",
        "assignee", "user", "users",
    )
    SVC_NAME_KEYS = (
        "name", "service", "service_name", "app", "app_name",
        "application", "component", "system", "repo", "id",
    )

    def _norm_owner_val(val):
        if not val:
            return []
        if isinstance(val, str):
            parts = [p.strip() for p in re.split(r"[,;/]+", val) if p.strip() and p.strip() != "-"]
            return [_fmt_person_ref(p, by_key) for p in parts]
        if isinstance(val, list):
            res = []
            for item in val:
                res.extend(_norm_owner_val(item))
            return res
        if isinstance(val, dict):
            sid = val.get("slack_id") or val.get("slack") or val.get("id")
            if sid and re.match(r"^U[A-Z0-9]{6,}$", str(sid).strip()):
                return [f"<@{str(sid).strip()}>"]
            for k in ("name", "user", "owner", "handle", "email"):
                if val.get(k):
                    return _norm_owner_val(val[k])
        return []

    def _owner_from_dict(v):
        if not isinstance(v, dict):
            return ", ".join(dict.fromkeys(_norm_owner_val(v)))
        collected = []
        for k in OWNER_KEYS:
            if v.get(k):
                collected.extend(_norm_owner_val(v[k]))
        if not collected:
            for k, val in v.items():
                kl = str(k).lower()
                if any(w in kl for w in ("owner", "spoc", "poc", "lead", "slack")):
                    collected.extend(_norm_owner_val(val))
        if not collected:
            for k in ("team", "pod", "squad"):
                if v.get(k) and isinstance(v[k], str):
                    collected.append(v[k].strip())
        return ", ".join(dict.fromkeys(x for x in collected if x))

    def _walk(node, inherited_owner=""):
        if isinstance(node, dict):
            here_owner = _owner_from_dict(node) or inherited_owner
            svc_n = None
            for nk in SVC_NAME_KEYS:
                if isinstance(node.get(nk), str) and node[nk].strip():
                    svc_n = node[nk].strip()
                    break
            if svc_n and "services" not in node:
                out[svc_n] = here_owner
                return
            if "services" in node and isinstance(node["services"], (list, dict)):
                _walk(node["services"], here_owner)
                for k, v in node.items():
                    if k != "services" and isinstance(v, (dict, list)) and k not in OWNER_KEYS:
                        _walk(v, here_owner)
                return
            for k, v in node.items():
                ks = str(k).strip()
                if not ks or ks in OWNER_KEYS or ks in ("team", "pod", "description", "tier", "severity"):
                    continue
                if isinstance(v, dict):
                    if "services" in v or any(isinstance(vv, (list, dict)) for kk, vv in v.items() if kk not in OWNER_KEYS):
                        sub_own = _owner_from_dict(v) or here_owner
                        if "services" in v:
                            _walk(v["services"], sub_own)
                        else:
                            out[ks] = sub_own
                    else:
                        out[ks] = _owner_from_dict(v) or here_owner
                elif isinstance(v, list):
                    if v and all(isinstance(x, dict) and any(nk in x for nk in SVC_NAME_KEYS) for x in v):
                        _walk(v, here_owner)
                    else:
                        own_list = _norm_owner_val(v)
                        out[ks] = ", ".join(dict.fromkeys(own_list)) if own_list else here_owner
                else:
                    out[ks] = _owner_from_dict(v) or here_owner
        elif isinstance(node, list):
            for it in node:
                if isinstance(it, dict):
                    _walk(it, inherited_owner)
                elif isinstance(it, str) and it.strip():
                    out.setdefault(it.strip(), inherited_owner)

    _walk(d)
    return out


def _parse_any_date(val, ref_year=None):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s or len(s) > 35:
        return None
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s, flags=re.I)
    s = re.sub(r"^[A-Za-z]{3,9},\s*", "", s)
    s = re.sub(r"\s*\([A-Za-z]{3,9}\)$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    for f in (
        "%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d",
        "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y",
        "%d-%b-%y", "%d-%m-%y", "%d/%m/%y", "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    yr = ref_year or datetime.now(IST).year
    for f in ("%d-%b", "%d-%B", "%d %b", "%d %B", "%b %d", "%B %d"):
        try:
            return datetime.strptime(f"{s} {yr}", f"{f} %Y").date()
        except ValueError:
            pass
    return None


def _match_date_or_range(raw, target_date):
    d = _parse_any_date(raw, target_date.year)
    if d is not None:
        return True, d == target_date
    if isinstance(raw, str):
        m = re.split(r"\s+(?:to|-|–|—)\s+", raw.strip(), maxsplit=1)
        if len(m) == 2:
            d1 = _parse_any_date(m[0], target_date.year)
            d2 = _parse_any_date(m[1], target_date.year)
            if d1 and d2:
                return True, d1 <= target_date <= d2
    return False, False


def _hour_in_shift(shift_label, cur_hour):
    s = str(shift_label or "").lower().strip()
    m = re.search(r"(\d{1,2})(?::\d{2})?\s*(am|pm)?\s*[-–to]+\s*(\d{1,2})(?::\d{2})?\s*(am|pm)?", s)
    if not m:
        return False
    h1, ap1, h2, ap2 = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)

    def _to24(h, ap):
        if not ap:
            return h % 24
        if ap == "am":
            return 0 if h == 12 else h
        return 12 if h == 12 else h + 12

    s24, e24 = _to24(h1, ap1), _to24(h2, ap2)
    if s24 < e24:
        return s24 <= cur_hour < e24
    return cur_hour >= s24 or cur_hour < e24


def _extract_shift_people(node, team_hint=""):
    IGNORE_KEYS = {"date", "day", "weekday", "month", "year", "notes", "comment"}
    TIME_RE = re.compile(r"^\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*[-–to]+\s*\d{1,2}", re.I)
    res = []
    if isinstance(node, str):
        s = node.strip()
        if not s or s.lower() in ("none", "null", "-", "na", "n/a", "off"):
            return res
        if _parse_any_date(s) is not None or TIME_RE.match(s):
            return res
        cur_team = team_hint
        for chunk in s.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if " - " in chunk or ("-" in chunk and not chunk.startswith("<@")):
                parts = chunk.split("-", 1)
                lhs, rhs = parts[0].strip(), parts[1].strip()
                if lhs and rhs and len(lhs) <= 25:
                    cur_team = lhs
                    for sub in re.split(r"[/&+]+", rhs):
                        if sub.strip():
                            res.append((sub.strip(), cur_team))
                    continue
            for sub in re.split(r"[/&+]+", chunk):
                if sub.strip():
                    res.append((sub.strip(), cur_team))
    elif isinstance(node, list):
        for it in node:
            res.extend(_extract_shift_people(it, team_hint))
    elif isinstance(node, dict):
        if "name" in node and isinstance(node["name"], str):
            th = node.get("team") or node.get("pod") or node.get("role") or team_hint
            res.append((node["name"].strip(), str(th or "").strip()))
            return res
        for k, v in node.items():
            ks = str(k).strip()
            if ks.lower() in IGNORE_KEYS:
                continue
            next_team = team_hint if TIME_RE.match(ks) or ks.lower() in ("shifts", "oncall", "on_call", "members", "people") else ks
            res.extend(_extract_shift_people(v, next_team))
    return res


def _extract_for_date(yaml_data, target_date, cur_hour):
    if not yaml_data:
        return []
    saw_date = [False]
    matched_now = []
    matched_today = []

    def _collect_from_day_entry(entry, team_hint=""):
        if isinstance(entry, dict) and isinstance(entry.get("shifts"), dict):
            for sh_k, sh_v in entry["shifts"].items():
                ppl = _extract_shift_people(sh_v, team_hint)
                if _hour_in_shift(sh_k, cur_hour):
                    matched_now.extend(ppl)
                else:
                    matched_today.extend(ppl)
            for k, v in entry.items():
                if k not in ("shifts", "date", "Date", "day", "Day"):
                    matched_today.extend(_extract_shift_people(v, k if not team_hint else team_hint))
        elif isinstance(entry, dict):
            has_hour_keys = any(_hour_in_shift(k, 0) or _hour_in_shift(k, 12) for k in entry.keys())
            if has_hour_keys:
                for sh_k, sh_v in entry.items():
                    ppl = _extract_shift_people(sh_v, team_hint)
                    if _hour_in_shift(sh_k, cur_hour):
                        matched_now.extend(ppl)
                    else:
                        matched_today.extend(ppl)
            else:
                matched_today.extend(_extract_shift_people(entry, team_hint))
        else:
            matched_today.extend(_extract_shift_people(entry, team_hint))

    def _walk(node, team_hint=""):
        if isinstance(node, dict):
            for dk in ("date", "Date", "day_date", "oncall_date"):
                if dk in node:
                    is_dt, ok = _match_date_or_range(node[dk], target_date)
                    if is_dt:
                        saw_date[0] = True
                        if ok:
                            _collect_from_day_entry(node, team_hint)
                        return
            s_raw = node.get("start_date") or node.get("start") or node.get("from")
            e_raw = node.get("end_date") or node.get("end") or node.get("to")
            if s_raw and e_raw:
                d1 = _parse_any_date(s_raw, target_date.year)
                d2 = _parse_any_date(e_raw, target_date.year)
                if d1 and d2:
                    saw_date[0] = True
                    if d1 <= target_date <= d2:
                        _collect_from_day_entry(node, team_hint)
                    return
            for k, v in node.items():
                is_dt, ok = _match_date_or_range(k, target_date)
                if is_dt:
                    saw_date[0] = True
                    if ok:
                        _collect_from_day_entry(v, team_hint)
                else:
                    ks = str(k).strip()
                    nt = team_hint if ks.lower() in ("roster", "schedule", "dates", "oncall", "teams", "data") else ks
                    _walk(v, nt)
        elif isinstance(node, list):
            for it in node:
                _walk(it, team_hint)

    _walk(yaml_data)
    if not saw_date[0]:
        matched_today.extend(_extract_shift_people(yaml_data, ""))

    ordered = []
    seen = set()
    for nm, tm in matched_now:
        key = nm.lower()
        if key not in seen:
            seen.add(key)
            ordered.append((nm, tm, True))
    for nm, tm in matched_today:
        key = nm.lower()
        if key not in seen:
            seen.add(key)
            ordered.append((nm, tm, False))
    return ordered


def _today_oncalls(client=None):
    now = datetime.now(IST)
    today = now.date()
    cur_h = now.hour
    by_key, _, _ = _people_map(client, fast_local_only=False)

    def _format_items(raw_items, default_tag):
        out = []
        seen_vals = set()
        for nm, tm, is_now in raw_items:
            val = _fmt_person_ref(nm, by_key)
            if not val or val in seen_vals:
                continue
            seen_vals.add(val)
            lk = nm.lower().lstrip("@").strip()
            disp = by_key[lk][0] if lk in by_key else nm.strip()
            tag_parts = [tm or default_tag]
            if is_now:
                tag_parts.append("Now")
            else:
                tag_parts.append(today.strftime("%d %b"))
            label = f"{disp} ({' • '.join(p for p in tag_parts if p)})"
            out.append((label[:75], val[:75]))
        return out

    jsn_data = _load("Jsn.yaml")
    jsn_raw = list(_extract_for_date(jsn_data, today, cur_h) or [])
    if isinstance(jsn_data, dict) and isinstance(jsn_data.get("nexs_scm"), list):
        from datetime import timedelta
        for row in jsn_data["nexs_scm"]:
            if not isinstance(row, dict) or not row.get("start"):
                continue
            st = row["start"]
            if isinstance(st, str):
                try:
                    st = datetime.strptime(st.strip()[:10], "%Y-%m-%d").date()
                except Exception:
                    continue
            elif isinstance(st, datetime):
                st = st.date()
            if hasattr(st, "year") and st <= today <= (st + timedelta(days=6)):
                for rk, lbl in (("dev_l1", "nexs-scm L1"), ("lead_l2", "nexs-scm L2"), ("qa", "nexs-scm QA"), ("shadow", "nexs-scm Shadow")):
                    val = row.get(rk)
                    names = val if isinstance(val, list) else ([val] if val else [])
                    for nm in names:
                        if nm and str(nm).strip() not in ("-", "None", "null"):
                            jsn_raw.append((str(nm).strip(), lbl, False))
    jsn_items = _format_items(jsn_raw, "JSN")
    infra_items = _format_items(_extract_for_date(_load("roaster.yaml"), today, cur_h), "Infra")
    return today, jsn_items, infra_items


def _o(label, val=None):
    lbl = str(label or "-")[:75]
    v = str(val if val is not None else label)[:75]
    return {"text": {"type": "plain_text", "text": lbl}, "value": v}


def _display_for_val(val, sid_to_name):
    m = re.match(r"^<@(U[A-Z0-9]+)(?:\|([^>]+))?>$", str(val).strip())
    if m:
        uid, pipe = m.group(1), m.group(2)
        return sid_to_name.get(uid) or pipe or f"@{uid}"
    return str(val)


def _val(vals, bid_prefix):
    if not vals:
        return ""
    block = vals.get(bid_prefix)
    action_key = bid_prefix
    if block is None:
        for k, v in vals.items():
            if k == bid_prefix or k.startswith(bid_prefix + "_"):
                block = v
                break
    if not block or not isinstance(block, dict):
        return ""
    e = block.get(action_key) or next(iter(block.values()), {}) or {}
    if e.get("selected_options") is not None:
        return [o["value"] for o in e["selected_options"]]
    if e.get("selected_option"):
        return e["selected_option"]["value"]
    if e.get("selected_conversation"):
        return e["selected_conversation"]
    if e.get("files") is not None:
        return e["files"]
    return e.get("value") or ""


def _select(bid, label, options, cur_val="", optional=False):
    opts = [_o(x) for x in options]
    el = {"type": "static_select", "action_id": bid, "options": opts}
    if cur_val and cur_val in options:
        el["initial_option"] = _o(cur_val)
    return {
        "type": "input",
        "block_id": bid,
        "optional": optional,
        "label": {"type": "plain_text", "text": label},
        "element": el,
    }


def _text(bid, action_id, label, cur_val="", optional=True, placeholder="", multiline=False):
    el = {"type": "plain_text_input", "action_id": action_id}
    if multiline:
        el["multiline"] = True
    if cur_val and cur_val != "-":
        el["initial_value"] = str(cur_val)
    if placeholder:
        el["placeholder"] = {"type": "plain_text", "text": placeholder[:150]}
    return {
        "type": "input",
        "block_id": bid,
        "optional": optional,
        "label": {"type": "plain_text", "text": label},
        "element": el,
    }


def _person_multi(bid, label, cur_list, sid_to_name, today_str):
    el = {
        "type": "multi_external_select",
        "action_id": bid,
        "min_query_length": 0,
        "placeholder": {
            "type": "plain_text",
            "text": f"Today's ({today_str}) on-calls or type any name",
        },
    }
    clean = [x for x in (cur_list or []) if x and x != "-"]
    if clean:
        el["initial_options"] = [_o(_display_for_val(x, sid_to_name), x) for x in clean]
    return {
        "type": "input",
        "block_id": bid,
        "optional": True,
        "label": {"type": "plain_text", "text": label},
        "element": el,
    }


def _state_from_vals(vals):
    def _as_list(v):
        if isinstance(v, list):
            return v
        if isinstance(v, str) and v.strip() and v.strip() != "-":
            return [x.strip() for x in v.split(",") if x.strip()]
        return []

    return {
        "src": _val(vals, "noc_source"),
        "slink": _val(vals, "noc_source_link"),
        "desc": _val(vals, "noc_description"),
        "med_extra": _val(vals, "noc_media_links"),
        "sev": _val(vals, "noc_severity"),
        "svc": _as_list(_val(vals, "noc_services")),
        "own": _val(vals, "noc_owners"),
        "start": _val(vals, "noc_start"),
        "meet": _val(vals, "noc_meeting"),
        "l1": _as_list(_val(vals, "noc_l1")),
        "l1s": _val(vals, "noc_l1_st"),
        "tri": _val(vals, "noc_triage"),
        "iris": _val(vals, "noc_iris"),
        "l2": _as_list(_val(vals, "noc_l2")),
        "l2s": _val(vals, "noc_l2_st"),
        "l3": _as_list(_val(vals, "noc_l3")),
        "l3s": _val(vals, "noc_l3_st"),
        "ast": _val(vals, "noc_alert_status"),
        "res": _val(vals, "noc_resolution"),
        "mttd": _val(vals, "noc_mttd"),
        "mttr": _val(vals, "noc_mttr"),
        "dest": _val(vals, "noc_dest"),
    }


def build_view(kind, channel, st=None, rev=0, mode="create", edit_ch="", edit_ts="", rep="", include_file_input=True, client=None):
    st = st or {}
    # ZERO network calls during modal open! Only read local/in-memory map if initial_options exist on edit.
    has_people = any(st.get(k) for k in ("l1", "l2", "l3"))
    _, sid_to_name, _ = _people_map(None, fast_local_only=True) if has_people else ({}, {}, [])
    today_str = datetime.now(IST).strftime("%d %b")

    svc_el = {
        "type": "multi_external_select",
        "action_id": "noc_services",
        "min_query_length": 0,
        "placeholder": {"type": "plain_text", "text": "Search services.yaml or type custom service"},
    }
    cur_svcs = [s for s in (st.get("svc") or []) if s and s != "-"]
    if cur_svcs:
        svc_el["initial_options"] = [_o(s, s) for s in cur_svcs]

    b = [
        _select("noc_source", "Source", SOURCES, st.get("src", "")),
        _text("noc_source_link", "noc_source_link", "Source Link (Optional)", st.get("slink", ""), True, "Paste Slack thread / IRIS / Grafana / alert URL"),
    ]

    if kind == "alert":
        b.append(
            _text(
                "noc_description",
                "noc_description",
                "Description (Optional)",
                st.get("desc", ""),
                True,
                "Add alert description, error message, or impact details",
                multiline=True,
            )
        )

    if include_file_input:
        b.append({
            "type": "input",
            "block_id": "noc_media",
            "optional": True,
            "label": {"type": "plain_text", "text": "Attach Media (Optional - Screenshot, PDF, Logs)"},
            "element": {"type": "file_input", "action_id": "noc_media", "max_files": 5},
        })
        if st.get("med_extra"):
            b.append(_text("noc_media_links", "noc_media_links", "Attached Media Links (Editable)", st.get("med_extra", ""), True))
    else:
        b.append(_text("noc_media_links", "noc_media_links", "Media / Screenshot / PDF Link (Optional)", st.get("med_extra", ""), True, "Paste file link (add files:read scope in Slack App for file upload picker)"))

    b += [
        _select("noc_severity", "Severity", SEVS, st.get("sev", "")),
        {
            "type": "input",
            "block_id": "noc_services",
            "dispatch_action": True,
            "label": {"type": "plain_text", "text": "Services & Systems Impacted"},
            "element": svc_el,
        },
        _text(
            f"noc_owners_{rev}",
            "noc_owners",
            "Service Owner(s) - Auto-filled from services.yaml & Editable",
            st.get("own", ""),
            True,
            "Auto-fills on service pick, or type/edit manually",
        ),
    ]

    if kind == "incident":
        default_start = st.get("start") or datetime.now(IST).strftime("%Y-%m-%d %H:%M")
        b += [
            _text("noc_start", "noc_start", "Downtime/Regression Start Time (IST)", default_start, False),
            _text("noc_meeting", "noc_meeting", "Meeting Link (Optional)", st.get("meet", ""), True, "Paste Google Meet / Zoom link"),
        ]

    b += [
        _person_multi("noc_l1", "Escalated To (L1) - Name", st.get("l1"), sid_to_name, today_str),
        _select("noc_l1_st", "Escalated To (L1) - Status", ESC, st.get("l1s", ""), True),
        _select("noc_triage", "NOC Triaging - Status", TRIAGE_ST, st.get("tri", ""), True),
        _select("noc_iris", "IRIS RCA - Status", IRIS_ST, st.get("iris", ""), True),
        _person_multi("noc_l2", ">3 mins - Escalated To (L2) - Name", st.get("l2"), sid_to_name, today_str),
        _select("noc_l2_st", ">3 mins - Escalated To (L2) - Status", ESC, st.get("l2s", ""), True),
        _person_multi("noc_l3", ">10 mins - Escalated To (L3) - Name", st.get("l3"), sid_to_name, today_str),
        _select("noc_l3_st", ">10 mins - Escalated To (L3) - Status", ESC, st.get("l3s", ""), True),
    ]

    if kind == "alert":
        b.append(_select("noc_alert_status", "Alert Status", ALERT_ST, st.get("ast", "")))
    else:
        b.append(_text("noc_resolution", "noc_resolution", "Resolution Time (blank if ongoing)", st.get("res", ""), True))

    b += [
        _text("noc_mttd", "noc_mttd", "MTTD (e.g. 4m)", st.get("mttd", ""), True),
        _text("noc_mttr", "noc_mttr", "MTTR (e.g. 25m)", st.get("mttr", ""), True),
    ]

    if mode == "create":
        dest_el = {
            "type": "conversations_select",
            "action_id": "noc_dest",
            "default_to_current_conversation": True,
        }
        if st.get("dest"):
            dest_el["initial_conversation"] = st["dest"]
        b.append({
            "type": "input",
            "block_id": "noc_dest",
            "label": {"type": "plain_text", "text": "Post to (Channel or DM)"},
            "element": dest_el,
        })

    meta = {
        "kind": kind,
        "channel": channel,
        "rev": rev,
        "mode": mode,
        "ech": edit_ch,
        "ets": edit_ts,
        "rep": rep,
        "fi": include_file_input,
        "med_prev": st.get("med_extra", ""),
    }
    return {
        "type": "modal",
        "callback_id": f"noc_{kind}_modal",
        "private_metadata": json.dumps(meta)[:2950],
        "title": {"type": "plain_text", "text": f"{'Edit' if mode == 'edit' else 'NOC'} {kind.title()}"[:24]},
        "submit": {"type": "plain_text", "text": "Save" if mode == "edit" else "Post"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": b,
    }


def _open_modal_safe(client, trigger_id, kind, channel, st=None, mode="create", edit_ch="", edit_ts="", rep=""):
    try:
        v = build_view(kind, channel, st=st, rev=0, mode=mode, edit_ch=edit_ch, edit_ts=edit_ts, rep=rep, include_file_input=True)
        client.views_open(trigger_id=trigger_id, view=v)
    except Exception as e:
        log.warning("views_open with file_input failed (%s), retrying fallback", e)
        v = build_view(kind, channel, st=st, rev=0, mode=mode, edit_ch=edit_ch, edit_ts=edit_ts, rep=rep, include_file_input=False)
        client.views_open(trigger_id=trigger_id, view=v)


def _warm_caches(client):
    """Runs inside lazy=[] AFTER Slack receives HTTP 200—pre-warms GitLab & Slack user caches."""
    for fn in ("services.yaml", "Jsn.yaml", "jsn.user.yaml", "roaster.yaml", "user.yaml"):
        _load(fn)
    _refresh_slack_users_sync(client)


def _save_post_state(ch, ts, data):
    with _state_lock:
        store = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, encoding="utf-8") as f:
                    store = json.load(f)
            except Exception:
                store = {}
        store[f"{ch}:{ts}"] = data
        if len(store) > 500:
            for old_k in list(store.keys())[:-500]:
                store.pop(old_k, None)
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(store, f)
        except Exception as e:
            log.warning("save state failed: %s", e)


def _load_post_state(ch, ts, fallback_json=""):
    with _state_lock:
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, encoding="utf-8") as f:
                    store = json.load(f)
                if f"{ch}:{ts}" in store:
                    return store[f"{ch}:{ts}"]
            except Exception:
                pass
    if fallback_json:
        try:
            return json.loads(fallback_json)
        except Exception:
            pass
    return {}


def _rich_cell(val_str, bold=False):
    s = str(val_str if val_str is not None else "-").strip() or "-"
    token_re = re.compile(r"(<@U[A-Z0-9]+(?:\|[^>]+)?>|<(https?://[^>|]+)(?:\|([^>]+))?>|https?://\S+)")
    elems = []
    pos = 0
    style = {"style": {"bold": True}} if bold else {}

    for m in token_re.finditer(s):
        if m.start() > pos:
            chunk = s[pos:m.start()]
            if chunk:
                elems.append({"type": "text", "text": chunk, **style})
        tok = m.group(0)
        if tok.startswith("<@U"):
            uid = re.match(r"^<@(U[A-Z0-9]+)", tok).group(1)
            elems.append({"type": "user", "user_id": uid})
        elif tok.startswith("<http"):
            url, lbl = m.group(2), m.group(3)
            elems.append({"type": "link", "url": url, "text": (lbl or "Open Link")[:80], **style})
        else:
            url = tok.rstrip(".,);>")
            tail = tok[len(url):]
            lbl = "Open Link" if len(url) > 42 else url
            elems.append({"type": "link", "url": url, "text": lbl, **style})
            if tail:
                elems.append({"type": "text", "text": tail, **style})
        pos = m.end()

    if pos < len(s):
        rem = s[pos:]
        if rem:
            elems.append({"type": "text", "text": rem, **style})
    if not elems:
        elems = [{"type": "text", "text": "-", **style}]
    return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": elems}]}


def _build_message_blocks(kind, rows, st_compact):
    sev = st_compact.get("sev") or "-"
    src = st_compact.get("src") or "-"
    badge = "🚨" if kind == "alert" else "🔥"
    btn_val = json.dumps(st_compact, separators=(",", ":"))
    if len(btn_val) > 1950:
        slim = dict(st_compact)
        slim["desc"] = (slim.get("desc") or "")[:300]
        slim["med_extra"] = (slim.get("med_extra") or "")[:300]
        slim["slink"] = (slim.get("slink") or "")[:300]
        btn_val = json.dumps(slim, separators=(",", ":"))
    if len(btn_val) > 1950:
        slim = dict(st_compact)
        slim["desc"] = (slim.get("desc") or "")[:100]
        slim["med_extra"] = ""
        slim["slink"] = (slim.get("slink") or "")[:150]
        btn_val = json.dumps(slim, separators=(",", ":"))[:1950]

    header_section = {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"{badge} *{kind.title()} Description*  •  *{sev}*  •  *{src}*"},
        "accessory": {
            "type": "button",
            "text": {"type": "plain_text", "text": "✏️ Edit", "emoji": True},
            "action_id": "noc_edit_msg",
            "value": btn_val,
        },
    }

    table_rows = [[_rich_cell("Field", bold=True), _rich_cell("Details", bold=True)]]
    for k, val in rows:
        table_rows.append([_rich_cell(k, bold=False), _rich_cell(val, bold=False)])

    table_block = {
        "type": "table",
        "column_settings": [
            {"align": "left", "is_wrapped": True},
            {"align": "left", "is_wrapped": True},
        ],
        "rows": table_rows,
    }

    compact_lines = [f"*{k}:* {val}" for k, val in rows]
    fallback_blocks = [
        header_section,
        {"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(compact_lines)[:2950]}},
    ]
    return [header_section, table_block], fallback_blocks


def _resolve_dest_channel(client, dest):
    if dest and dest.startswith("U"):
        return client.conversations_open(users=dest)["channel"]["id"]
    return dest


def _post_or_update(client, dest_ch, summary_text, primary_blocks, fallback_blocks, edit_ts=""):
    def _send(blks):
        if edit_ts:
            return client.chat_update(channel=dest_ch, ts=edit_ts, text=summary_text, blocks=blks)
        return client.chat_postMessage(channel=dest_ch, text=summary_text, blocks=blks)

    try:
        return _send(primary_blocks)
    except Exception as e:
        err = str(e)
        if not edit_ts and "not_in_channel" in err and dest_ch.startswith("C"):
            try:
                client.conversations_join(channel=dest_ch)
                return _send(primary_blocks)
            except Exception:
                pass
        log.warning("native table block fallback (%s)", e)
        return _send(fallback_blocks)


def _share_uploaded_files_in_thread(client, uploaded_files, channel_id, thread_ts):
    if not uploaded_files:
        return
    tok = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    if not tok:
        return
    for fobj in uploaded_files:
        try:
            fid = fobj.get("id")
            fname = fobj.get("name") or f"attachment_{fid}"
            dl_url = fobj.get("url_private_download") or fobj.get("url_private")
            if not dl_url and fid:
                info = client.files_info(file=fid).get("file") or {}
                dl_url = info.get("url_private_download") or info.get("url_private")
                fname = info.get("name") or fname
            if not dl_url:
                continue
            r = requests.get(dl_url, headers={"Authorization": f"Bearer {tok}"}, timeout=15)
            if r.status_code == 200 and r.content:
                tmp_path = f"/tmp/noc_{int(time.time())}_{re.sub(r'[^A-Za-z0-9._-]', '_', fname)}"
                with open(tmp_path, "wb") as wf:
                    wf.write(r.content)
                try:
                    client.files_upload_v2(
                        channel=channel_id,
                        thread_ts=thread_ts,
                        file=tmp_path,
                        title=fname,
                        initial_comment=f"📎 Attached media: *{fname}*",
                    )
                finally:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
        except Exception as ex:
            log.debug("thread media share skipped: %s", ex)


def _auto_reply_apm_cards(client, channel_id, thread_ts, services_list):
    """Automatically posts Deep APM Status card(s) into the newly created /noc-alert thread."""
    if not channel_id or not thread_ts or not services_list:
        return
    try:
        import apm_status_module
    except Exception as e:
        log.warning("Could not import apm_status_module for auto thread reply: %s", e)
        return

    seen_apps = set()
    for raw_svc in services_list[:3]:
        svc = str(raw_svc or "").strip()
        if not svc or svc == "-":
            continue
        try:
            bundle = apm_status_module.fetch_deep_telemetry(svc, win_key="30m")
            if not bundle:
                continue
            app_name = bundle.get("app_name") or svc
            if app_name.lower() in seen_apps:
                continue
            seen_apps.add(app_name.lower())
            blocks = apm_status_module.build_channel_card_blocks(bundle, thread_ts=thread_ts)
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=thread_ts,
                text=f"Auto APM Telemetry for {app_name}",
                blocks=blocks,
            )
        except Exception as ex:
            log.warning("Auto APM thread reply skipped for %s: %s", svc, ex)


def _dedup_groups(groups):
    seen = set()
    clean_groups = []
    total = 0
    for title, opts in groups:
        g_opts = []
        for lbl, val in opts:
            if not val or val in seen:
                continue
            seen.add(val)
            g_opts.append(_o(lbl, val))
            total += 1
            if total >= 95:
                break
        if g_opts:
            clean_groups.append({"label": {"type": "plain_text", "text": title[:75]}, "options": g_opts})
        if total >= 95:
            break
    return clean_groups


def register(app):
    # Open modal immediately (<150ms, zero GitLab calls), then warm caches lazily after HTTP 200!
    def _ack_inc(ack, body, client):
        ack()
        _open_modal_safe(client, body["trigger_id"], "incident", body["channel_id"], rep=body["user_id"])

    def _ack_alr(ack, body, client):
        ack()
        _open_modal_safe(client, body["trigger_id"], "alert", body["channel_id"], rep=body["user_id"])

    app.command("/noc-incident")(ack=_ack_inc, lazy=[_warm_caches])
    app.command("/noc-alert")(ack=_ack_alr, lazy=[_warm_caches])

    @app.options("noc_services")
    def _svc_opts(ack, body, client):
        q = (body.get("value") or "").strip()
        ql = q.lower()
        smap = _services(client)
        all_names = sorted(smap.keys())
        prefix = [n for n in all_names if n.lower().startswith(ql)]
        substr = [n for n in all_names if ql in n.lower() and not n.lower().startswith(ql)]
        matched = (prefix + substr)[:95]
        opts = []
        if q and q.lower() not in {n.lower() for n in matched}:
            opts.append(_o(f"✏️ Custom: {q}", q))
        for n in matched:
            opts.append(_o(n, n))
        ack(options=opts[:100])

    def _people_opts_handler(ack, body, client):
        q = (body.get("value") or "").strip()
        ql = q.lower().lstrip("@")
        today_dt, jsn_today, infra_today = _today_oncalls(client)
        t_lbl = today_dt.strftime("%d %b")

        if not q:
            groups = _dedup_groups([
                (f"Today's On-Call ({t_lbl})", jsn_today),
                (f"Today's NOC / Infra ({t_lbl})", infra_today),
            ])
            if groups:
                ack(option_groups=groups)
            else:
                ack(options=[])
            return

        _, _, directory = _people_map(client, fast_local_only=False)
        custom_grp = [(f"✏️ Use custom name: {q}", q)]
        today_matches = [
            (lbl, val) for lbl, val in (jsn_today + infra_today)
            if ql in lbl.lower() or ql in val.lower()
        ]
        other_matches = []
        for disp, sid in directory:
            if ql in disp.lower() or ql in disp.lower().replace(" ", "."):
                val = f"<@{sid}>" if sid else disp
                other_matches.append((disp, val))

        groups = _dedup_groups([
            ("Custom / Editable Name", custom_grp),
            (f"Today's On-Call ({t_lbl})", today_matches),
            ("Other Team / Slack Members", other_matches[:50]),
        ])
        if groups:
            ack(option_groups=groups)
        else:
            ack(options=[_o(f"✏️ Use: {q}", q)])

    for lv in ("l1", "l2", "l3"):
        app.options(f"noc_{lv}")(_people_opts_handler)

    def _ack_only(ack):
        ack()

    def _lazy_svc_pick(body, client):
        view = body["view"]
        meta = json.loads(view["private_metadata"])
        vals = view["state"]["values"]
        st = _state_from_vals(vals)
        if not st.get("med_extra") and meta.get("med_prev"):
            st["med_extra"] = meta["med_prev"]

        smap = _services(client)
        auto_owners = []
        for p in st["svc"]:
            if smap.get(p):
                for part in smap[p].split(","):
                    part = part.strip()
                    if part and part not in auto_owners:
                        auto_owners.append(part)
        st["own"] = ", ".join(auto_owners)
        new_rev = int(meta.get("rev", 0)) + 1
        updated_view = build_view(
            meta["kind"],
            meta["channel"],
            st=st,
            rev=new_rev,
            mode=meta.get("mode", "create"),
            edit_ch=meta.get("ech", ""),
            edit_ts=meta.get("ets", ""),
            rep=meta.get("rep", ""),
            include_file_input=meta.get("fi", True),
        )
        client.views_update(view_id=view["id"], view=updated_view)

    app.action("noc_services")(ack=_ack_only, lazy=[_lazy_svc_pick])

    def _ack_edit_btn(ack, body, client):
        ack()
        ch = (body.get("channel") or {}).get("id") or ""
        msg = body.get("message") or {}
        ts = msg.get("ts") or ""
        act = (body.get("actions") or [{}])[0]
        saved = _load_post_state(ch, ts, act.get("value") or "")
        kind = saved.get("kind") or ("incident" if "Incident" in json.dumps(msg.get("blocks", [])) else "alert")
        rep = saved.get("rep") or body["user"]["id"]
        _open_modal_safe(
            client,
            body["trigger_id"],
            kind,
            ch,
            st=saved,
            mode="edit",
            edit_ch=ch,
            edit_ts=ts,
            rep=rep,
        )

    app.action("noc_edit_msg")(ack=_ack_edit_btn, lazy=[_warm_caches])

    def _submit(body, client, view):
        meta = json.loads(view["private_metadata"])
        kind = meta["kind"]
        mode = meta.get("mode", "create")
        vals = view["state"]["values"]
        st = _state_from_vals(vals)
        st["kind"] = kind
        rep_id = meta.get("rep") or body["user"]["id"]
        st["rep"] = rep_id

        raw_files = _val(vals, "noc_media")
        uploaded_files = raw_files if isinstance(raw_files, list) else []
        media_parts = []
        if st.get("med_extra") and st["med_extra"].strip() != "-":
            media_parts.append(st["med_extra"].strip())
        elif mode == "edit" and meta.get("med_prev") and "noc_media_links" not in vals:
            if meta["med_prev"].strip() != "-":
                media_parts.append(meta["med_prev"].strip())

        team_id = (body.get("team") or {}).get("id") or ""
        for fobj in uploaded_files:
            if isinstance(fobj, dict):
                fid = fobj.get("id") or ""
                fname = fobj.get("name") or fobj.get("title") or fid or "file"
                plink = fobj.get("permalink") or ""
                if not plink and fid:
                    try:
                        plink = (client.files_info(file=fid).get("file") or {}).get("permalink") or ""
                    except Exception:
                        pass
                if not plink and team_id and fid:
                    plink = f"https://app.slack.com/files/{team_id}/{fid}"
                media_parts.append(f"<{plink}|📎 {fname}>" if plink else f"📎 {fname}")

        media_str = ", ".join(dict.fromkeys(p for p in media_parts if p)) or "-"
        st["med_extra"] = media_str if media_str != "-" else ""

        def _fmt_val(v):
            if isinstance(v, list):
                return ", ".join(x for x in v if x) or "-"
            return str(v).strip() if v and str(v).strip() else "-"

        slink_raw = _fmt_val(st.get("slink"))
        if slink_raw != "-" and re.match(r"^https?://\S+$", slink_raw):
            slink_disp = f"<{slink_raw}|🔗 Open Source>"
        else:
            slink_disp = slink_raw

        meet_raw = _fmt_val(st.get("meet"))
        if meet_raw != "-" and re.match(r"^https?://\S+$", meet_raw):
            meet_disp = f"<{meet_raw}|🔗 Join Meeting>"
        else:
            meet_disp = meet_raw

        rows = [
            ("Source", _fmt_val(st.get("src"))),
            ("Source Link", slink_disp),
        ]
        if kind == "alert":
            rows.append(("Description", _fmt_val(st.get("desc"))))
        rows += [
            ("Media", media_str),
            ("Severity", _fmt_val(st.get("sev"))),
            ("Services & Systems Impacted", _fmt_val(st.get("svc"))),
            ("Service Owner(s)", _fmt_val(st.get("own"))),
        ]
        if kind == "incident":
            rows += [
                ("Downtime/Regression Start Time", _fmt_val(st.get("start"))),
                ("Meeting Link", meet_disp),
            ]
        rows += [
            ("Escalated To (L1) - Name", _fmt_val(st.get("l1"))),
            ("Escalated To (L1) - Status", _fmt_val(st.get("l1s"))),
            ("NOC Triaging - Status", _fmt_val(st.get("tri"))),
            ("IRIS RCA - Status", _fmt_val(st.get("iris"))),
            (">3 mins - Escalated To (L2) - Name", _fmt_val(st.get("l2"))),
            (">3 mins - Escalated To (L2) - Status", _fmt_val(st.get("l2s"))),
            (">10 mins - Escalated To (L3) - Name", _fmt_val(st.get("l3"))),
            (">10 mins - Escalated To (L3) - Status", _fmt_val(st.get("l3s"))),
        ]
        if kind == "alert":
            rows.append(("Alert Status", _fmt_val(st.get("ast"))))
        else:
            rows.append(("Resolution Time", _fmt_val(st.get("res"))))

        rep_disp = rep_id if rep_id.startswith("<@") else f"<@{rep_id}>"
        rows += [
            ("MTTD", _fmt_val(st.get("mttd"))),
            ("MTTR", _fmt_val(st.get("mttr"))),
            ("Reported By", rep_disp),
        ]

        primary_blocks, fallback_blocks = _build_message_blocks(kind, rows, st)
        summary_text = f"[{_fmt_val(st.get('sev'))}] {kind.title()} - {_fmt_val(st.get('svc'))}"

        if mode == "edit" and meta.get("ech") and meta.get("ets"):
            dest_ch, target_ts = meta["ech"], meta["ets"]
            _post_or_update(client, dest_ch, summary_text, primary_blocks, fallback_blocks, edit_ts=target_ts)
            _save_post_state(dest_ch, target_ts, st)
            if uploaded_files:
                _share_uploaded_files_in_thread(client, uploaded_files, dest_ch, target_ts)
        else:
            raw_dest = st.get("dest") or meta.get("channel")
            dest_ch = _resolve_dest_channel(client, raw_dest)
            resp = _post_or_update(client, dest_ch, summary_text, primary_blocks, fallback_blocks)
            posted_ch = resp.get("channel") or dest_ch
            posted_ts = resp.get("ts") or ""
            if posted_ch and posted_ts:
                _save_post_state(posted_ch, posted_ts, st)
                if uploaded_files:
                    _share_uploaded_files_in_thread(client, uploaded_files, posted_ch, posted_ts)
                if kind == "alert":
                    _auto_reply_apm_cards(client, posted_ch, posted_ts, st.get("svc") or [])

    app.view("noc_incident_modal")(ack=_ack_only, lazy=[_submit])
    app.view("noc_alert_modal")(ack=_ack_only, lazy=[_submit])