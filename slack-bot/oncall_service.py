import os
import re
import json
import logging
import requests
import yaml
from datetime import datetime, timedelta, timezone
from slack_bolt import App

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = "/tmp/state.json"
SSM_PARAM_NAME = "/jarvis/shift_state"
USERS_FILE = os.path.join(BASE_DIR, "user.yaml")

SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "").strip()
SLACK_APP_TOKEN = os.environ.get("SLACK_APP_TOKEN", "").strip()
GITLAB_TOKEN = os.environ.get("GITLAB_TOKEN", "").strip()
NOTIFY_CHANNEL = os.environ.get("NOTIFY_CHANNEL", "").strip()

NOTIFY_CHANNELS = [
    c.strip()
    for c in os.environ.get("NOTIFY_CHANNELS", NOTIFY_CHANNEL).split(",")
    if c.strip()
]


def _post_all(client, **kwargs):
    for _ch in NOTIFY_CHANNELS:
        try:
            client.chat_postMessage(channel=_ch, **kwargs)
        except Exception as e:
            logging.warning("notify failed for %s: %s", _ch, e)


GITLAB_BASE = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com").rstrip("/")
PROJECT = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
FILE_PATH = os.environ.get("GITLAB_FILE", "roaster.yaml")
BRANCH = os.environ.get("GITLAB_BRANCH", "main")

USER_IDS = {
    "tarun": "U0C04UJ02EL", "tarun kush": "U0C04UJ02EL",
    "dhruv": "U0BUU7M59T6", "dhruv sharma": "U0BUU7M59T6",
    "hrithik": "U0C0FHYB1HB", "hrithik sardalia": "U0C0FHYB1HB",
    "shivam": "U0C4NDN4ZNC",
    "akhil": "U0B1H6KGHNV", "akhil kumar": "U0B1H6KGHNV",
    "mihir": "U0B0Y0L23LK", "mihir popat": "U0B0Y0L23LK",
    "harshit": "U0B1YK85P5W", "harshit bansal": "U0B1YK85P5W",
    "sugandh": "U0B1MA9GXNV", "sugandh pasricha": "U0B1MA9GXNV",
    "prakash": "U0B61JJJGJV", "prakash pandey": "U0B61JJJGJV",
    "roshan": "U0B10TXUBEH", "devu roshan": "U0B10TXUBEH",
    "siddharth": "U0B56TZ6L0M", "siddharth sharma": "U0B56TZ6L0M",
    "hashneet": "U0B2BKTNAS0", "hashneet kaur": "U0B2BKTNAS0",
    "hemant": "U0B17UQNNBE", "hemant gowda": "U0B17UQNNBE",
    "hemanth gowda": "U0B17UQNNBE", "hemanth gowda t b": "U0B17UQNNBE",
    "shah": "U0BU96QG5F1", "shah hussain": "U0BU96QG5F1",
    "akula": "U0B0NRQJR55", "akula manikanta": "U0B0NRQJR55",
    "shan": "U0CRCE1SAPJ", "shan predson": "U0CRCE1SAPJ", "shan predson j": "U0CRCE1SAPJ",
    "thiyaghu": "U0CQMSWMADA", "thiyaghu ck": "U0CQMSWMADA",
    "nagasarth": "U0B18DDU9UJ", "nagasarath": "U0B18DDU9UJ",
    "nagasharath": "U0B18DDU9UJ", "s nagasharath": "U0B18DDU9UJ",
    "nitin": "U0B0SUWBV6K", "nitin varshney": "U0B0SUWBV6K",
}

DEPTS = (("noc", "NOC"), ("devops", "DevOps"), ("dataops", "DataOps"))
IST = timezone(timedelta(hours=5, minutes=30))


def norm(s):
    return re.sub(r"\s+", " ", str(s).strip().lower())


def load_users():
    try:
        with open(USERS_FILE, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return [u for u in data.get("users", []) if u.get("slack_id")]
    except Exception:
        logging.exception("could not read user.yaml")
        return []


def uid_of(name):
    key = norm(name)
    for u in load_users():
        names = [u.get("name", "")] + list(u.get("aliases") or [])
        if key in [norm(n) for n in names]:
            return u["slack_id"]
    return USER_IDS.get(key)


def load_phones():
    return {u["slack_id"]: str(u.get("phone", "")).strip() for u in load_users()}


def fetch_roster():
    url = f"{GITLAB_BASE}/api/v4/projects/{PROJECT}/repository/files/{FILE_PATH}/raw"
    r = requests.get(
        url,
        headers={"PRIVATE-TOKEN": GITLAB_TOKEN},
        params={"ref": BRANCH},
        timeout=10,
    )
    r.raise_for_status()
    return yaml.safe_load(r.text)


def slot_label(hour):
    def h12(h):
        return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"
    return f"{h12(hour)} - {h12((hour + 1) % 24)}"


def parse_date(s):
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s).strip(), fmt).date()
        except ValueError:
            pass
    return None


