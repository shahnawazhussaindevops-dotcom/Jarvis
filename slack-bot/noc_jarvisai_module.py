import os
import re
import json
import time
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import yaml

log = logging.getLogger("noc_jarvisai")
IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "/tmp/noc_jarvisai_state.json"

GL_BASE = os.environ.get(
    "NOC_GITLAB_API",
    "https://gitlab.lenskart.com/api/v4/projects/tech_infra%2Fjarvis/repository/files/{}/raw?ref=main",
)

SOURCES = ["SLACK", "IRIS", "SPOG", "WHATSAPP", "NEWRELIC", "CUSTOMER", "STORE"]
SEVS = ["P0", "P1", "P2", "P3"]
ESC = ["Pending", "Acknowledged", "Working", "Resolved", "Not Picking Call"]
TRIAGE_ST = ["Not started", "In progress", "Done"]
IRIS_ST = ["Pending", "In progress", "Done"]
ALERT_ST = ["Open", "Acknowledged", "Muted", "Resolved"]

_cache = {}


def _token():
    for k in ("GITLAB_TOKEN", "GITLAB_PRIVATE_TOKEN", "GITLAB_API_TOKEN"):
        if os.environ.get(k):
            return os.environ[k].strip()
    return ""


def _load(name, ttl=300):
    c = _cache.get(name)
    if c and time.time() - c[0] < ttl:
        return c[1]
    tok = _token()
    if tok:
        try:
            url = GL_BASE.format(name.replace("/", "%2F"))
            r = requests.get(
                url,
                headers={"PRIVATE-TOKEN": tok, "Authorization": f"Bearer {tok}"},
                timeout=4,
            )
            if r.status_code == 200 and "<html" not in r.text[:300].lower():
                data = yaml.safe_load(r.text)
                _cache[name] = (time.time(), data)
                return data
        except Exception as e:
            log.debug("jarvisai gitlab load %s fallback: %s", name, e)
    local_p = os.path.join(BASE_DIR, name)
    if os.path.exists(local_p):
        try:
            with open(local_p, encoding="utf-8") as f:
                data = yaml.safe_load(f)
                _cache[name] = (time.time(), data)
                return data
        except Exception:
            pass
    return None


def _services_map():
    d = _load("services.yaml")
    out = {}
    if isinstance(d, dict):
        items = d.get("services")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("name"):
                    own = it.get("owner") or it.get("l1") or ""
                    if isinstance(own, dict):
                        own = own.get("name") or own.get("slack_id") or ""
                    out[str(it["name"]).strip()] = str(own).strip()
        elif isinstance(items, dict):
            for k, v in items.items():
                out[str(k).strip()] = str(v or "").strip()
    return out


def _o(label, val=None):
    lbl = str(label or "-")[:75]
    v = str(val if val is not None else label)[:75]
    return {"text": {"type": "plain_text", "text": lbl}, "value": v}


def _val(vals, bid_prefix):
    if not vals:
        return ""
    block = vals.get(bid_prefix)
    if block is None:
        for k, v in vals.items():
            if k == bid_prefix or k.startswith(bid_prefix + "_"):
                block = v
                break
    if not isinstance(block, dict):
        return ""
    e = block.get(bid_prefix) or next(iter(block.values()), {}) or {}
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


