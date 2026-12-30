import os, re, logging, requests, yaml
from datetime import datetime, timedelta, timezone

MEET = "https://meet.google.com/wrz-fwfb-dmb"
IST = timezone(timedelta(hours=5, minutes=30))
BASE = os.path.dirname(os.path.abspath(__file__))
FALLBACK = {"DevOps": ["U0B1YK85P5W"], "DataOps": ["U0B56TZ6L0M"], "NOC": ["U0BUU7M59T6"]}

def norm(s):
    return re.sub(r"\s+", " ", str(s).strip().lower())

def users():
    try:
        with open(os.path.join(BASE, "user.yaml"), encoding="utf-8") as f:
            return [u for u in (yaml.safe_load(f) or {}).get("users", []) if u.get("slack_id")]
    except Exception:
        return []

def uid_of(name):
    key = norm(name)
    for u in users():
        if key in [norm(n) for n in [u.get("name", "")] + list(u.get("aliases") or [])]:
            return u["slack_id"]
    return None

def label(h):
    f = lambda x: "%d %s" % (x % 12 or 12, "am" if x < 12 else "pm")
    return f(h) + " - " + f((h + 1) % 24)

def pdate(s):
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s).strip(), fmt).date()
        except ValueError:
            pass

def get_oncall():
    base = os.environ.get("GITLAB_BASE", "https://gitlab.lenskart.com")
    proj = os.environ.get("GITLAB_PROJECT", "tech_infra%2Fjarvis")
    path = os.environ.get("GITLAB_FILE", "roaster.yaml")
    ref = os.environ.get("GITLAB_BRANCH", "main")
    r = requests.get("%s/api/v4/projects/%s/repository/files/%s/raw" % (base, proj, path),
                     headers={"PRIVATE-TOKEN": os.environ["GITLAB_TOKEN"].strip()},
                     params={"ref": ref}, timeout=10)
    r.raise_for_status()
    now = datetime.now(IST)
    for e in (yaml.safe_load(r.text) or {}).get("roster", []):
        if pdate(e.get("date")) == now.date():
            for k, v in (e.get("shifts") or {}).items():
                if norm(k) == label(now.hour):
                    out = {}
                    for p in re.split(r",\s*(?=(?:DataOps|DevOps|NOC)\s*-)", str(v), flags=re.I):
                        if "-" in p:
                            role, names = p.split("-", 1)
                            ids = [uid_of(n) for n in names.split(",") if n.strip()]
                            out[role.strip()] = [i for i in ids if i]
                    return out
    return None

def register(app):
    @app.command("/active-incident-link")
    def active_incident(ack, command, client, respond):
        ack()
        try:
            roster = get_oncall() or FALLBACK
        except Exception:
            logging.exception("incident roster failed, using fallback")
            roster = FALLBACK
        tags = ", ".join("%s: %s" % (d, " ".join("<@%s>" % i for i in ids))
                         for d, ids in roster.items() if ids)
        text = (":rotating_light: *Active Incident Room* <" + MEET + "|Join Meet>\n"
                "Summoning current on-call: " + tags)
        note = command.get("text", "").strip()
        if note:
            text += "\n*Context:* " + note
        text += "\nRaised by <@" + command["user_id"] + ">"
        blocks = [
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {"type": "actions", "elements": [
                {"type": "button", "text": {"type": "plain_text", "text": "Join Meet"},
                 "url": MEET, "style": "danger", "action_id": "incident_join"}]},
        ]
        respond(blocks=blocks, text=text, response_type="in_channel")

    @app.action("incident_join")
    def join(ack):
        ack()