def parse_roles(text):
    parts = re.split(r",\s*(?=(?:DataOps|DevOps|NOC)\s*-)", str(text), flags=re.I)
    out = {}
    for p in parts:
        if "-" not in p:
            continue
        role, names = p.split("-", 1)
        out[role.strip().lower()] = [n.strip() for n in names.split(",") if n.strip()]
    return out


def get_roles(now):
    data = fetch_roster()
    entries = data.get("roster", []) if isinstance(data, dict) else []
    label = slot_label(now.hour)
    for e in entries:
        if parse_date(e.get("date")) == now.date():
            for k, v in (e.get("shifts") or {}).items():
                if norm(k) == label:
                    return parse_roles(v)
            break
    return None


def mention(name):
    uid = uid_of(name)
    return f"<@{uid}>" if uid else name.strip()


def roles_text(roles):
    lines = []
    for key, label in DEPTS:
        if key in roles:
            lines.append(f"_{label}_: {', '.join(mention(n) for n in roles[key])}")
    return "\n".join(lines)


def signature(roles):
    return {k: sorted(norm(n) for n in roles.get(k, [])) for k, _ in DEPTS}


def all_ids(roles):
    ids = []
    for key, _ in DEPTS:
        for n in roles.get(key, []):
            u = uid_of(n)
            if u and u not in ids:
                ids.append(u)
    return ids


def message_blocks(header, roles):
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{header}\n{roles_text(roles)}"}},
        {
            "type": "actions",
            "elements": [{
                "type": "button",
                "action_id": "show_contacts",
                "text": {"type": "plain_text", "text": "📞 Contacts"},
                "value": ",".join(all_ids(roles)),
            }],
        },
    ]


def show_contacts(ack, body, client):
    ack()
    try:
        ids = [i for i in (body["actions"][0].get("value") or "").split(",") if i]
        phones = load_phones()
        lines = [
            f"<@{i}>  `{phones[i]}`" if phones.get(i) else f"<@{i}>  _number not added_"
            for i in ids
        ]
        client.views_open(
            trigger_id=body["trigger_id"],
            view={
                "type": "modal",
                "title": {"type": "plain_text", "text": "On-call contacts"},
                "close": {"type": "plain_text", "text": "Close"},
                "blocks": [{
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": "\n".join(lines) or "No contacts found."},
                }],
            },
        )
    except Exception:
        logging.exception("contacts popup failed")


def on_call(ack, respond, command):
    ack()
    try:
        now = datetime.now(IST)
        roles = get_roles(now)
        if roles:
            respond(
                response_type="in_channel",
                text="On-call",
                blocks=message_blocks(
                    f":telephone_receiver: _On-call ({now.strftime('%d-%b %I:%M %p')} IST)_",
                    roles,
                ),
            )
        else:
            respond(
                response_type="in_channel",
                text=":warning: No on-call roster entry was found for this time.",
            )
    except Exception as e:
        logging.exception("on-call failed")
        respond(f":warning: Error: {e}")


def _ack_oncall(ack):
    ack()


def _lazy_oncall(respond, command):
    on_call(lambda: None, respond, command)


def register(target_app):
    target_app.action("show_contacts")(show_contacts)
    target_app.command("/on-call")(ack=_ack_oncall, lazy=[_lazy_oncall])


def _ssm_client():
    import boto3
    from botocore.config import Config
    cfg = Config(connect_timeout=3, read_timeout=3, retries={"max_attempts": 1})
    return boto3.client("ssm", region_name=os.environ.get("AWS_REGION", "ap-south-1"), config=cfg)


def load_state():
    try:
        resp = _ssm_client().get_parameter(Name=SSM_PARAM_NAME)
        return json.loads(resp["Parameter"]["Value"])
    except Exception as e:
        logging.info("SSM load_state fallback (%s)", e)
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(s):
    payload = json.dumps(s)
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            f.write(payload)
    except Exception:
        pass
    try:
        _ssm_client().put_parameter(
            Name=SSM_PARAM_NAME, Value=payload, Type="String", Overwrite=True
        )
    except Exception as e:
        logging.warning("SSM save_state fallback (%s)", e)


def run_shift_check_once(client, force=False):
    now = datetime.now(IST)
    roles = get_roles(now)
    if not roles:
        return {"status": "no_roles_for_slot", "time": now.isoformat()}

    sig = signature(roles)
    st = load_state()
    old_sig = st.get("sig")

    if not old_sig and not force:
        save_state({"sig": sig, "updated": now.isoformat()})
        return {"status": "seeded_initial_state", "sig": sig}

    if force or old_sig != sig:
        if NOTIFY_CHANNELS:
            header = f"<!channel> :arrows_counterclockwise: *Shift change* ({now:%d-%b %I:%M %p} IST)"
            _post_all(client, text="Shift change", blocks=message_blocks(header, roles))
            save_state({"sig": sig, "updated": now.isoformat()})
            return {"status": "notified", "old_sig": old_sig, "new_sig": sig}
        return {"status": "skipped_no_notify_channels", "sig": sig}

    return {"status": "unchanged", "sig": sig}