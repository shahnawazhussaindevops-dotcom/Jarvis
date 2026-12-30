import os, re, csv, shutil, time, logging, threading
import requests, yaml

BASE = os.path.dirname(os.path.abspath(__file__))
BUNDLED_FAQ = os.path.join(BASE, "ask_faq.yaml")
FAQ_FILE = "/tmp/ask_faq.yaml"
SUGG_FILE = "/tmp/suggestions.csv"
ADMINS = {x.strip() for x in os.getenv("ASK_ADMINS", "").split(",") if x.strip()}
WEBHOOK = os.getenv("SUGGESTION_WEBHOOK_URL", "").strip()
RAW_URL = os.getenv("GITLAB_RAW_URL", "").strip()
GL_TOKEN = os.getenv("GITLAB_TOKEN", "").strip()
_lock = threading.Lock()
FAQ = []

def load_faq(pull=False):
    global FAQ
    if not os.path.exists(FAQ_FILE) and os.path.exists(BUNDLED_FAQ):
        shutil.copyfile(BUNDLED_FAQ, FAQ_FILE)
    if pull and RAW_URL:
        try:
            h = {"PRIVATE-TOKEN": GL_TOKEN} if GL_TOKEN else {}
            r = requests.get(RAW_URL, headers=h, timeout=15)
            r.raise_for_status()
            data = yaml.safe_load(r.text)
            if not isinstance(data, dict) or not data.get("questions"):
                raise ValueError("no 'questions' list in remote yaml")
            with open(FAQ_FILE, "w") as f:
                f.write(r.text)
        except Exception as e:
            logging.warning("ask-jarvis: GitLab pull failed, using local file: %s", e)
    with open(FAQ_FILE) as f:
        qs = (yaml.safe_load(f) or {}).get("questions", [])
    with _lock:
        FAQ = qs
    return len(qs)

def save_suggestion(user, question, context, source):
    row = [time.strftime("%Y-%m-%d %H:%M:%S"), user, question, context, source]
    new = not os.path.exists(SUGG_FILE)
    with open(SUGG_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "user_id", "question", "context", "source"])
        w.writerow(row)
    if WEBHOOK:
        try:
            requests.post(WEBHOOK, json={"time": row[0], "user": user, "question": question,
                                         "context": context, "source": source}, timeout=15)
        except Exception as e:
            logging.warning("ask-jarvis: sheet webhook failed: %s", e)

def menu_blocks(note=None):
    b = [{"type": "header", "text": {"type": "plain_text", "text": "Ask Jarvis"}},
         {"type": "section", "text": {"type": "mrkdwn", "text": note or "Pick the question you need an answer for:"}}]
    for i, q in enumerate(FAQ, 1):
        b.append({"type": "section",
                  "text": {"type": "mrkdwn", "text": f"*{i}.* {q['question']}"},
                  "accessory": {"type": "button", "text": {"type": "plain_text", "text": f"Q{i}"},
                                "action_id": f"askj_faq_{q['id']}", "value": q["id"]}})
    b.append({"type": "divider"})
    b.append({"type": "actions", "elements": [
        {"type": "button", "style": "primary", "action_id": "askj_suggest",
         "text": {"type": "plain_text", "text": "Can't find it? Suggest a question"}}]})
    return b

def answer_blocks(q):
    links = "\n".join(f"- <{l['url']}|{l['text']}>" for l in q.get("links", []))
    text = f"*{q['question']}*\n\n{q['answer'].strip()}" + (f"\n\n*Links*\n{links}" if links else "")
    return [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
            {"type": "actions", "elements": [
                {"type": "button", "action_id": "askj_back", "text": {"type": "plain_text", "text": "Back to questions"}},
                {"type": "button", "action_id": "askj_suggest", "text": {"type": "plain_text", "text": "Suggest a question"}}]}]

def match(text):
    t = text.lower()
    words = set(re.findall(r"[a-z0-9\-]+", t))
    best, score = None, 0
    for q in FAQ:
        kws = {k.lower() for k in q.get("keywords", [])}
        s = len(words & kws) + sum(1 for k in kws if " " in k and k in t)
        if s > score:
            best, score = q, s
    return best if score >= 2 else None

def register(app):
    n = load_faq(pull=False)
    logging.info("ask-jarvis: loaded %s questions", n)

    @app.command("/ask-jarvis")
    def askj_cmd(ack, respond, command):
        ack()
        text = (command.get("text") or "").strip()
        user = command["user_id"]
        if text.lower() == "reload":
            if user not in ADMINS:
                return respond("Only Jarvis admins can reload.", response_type="ephemeral")
            return respond(f"Reloaded {load_faq(pull=True)} questions.", response_type="ephemeral")
        if text:
            q = match(text)
            if q:
                return respond(blocks=answer_blocks(q), text=q["question"], response_type="ephemeral")
            save_suggestion(user, text, "typed with no match", "slash-text")
            return respond(blocks=menu_blocks("I don't have a fixed answer for that yet. I've saved it so the team can add one. Meanwhile, pick from these:"),
                           text="Ask Jarvis", response_type="ephemeral")
        respond(blocks=menu_blocks(), text="Ask Jarvis", response_type="ephemeral")

    @app.action(re.compile(r"^askj_faq_.+"))
    def askj_faq(ack, respond, action):
        ack()
        q = next((x for x in FAQ if x["id"] == action["value"]), None)
        if not q:
            return respond("That question was removed. Run /ask-jarvis again.", replace_original=True)
        respond(blocks=answer_blocks(q), text=q["question"], replace_original=True)

    @app.action("askj_back")
    def askj_back(ack, respond):
        ack()
        respond(blocks=menu_blocks(), text="Ask Jarvis", replace_original=True)

    @app.action("askj_suggest")
    def askj_suggest(ack, body, client):
        ack()
        client.views_open(trigger_id=body["trigger_id"], view={
            "type": "modal", "callback_id": "askj_modal",
            "title": {"type": "plain_text", "text": "Suggest a question"},
            "submit": {"type": "plain_text", "text": "Send"},
            "blocks": [
                {"type": "input", "block_id": "q", "label": {"type": "plain_text", "text": "Your question"},
                 "element": {"type": "plain_text_input", "action_id": "v", "multiline": True}},
                {"type": "input", "block_id": "c", "optional": True,
                 "label": {"type": "plain_text", "text": "Context (service, env, error)"},
                 "element": {"type": "plain_text_input", "action_id": "v", "multiline": True}}]})

    @app.view("askj_modal")
    def askj_submit(ack, body, view, client):
        ack()
        v = view["state"]["values"]
        user = body["user"]["id"]
        save_suggestion(user, v["q"]["v"]["value"], (v["c"]["v"].get("value") or ""), "modal")
        client.chat_postMessage(channel=user, text=":white_check_mark: Thanks, your question is saved. The team will review it and add an answer.")