def _state_from_vals(vals):
    def _as_list(v):
        if isinstance(v, list):
            return v
        if isinstance(v, str) and v.strip() and v.strip() != "-":
            return [x.strip() for x in v.split(",") if x.strip()]
        return []

    return {
        "src": _val(vals, "jai_source"),
        "slink": _val(vals, "jai_source_link"),
        "inc_id": _val(vals, "jai_inc_id"),
        "summary": _val(vals, "jai_summary"),
        "sev": _val(vals, "jai_severity"),
        "svc": _as_list(_val(vals, "jai_services")),
        "own": _val(vals, "jai_owners"),
        "start": _val(vals, "jai_start"),
        "meet": _val(vals, "jai_meeting"),
        "l1": _as_list(_val(vals, "jai_l1")),
        "l1s": _val(vals, "jai_l1_st"),
        "tri": _val(vals, "jai_triage"),
        "iris": _val(vals, "jai_iris"),
        "l2": _as_list(_val(vals, "jai_l2")),
        "l2s": _val(vals, "jai_l2_st"),
        "l3": _as_list(_val(vals, "jai_l3")),
        "l3s": _val(vals, "jai_l3_st"),
        "ast": _val(vals, "jai_alert_status"),
        "res": _val(vals, "jai_resolution"),
        "mttd": _val(vals, "jai_mttd"),
        "mttr": _val(vals, "jai_mttr"),
        "dest": _val(vals, "jai_dest"),
    }


def build_chooser_modal(channel_id, rep_id):
    meta = json.dumps({"stage": "choose", "channel": channel_id, "rep": rep_id})
    return {
        "type": "modal",
        "callback_id": "jai_chooser_modal",
        "private_metadata": meta,
        "title": {"type": "plain_text", "text": "JarvisAI NOC"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "✨ *JarvisAI Quick Launcher*\nChoose whether you want to log an *Alert* or an *Incident*:",
                },
            },
            {
                "type": "actions",
                "block_id": "jai_choose_actions",
                "elements": [
                    {
                        "type": "button",
                        "style": "primary",
                        "action_id": "jai_pick_alert",
                        "text": {"type": "plain_text", "text": "🚨 Alert", "emoji": True},
                        "value": "alert",
                    },
                    {
                        "type": "button",
                        "style": "danger",
                        "action_id": "jai_pick_incident",
                        "text": {"type": "plain_text", "text": "🔥 Incident", "emoji": True},
                        "value": "incident",
                    },
                ],
            },
        ],
    }


def build_form_modal(kind, channel, st=None, rev=0, mode="create", edit_ch="", edit_ts="", rep="", status_tag=""):
    st = st or {}
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    default_inc_id = st.get("inc_id") or f"{'ALR' if kind == 'alert' else 'INC'}-{int(time.time()) % 100000}"

    svc_el = {
        "type": "multi_external_select",
        "action_id": "jai_services",
        "min_query_length": 0,
        "placeholder": {"type": "plain_text", "text": "Search service or type service name"},
    }
    cur_svcs = [s for s in (st.get("svc") or []) if s and s != "-"]
    if cur_svcs:
        svc_el["initial_options"] = [_o(s, s) for s in cur_svcs]

    b = [
        _select("jai_source", "Source", SOURCES, st.get("src", "SPOG" if kind == "alert" else "IRIS")),
        _text("jai_inc_id", "jai_inc_id", "Incident / Alert ID", default_inc_id, True, "e.g. INC-59435"),
        {
            "type": "input",
            "block_id": "jai_services",
            "dispatch_action": True,
            "label": {"type": "plain_text", "text": "Service / System"},
            "element": svc_el,
        },
        _text(
            "jai_summary",
            "jai_summary",
            "Summary / Description",
            st.get("summary", ""),
            False,
            "e.g. High memory usage (>85%) or checkout latency spike",
            multiline=True,
        ),
        _select("jai_severity", "Priority / Severity", SEVS, st.get("sev", "P3" if kind == "alert" else "P1")),
        _text("jai_source_link", "jai_source_link", "Source / Alert Link (Optional)", st.get("slink", ""), True, "Paste alert / IRIS / Grafana link"),
        _text(f"jai_owners_{rev}", "jai_owners", "Service Owner(s) (Optional)", st.get("own", ""), True, "Auto-fills or type owner"),
    ]

    if kind == "incident":
        b += [
            _text("jai_start", "jai_start", "Start Time (IST)", st.get("start") or now_str, False),
            _text("jai_meeting", "jai_meeting", "Bridge / Meeting Link (Optional)", st.get("meet", ""), True),
        ]

    b += [
        _text("jai_l1", "jai_l1", "Escalated To (L1)", ", ".join(st.get("l1") or []) if isinstance(st.get("l1"), list) else (st.get("l1") or ""), True, "Name or @user"),
        _select("jai_l1_st", "L1 Status", ESC, st.get("l1s", ""), True),
        _text("jai_l2", "jai_l2", "Escalated To (L2)", ", ".join(st.get("l2") or []) if isinstance(st.get("l2"), list) else (st.get("l2") or ""), True, "Name or @user"),
        _text("jai_l3", "jai_l3", "Escalated To (L3)", ", ".join(st.get("l3") or []) if isinstance(st.get("l3"), list) else (st.get("l3") or ""), True, "Name or @user"),
        _select("jai_triage", "NOC Triaging", TRIAGE_ST, st.get("tri", ""), True),
        _select("jai_iris", "IRIS RCA", IRIS_ST, st.get("iris", ""), True),
    ]

    if kind == "alert":
        b.append(_select("jai_alert_status", "Alert Status", ALERT_ST, st.get("ast", "Open")))
    else:
        b.append(_text("jai_resolution", "jai_resolution", "Resolution Time (blank if ongoing)", st.get("res", ""), True))

    b += [
        _text("jai_mttd", "jai_mttd", "MTTD (Optional)", st.get("mttd", ""), True, "e.g. 4m"),
        _text("jai_mttr", "jai_mttr", "MTTR (Optional)", st.get("mttr", ""), True, "e.g. 25m"),
    ]

    if mode == "create":
        dest_el = {
            "type": "conversations_select",
            "action_id": "jai_dest",
            "default_to_current_conversation": True,
        }
        if st.get("dest"):
            dest_el["initial_conversation"] = st["dest"]
        b.append({
            "type": "input",
            "block_id": "jai_dest",
            "label": {"type": "plain_text", "text": "Post to Channel"},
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
        "ts_now": st.get("ts_now") or now_str,
        "status_tag": status_tag or ("UNDER MONITORING" if kind == "alert" else "ACTIVE INCIDENT"),
    }
    return {
        "type": "modal",
        "callback_id": "jai_form_modal",
        "private_metadata": json.dumps(meta)[:2950],
        "title": {"type": "plain_text", "text": f"JarvisAI {kind.title()}"[:24]},
        "submit": {"type": "plain_text", "text": "Save" if mode == "edit" else "Post"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": b,
    }


def _save_state(ch, ts, payload):
    try:
        store = {}
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, encoding="utf-8") as f:
                store = json.load(f)
        store[f"{ch}:{ts}"] = payload
        if len(store) > 400:
            for k in list(store.keys())[:-400]:
                store.pop(k, None)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f)
    except Exception as e:
        log.debug("state save skipped: %s", e)


def _load_state(ch, ts, fallback_str=""):
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, encoding="utf-8") as f:
                store = json.load(f)
            if f"{ch}:{ts}" in store:
                return store[f"{ch}:{ts}"]
    except Exception:
        pass
    if fallback_str:
        try:
            return json.loads(fallback_str)
        except Exception:
            pass
    return {}


def build_spog_card(st, stage="live", ch="", ts=""):
    """Spacious SpogAI-style Slack Block Kit card (no multi-column table)."""
    kind = st.get("kind") or "alert"
    status_label = st.get("status_tag") or ("UNDER MONITORING" if kind == "alert" else "ACTIVE INCIDENT")
    svcs = st.get("svc") if isinstance(st.get("svc"), list) else [st.get("svc") or "-"]
    svc_str = ", ".join(x for x in svcs if x) or "-"
    inc_id = st.get("inc_id") or "-"
    summary = (st.get("summary") or "-").strip()
    sev = st.get("sev") or "P3"
    ts_str = st.get("ts_now") or datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    rep_id = st.get("rep") or ""
    rep_tag = f"<@{rep_id}>" if rep_id and not str(rep_id).startswith("<@") else (rep_id or "-")

    l1_str = ", ".join(st.get("l1") or []) if isinstance(st.get("l1"), list) else (st.get("l1") or "")
    l2_str = ", ".join(st.get("l2") or []) if isinstance(st.get("l2"), list) else (st.get("l2") or "")
    l3_str = ", ".join(st.get("l3") or []) if isinstance(st.get("l3"), list) else (st.get("l3") or "")

    compact = dict(st)
    compact["summary"] = summary[:320]
    compact_json = json.dumps(compact, separators=(",", ":"))[:1900]

    top_status = f"🤖 *JarvisAI*  •  `{status_label}`"
    if stage == "anim_1":
        top_status = f"✨ *JarvisAI*  •  `{status_label}`  _· correlating service & escalations..._"
    elif stage == "anim_2":
        top_status = f"⚡ *JarvisAI*  •  `{status_label}`  _· live card synced_"

    meta_lines = [
        f"⚠️ *Service*\n`{svc_str}`",
        f"# *{'Alert' if kind == 'alert' else 'Incident'} ID*\n`{inc_id}`",
        f"📝 *Summary*\n{summary}",
        f"⚡ *Priority*\n`{sev}`  ·  _Source:_ `{st.get('src') or '-'}`",
        f"🕒 *Timestamp*\n`{ts_str}`  ·  _By:_ {rep_tag}",
    ]

    esc_parts = []
    if l1_str and l1_str != "-":
        esc_parts.append(f"*L1:* {l1_str}" + (f" (`{st.get('l1s')}`)" if st.get("l1s") else ""))
    if l2_str and l2_str != "-":
        esc_parts.append(f"*L2:* {l2_str}")
    if l3_str and l3_str != "-":
        esc_parts.append(f"*L3:* {l3_str}")
    if esc_parts:
        meta_lines.append("👥 *Escalations*\n" + "  ·  ".join(esc_parts))

    extra_parts = []
    if st.get("own") and st["own"] != "-":
        extra_parts.append(f"*Owner:* {st['own']}")
    if kind == "alert" and st.get("ast"):
        extra_parts.append(f"*State:* `{st['ast']}`")
    if kind == "incident" and st.get("start"):
        extra_parts.append(f"*Started:* `{st['start']}`")
    if st.get("mttd"):
        extra_parts.append(f"*MTTD:* `{st['mttd']}`")
    if st.get("mttr"):
        extra_parts.append(f"*MTTR:* `{st['mttr']}`")
    if extra_parts:
        meta_lines.append("📌 *Details*\n" + "  ·  ".join(extra_parts))

    link_parts = []
    if st.get("slink") and re.match(r"^https?://\S+$", str(st["slink"]).strip()):
        link_parts.append(f"<{st['slink'].strip()}|🔗 Source>")
    if st.get("meet") and re.match(r"^https?://\S+$", str(st["meet"]).strip()):
        link_parts.append(f"<{st['meet'].strip()}|🎥 Bridge>")
    if link_parts:
        meta_lines.append("🔗 *Links*\n" + "   ·   ".join(link_parts))

    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": top_status},
            "accessory": {
                "type": "button",
                "text": {"type": "plain_text", "text": "✏️ Edit", "emoji": True},
                "action_id": "jai_card_edit",
                "value": compact_json,
            },
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "\n\n".join(meta_lines)[:2950]},
        },
        {
            "type": "actions",
            "block_id": "jai_card_actions",
            "elements": [
                {
                    "type": "button",
                    "action_id": "jai_card_ack",
                    "text": {"type": "plain_text", "text": "✅ Acknowledge", "emoji": True},
                    "value": compact_json,
                },
                {
                    "type": "button",
                    "action_id": "jai_card_monitor",
                    "text": {"type": "plain_text", "text": "📡 Monitoring", "emoji": True},
                    "value": compact_json,
                },
                {
                    "type": "button",
                    "style": "primary",
                    "action_id": "jai_card_resolve",
                    "text": {"type": "plain_text", "text": "✔️ Resolve", "emoji": True},
                    "value": compact_json,
                },
            ],
        },
    ]
    return blocks


def register(app):
    def _ack_only(ack):
        ack()

    # 1. /noc-jarvisai -> opens instant Alert vs Incident chooser popup
    def _open_chooser(ack, body, client):
        ack()
        client.views_open(
            trigger_id=body["trigger_id"],
            view=build_chooser_modal(body.get("channel_id") or "", body.get("user_id") or ""),
        )

    app.command("/noc-jarvisai")(ack=_ack_only, lazy=[_open_chooser])

    # 2. Pick Alert or Incident inside chooser modal -> transition modal into that full form
    def _pick_kind(ack, body, client):
        ack()
        view = body.get("view") or {}
        meta = json.loads(view.get("private_metadata") or "{}")
        act = (body.get("actions") or [{}])[0]
        kind = "incident" if act.get("value") == "incident" else "alert"
        client.views_update(
            view_id=view["id"],
            view=build_form_modal(
                kind=kind,
                channel=meta.get("channel") or "",
                rev=0,
                mode="create",
                rep=meta.get("rep") or body.get("user", {}).get("id") or "",
            ),
        )

    app.action("jai_pick_alert")(_pick_kind)
    app.action("jai_pick_incident")(_pick_kind)

    # 3. External service options + auto-owner update
    @app.options("jai_services")
    def _svc_opts(ack, body):
        q = (body.get("value") or "").strip()
        ql = q.lower()
        smap = _services_map()
        names = sorted(smap.keys())
        matched = ([n for n in names if n.lower().startswith(ql)] + [n for n in names if ql in n.lower() and not n.lower().startswith(ql)])[:95]
        opts = []
        if q and q.lower() not in {n.lower() for n in matched}:
            opts.append(_o(f"✏️ Custom: {q}", q))
        for n in matched:
            opts.append(_o(n, n))
        ack(options=opts[:100])

    def _lazy_svc_update(body, client):
        view = body.get("view") or {}
        meta = json.loads(view.get("private_metadata") or "{}")
        st = _state_from_vals((view.get("state") or {}).get("values") or {})
        smap = _services_map()
        owners = []
        for s in st["svc"]:
            o = smap.get(s)
            if o and o not in owners:
                owners.append(o)
        if owners:
            st["own"] = ", ".join(owners)
        client.views_update(
            view_id=view["id"],
            view=build_form_modal(
                kind=meta.get("kind") or "alert",
                channel=meta.get("channel") or "",
                st=st,
                rev=int(meta.get("rev", 0)) + 1,
                mode=meta.get("mode") or "create",
                edit_ch=meta.get("ech") or "",
                edit_ts=meta.get("ets") or "",
                rep=meta.get("rep") or "",
                status_tag=meta.get("status_tag") or "",
            ),
        )

    app.action("jai_services")(ack=_ack_only, lazy=[_lazy_svc_update])

    # 4. Submit Alert / Incident modal -> Post SpogAI card + smooth 2-step UI pulse
    def _lazy_submit(body, client, view):
        meta = json.loads(view.get("private_metadata") or "{}")
        kind = meta.get("kind") or "alert"
        mode = meta.get("mode") or "create"
        vals = (view.get("state") or {}).get("values") or {}
        st = _state_from_vals(vals)
        st["kind"] = kind
        st["rep"] = meta.get("rep") or (body.get("user") or {}).get("id") or ""
        st["ts_now"] = meta.get("ts_now") or datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
        st["status_tag"] = meta.get("status_tag") or ("UNDER MONITORING" if kind == "alert" else "ACTIVE INCIDENT")

        summary_txt = f"[{st.get('sev') or 'P3'}] {kind.title()} - {', '.join(st.get('svc') or ['-'])}"

        if mode == "edit" and meta.get("ech") and meta.get("ets"):
            ch, ts = meta["ech"], meta["ets"]
            client.chat_update(channel=ch, ts=ts, text=summary_txt, blocks=build_spog_card(st, stage="anim_1", ch=ch, ts=ts))
            time.sleep(0.45)
            client.chat_update(channel=ch, ts=ts, text=summary_txt, blocks=build_spog_card(st, stage="live", ch=ch, ts=ts))
            _save_state(ch, ts, st)
            return

        dest = st.get("dest") or meta.get("channel") or ""
        if dest.startswith("U"):
            dest = client.conversations_open(users=dest)["channel"]["id"]
        if not dest:
            return

        try:
            resp = client.chat_postMessage(channel=dest, text=summary_txt, blocks=build_spog_card(st, stage="anim_1"))
        except Exception as e:
            if "not_in_channel" in str(e) and dest.startswith("C"):
                client.conversations_join(channel=dest)
                resp = client.chat_postMessage(channel=dest, text=summary_txt, blocks=build_spog_card(st, stage="anim_1"))
            else:
                raise

        posted_ch = resp.get("channel") or dest
        posted_ts = resp.get("ts") or ""
        if posted_ch and posted_ts:
            _save_state(posted_ch, posted_ts, st)
            time.sleep(0.55)
            client.chat_update(
                channel=posted_ch,
                ts=posted_ts,
                text=summary_txt,
                blocks=build_spog_card(st, stage="anim_2", ch=posted_ch, ts=posted_ts),
            )
            time.sleep(0.55)
            client.chat_update(
                channel=posted_ch,
                ts=posted_ts,
                text=summary_txt,
                blocks=build_spog_card(st, stage="live", ch=posted_ch, ts=posted_ts),
            )

    app.view("jai_form_modal")(ack=_ack_only, lazy=[_lazy_submit])

    # 5. Interactive card buttons: Edit, Acknowledge, Monitoring, Resolve (with animated pulse)
    def _lazy_card_edit(body, client):
        ch = (body.get("channel") or {}).get("id") or ""
        ts = ((body.get("message") or {}).get("ts")) or ""
        raw = ((body.get("actions") or [{}])[0]).get("value") or ""
        st = _load_state(ch, ts, raw)
        kind = st.get("kind") or "alert"
        client.views_open(
            trigger_id=body["trigger_id"],
            view=build_form_modal(
                kind=kind,
                channel=ch,
                st=st,
                rev=1,
                mode="edit",
                edit_ch=ch,
                edit_ts=ts,
                rep=st.get("rep") or (body.get("user") or {}).get("id") or "",
                status_tag=st.get("status_tag") or "",
            ),
        )

    app.action("jai_card_edit")(ack=_ack_only, lazy=[_lazy_card_edit])

    def _make_state_action(new_tag, ast_val):
        def _handler(body, client):
            ch = (body.get("channel") or {}).get("id") or ""
            ts = ((body.get("message") or {}).get("ts")) or ""
            raw = ((body.get("actions") or [{}])[0]).get("value") or ""
            st = _load_state(ch, ts, raw)
            if not st:
                return
            actor = (body.get("user") or {}).get("id") or ""
            st["status_tag"] = new_tag
            if ast_val:
                st["ast"] = ast_val
            st["ts_now"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
            if actor:
                st["rep"] = actor
            _save_state(ch, ts, st)
            summary_txt = f"[{st.get('sev') or 'P3'}] {st.get('kind', 'alert').title()} - {new_tag}"
            if ch and ts:
                client.chat_update(channel=ch, ts=ts, text=summary_txt, blocks=build_spog_card(st, stage="anim_2", ch=ch, ts=ts))
                time.sleep(0.45)
                client.chat_update(channel=ch, ts=ts, text=summary_txt, blocks=build_spog_card(st, stage="live", ch=ch, ts=ts))
        return _handler

    app.action("jai_card_ack")(ack=_ack_only, lazy=[_make_state_action("ACKNOWLEDGED", "Acknowledged")])
    app.action("jai_card_monitor")(ack=_ack_only, lazy=[_make_state_action("UNDER MONITORING", "Open")])
    app.action("jai_card_resolve")(ack=_ack_only, lazy=[_make_state_action("RESOLVED", "Resolved")])