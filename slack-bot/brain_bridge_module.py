"""
Brain bridge for the Jarvis Slack bot.

Routes @Jarvis mentions, direct messages and thread replies to the Jarvis brain. It also handles the buttons on the
brain's answers: Confirm and Cancel for governed actions, and Helpful / Report gap for feedback.

Slack is acknowledged at once. The work runs in a background invocation of this same Lambda (Event mode). If that
invocation cannot be started, the work runs inline so the user still gets an answer.

Environment:
  BRAIN_ASYNC_INLINE           "true" on localhost. Work runs in-process; no Lambda invoke is attempted.
  BRAIN_BRIDGE_ENABLED         "true" to register this bridge. It then owns mentions and DMs, so the older
                               mention handler must not also be registered (lambda_function.py does that).
  JARVIS_BRAIN_API_URL         Base URL of the Jarvis backend, for example https://<host>.
  BRAIN_BOT_SECRET             Shared secret, sent as the x-jarvis-bot-secret header.
  JARVIS_SLACK_FUNCTION_NAME   This Lambda's name, used for the background invocation. Default lk-jarvis-slack-bot.
  ALLOWED_EMAIL_DOMAINS        Company domains. Default lenskart.com,lenskart.in.
  AWS_REGION                   Default ap-south-1.

Slack scopes used: app_mentions:read, im:history, channels:history, users:read, users:read.email, chat:write.
"""

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("jarvis_brain_bridge")


def _truthy(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


BRIDGE_ENABLED = _truthy(os.environ.get("BRAIN_BRIDGE_ENABLED", ""))
# Set on localhost (Socket Mode): work runs in-process instead of in a background Lambda invocation.
INLINE_ONLY = _truthy(os.environ.get("BRAIN_ASYNC_INLINE", ""))
# Natural language only: the bot keeps the brain bridge and retires every /slash command with a short redirect.
NATURAL_LANGUAGE_ONLY = _truthy(os.environ.get("BRAIN_ONLY", ""))
SLASH_RETIRED_TEXT = (
    "Slash commands are retired here. Mention @Jarvis or send a direct message in plain language, "
    "for example: \"give me SigNoz editor access to team Juno Backend for SERVER-38908\"."
)
BRAIN_API_URL = os.environ.get("JARVIS_BRAIN_API_URL", "").strip().rstrip("/")
BRAIN_SECRET = os.environ.get("BRAIN_BOT_SECRET", "").strip()
ASYNC_FUNCTION = os.environ.get("JARVIS_SLACK_FUNCTION_NAME", "lk-jarvis-slack-bot").strip()
AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1").strip()
COMPANY_DOMAINS = tuple(
    d.strip().lower() for d in os.environ.get("ALLOWED_EMAIL_DOMAINS", "lenskart.com,lenskart.in").split(",") if d.strip()
)

PROFILE_TTL_SEC = 30 * 60
DEDUPE_TTL_SEC = 10 * 60
BRAIN_TIMEOUT_SEC = 25
MAX_MESSAGE_CHARS = 4000
PENDING_RX = re.compile(r"\bconfirm ([0-9A-F]{6})\b", re.IGNORECASE)
FEEDBACK_PATHS = ("knowledge", "hybrid_onboarding")
FRIENDLY_FAILURE = "Jarvis could not answer right now. Try again in a minute."

_profiles = {}
_seen = {}
_lock = threading.Lock()


# --- identity and safety -----------------------------------------------------------------------------------------

def is_company_email(email):
    """True for an address on one of the company domains. Anything else is refused."""
    if not email or "@" not in email:
        return False
    return email.strip().lower().rsplit("@", 1)[-1] in COMPANY_DOMAINS


def identity(client, user_id):
    """The Slack user's company email and name, cached for 30 minutes. None when Slack cannot say."""
    now = time.time()
    cached = _profiles.get(user_id)
    if cached and cached[0] > now:
        return cached[1]
    try:
        res = client.users_info(user=user_id)
    except Exception:
        log.exception("users_info failed")
        return None
    user = res.get("user") or {}
    profile = user.get("profile") or {}
    email = str(profile.get("email") or "").strip().lower()
    name = str(user.get("real_name") or profile.get("real_name") or user.get("name") or email).strip()
    ident = {"email": email, "name": name}
    _profiles[user_id] = (now + PROFILE_TTL_SEC, ident)
    return ident


def dedupe(key):
    """True the first time a key is seen within the TTL. False for a Slack redelivery."""
    now = time.time()
    with _lock:
        for stored, expires in list(_seen.items()):
            if expires < now:
                del _seen[stored]
        if not key or key in _seen:
            return False
        _seen[key] = now + DEDUPE_TTL_SEC
        return True


def clean_text(text, bot_uid):
    """The question without the @Jarvis mention, trimmed and capped."""
    stripped = str(text or "")
    if bot_uid:
        stripped = stripped.replace(f"<@{bot_uid}>", " ")
    return re.sub(r"\s+", " ", stripped).strip()[:MAX_MESSAGE_CHARS]


def bot_user_id(body):
    authorizations = body.get("authorizations") or [{}]
    return str((authorizations[0] or {}).get("user_id") or "")


# --- the brain call ----------------------------------------------------------------------------------------------

def call_brain(path, payload):
    """POST to the Jarvis backend with the bot secret. Returns (status, body). Status 0 means unreachable."""
    if not BRAIN_API_URL or not BRAIN_SECRET:
        return 0, {"error": "not_configured"}
    request = urllib.request.Request(
        BRAIN_API_URL + path,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "x-jarvis-bot-secret": BRAIN_SECRET},
    )
    try:
        with urllib.request.urlopen(request, timeout=BRAIN_TIMEOUT_SEC) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        try:
            body = json.loads(err.read().decode("utf-8") or "{}")
        except Exception:
            body = {}
        return err.code, body
    except Exception as err:
        log.error("brain call failed: %s", type(err).__name__)
        return 0, {"error": "unreachable"}


def friendly_error(status, body):
    """Shows the backend's own plain validation message when there is one. Everything else gets one generic line."""
    if 400 <= status < 500 and status not in (401, 403, 404, 429) and body.get("error"):
        return str(body["error"])[:300]
    if status == 429:
        return str(body.get("error") or "Too many questions in a minute. Wait a moment and try again.")[:300]
    return FRIENDLY_FAILURE


def brain_payload(message, ident, channel, thread_ts, user_id):
    return {
        "message": message,
        "user_email": ident["email"],
        "user_name": ident["name"],
        "channel_id": channel,
        "thread_ts": thread_ts,
        "user_id": user_id,
    }


# --- Block Kit ---------------------------------------------------------------------------------------------------

def answer_blocks(reply, path, question):
    """The answer as a section, plus Confirm / Cancel when a governed action is waiting, or feedback buttons on knowledge answers."""
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": str(reply)[:2900]}}]
    pending = PENDING_RX.search(reply or "")
    if pending:
        action_id = pending.group(1).upper()
        blocks.append(
            {
                "type": "actions",
                "block_id": "brain_confirm_block",
                "elements": [
                    {"type": "button", "action_id": "brain_confirm", "style": "primary", "text": {"type": "plain_text", "text": "Confirm"}, "value": action_id},
                    {"type": "button", "action_id": "brain_cancel", "text": {"type": "plain_text", "text": "Cancel"}, "value": action_id},
                ],
            }
        )
    elif path in FEEDBACK_PATHS:
        value = json.dumps({"q": str(question)[:300], "r": str(reply)[:200]}, ensure_ascii=False)
        blocks.append(
            {
                "type": "actions",
                "block_id": "brain_feedback_block",
                "elements": [
                    {"type": "button", "action_id": "brain_helpful", "text": {"type": "plain_text", "text": "Helpful"}, "value": value},
                    {"type": "button", "action_id": "brain_gap", "text": {"type": "plain_text", "text": "Report gap"}, "value": value},
                ],
            }
        )
    return blocks


# --- Slack I/O ---------------------------------------------------------------------------------------------------

def _post(client, channel, thread_ts, text, blocks=None):
    try:
        kwargs = {"channel": channel, "text": str(text)[:2900]}
        if thread_ts:
            kwargs["thread_ts"] = thread_ts
        if blocks:
            kwargs["blocks"] = blocks
        client.chat_postMessage(**kwargs)
    except Exception:
        log.exception("chat_postMessage failed")


def thread_is_ours(client, channel, thread_ts, bot_uid):
    """True when the bot has already answered in this thread, so a plain thread reply is part of a Jarvis conversation."""
    if not (channel and thread_ts and bot_uid):
        return False
    try:
        replies = client.conversations_replies(channel=channel, ts=thread_ts, limit=100)
    except Exception:
        log.exception("conversations_replies failed")
        return False
    return any((message or {}).get("user") == bot_uid for message in replies.get("messages") or [])


# --- handlers ----------------------------------------------------------------------------------------------------

def _answer(event, client):
    """
    Two thread values are kept apart on purpose:
      conversation  the key the backend uses to keep a multi-step request together. A channel thread uses its
                    parent message. A DM uses one shared key, so a follow-up question continues the same request.
      post_thread   where the reply lands. A DM reply goes straight into the DM.
    """
    ident = identity(client, event.get("user_id"))
    channel = event.get("channel")
    is_dm = event.get("kind") == "dm"
    conversation = event.get("thread_ts") or (None if is_dm else event.get("ts"))
    post_thread = event.get("thread_ts") or (None if is_dm else event.get("ts"))
    if event.get("kind") == "thread" and not thread_is_ours(client, channel, post_thread, event.get("bot_uid")):
        return {"ok": True, "skipped": "not a Jarvis thread"}
    if not ident or not is_company_email(ident["email"]):
        _post(client, channel, post_thread, "I can answer for company accounts only. Sign in to Slack with your company address and try again.")
        return {"ok": True, "skipped": "not a company account"}
    message = clean_text(event.get("text"), event.get("bot_uid"))
    if len(message) < 2:
        _post(client, channel, post_thread, "Ask a question after the mention, and I will answer it here.")
        return {"ok": True, "skipped": "empty question"}
    status, body = call_brain("/api/brain/slack", brain_payload(message, ident, channel, conversation, event.get("user_id")))
    if status != 200:
        _post(client, channel, post_thread, friendly_error(status, body))
        return {"ok": False, "status": status}
    reply = str(body.get("reply") or FRIENDLY_FAILURE)
    _post(client, channel, post_thread, reply, blocks=answer_blocks(reply, body.get("path", ""), message))
    return {"ok": True, "path": body.get("path", "")}


def _act(event, client):
    """Confirm or Cancel on a governed action. The backend checks that the clicker is the one who asked."""
    ident = identity(client, event.get("user_id"))
    channel = event.get("channel")
    thread_ts = event.get("thread_ts")
    if not ident or not is_company_email(ident["email"]):
        _post(client, channel, thread_ts, "Only company accounts can confirm an action.")
        return {"ok": True, "skipped": "not a company account"}
    action_id = re.sub(r"[^0-9A-Fa-f]", "", str(event.get("value") or ""))[:6].upper()
    if len(action_id) != 6:
        return {"ok": False, "error": "bad action reference"}
    verb = "confirm" if event.get("kind") == "confirm" else "cancel"
    status, body = call_brain("/api/brain/slack", brain_payload(f"{verb} {action_id}", ident, channel, thread_ts, event.get("user_id")))
    text = str(body.get("reply") or FRIENDLY_FAILURE) if status == 200 else friendly_error(status, body)
    _post(client, channel, thread_ts, text)
    return {"ok": status == 200}


def _feedback(event, client):
    ident = identity(client, event.get("user_id"))
    if not ident or not is_company_email(ident["email"]):
        return {"ok": True, "skipped": "not a company account"}
    try:
        value = json.loads(event.get("value") or "{}")
    except ValueError:
        value = {}
    helpful = event.get("helpful") is True
    payload = {
        "helpful": helpful,
        "question": str(value.get("q") or "")[:500] or "(question not kept)",
        "reply": str(value.get("r") or "")[:300],
        "user_email": ident["email"],
        "user_name": ident["name"],
        "channel_id": event.get("channel"),
        "thread_ts": event.get("thread_ts"),
    }
    status, _ = call_brain("/api/brain/slack/feedback", payload)
    note = "Thanks for the feedback." if helpful else "Logged for the platform team to review."
    if status != 200:
        note = FRIENDLY_FAILURE
    try:
        client.chat_postEphemeral(channel=event.get("channel"), user=event.get("user_id"), text=note)
    except Exception:
        log.exception("chat_postEphemeral failed")
    return {"ok": status == 200}


def handle_async_brain_event(event, client):
    """Runs the work for one event. Called by the background invocation, or inline as the fallback."""
    kind = event.get("kind")
    try:
        if kind in ("mention", "dm", "thread"):
            return _answer(event, client)
        if kind in ("confirm", "cancel"):
            return _act(event, client)
        if kind == "feedback":
            return _feedback(event, client)
        return {"ok": False, "error": "unknown kind"}
    except Exception:
        log.exception("brain event failed")
        if event.get("channel"):
            _post(client, event.get("channel"), event.get("thread_ts") or event.get("ts"), FRIENDLY_FAILURE)
        return {"ok": False, "error": "internal"}


def dispatch(payload, client):
    """Acknowledges Slack at once: starts a background invocation, or runs inline when that cannot start."""
    if not dedupe(payload.get("dedupe_key")):
        return False
    if INLINE_ONLY:
        # Localhost runs have no Lambda to invoke, so the work runs here.
        handle_async_brain_event(payload, client)
        return True
    try:
        import boto3  # Available in the Lambda runtime.

        boto3.client("lambda", region_name=AWS_REGION).invoke(
            FunctionName=ASYNC_FUNCTION,
            InvocationType="Event",
            Payload=json.dumps(payload).encode("utf-8"),
        )
    except Exception:
        log.exception("background invoke failed; running inline")
        handle_async_brain_event(payload, client)
    return True


def _event_payload(kind, event, body, bot_uid):
    return {
        "source": "jarvis.brain_async",
        "kind": kind,
        "user_id": event.get("user"),
        "channel": event.get("channel"),
        "ts": event.get("ts"),
        "thread_ts": event.get("thread_ts"),
        "text": event.get("text", ""),
        "bot_uid": bot_uid,
        "dedupe_key": f"{body.get('event_id') or event.get('client_msg_id') or event.get('ts')}:{kind}",
    }


def _action_payload(kind, body, action):
    message = body.get("message") or {}
    user = (body.get("user") or {}).get("id")
    channel = (body.get("channel") or {}).get("id")
    thread = message.get("thread_ts") or message.get("ts")
    return {
        "source": "jarvis.brain_async",
        "kind": kind,
        "user_id": user,
        "channel": channel,
        "thread_ts": thread,
        "value": action.get("value", ""),
        "helpful": False,
        "dedupe_key": f"{user}:{action.get('action_ts') or action.get('action_id')}:{kind}",
    }


def register(app):
    """Registers the mention, DM, thread and button handlers. Does nothing unless BRAIN_BRIDGE_ENABLED is set."""
    if not BRIDGE_ENABLED:
        log.info("brain bridge not enabled (BRAIN_BRIDGE_ENABLED is not set)")
        return

    @app.event("app_mention")
    def _on_mention(body, ack, client):
        ack()
        event = body.get("event") or {}
        if event.get("bot_id"):
            return
        dispatch(_event_payload("mention", event, body, bot_user_id(body)), client)

    @app.event("message")
    def _on_message(body, ack, client):
        ack()
        event = body.get("event") or {}
        if event.get("bot_id") or event.get("subtype") or not event.get("text"):
            return
        bot_uid = bot_user_id(body)
        if bot_uid and f"<@{bot_uid}>" in event.get("text", ""):
            return  # The @mention arrives as app_mention, which owns it.
        if event.get("channel_type") == "im":
            kind = "dm"
        elif event.get("thread_ts") and event.get("thread_ts") != event.get("ts"):
            kind = "thread"
        else:
            return
        dispatch(_event_payload(kind, event, body, bot_uid), client)

    def _button(kind, helpful=None):
        def handler(body, ack, client):
            ack()
            action = (body.get("actions") or [{}])[0]
            payload = _action_payload(kind, body, action)
            if helpful is not None:
                payload["helpful"] = helpful
            dispatch(payload, client)
        return handler

    app.action("brain_confirm")(_button("confirm"))
    app.action("brain_cancel")(_button("cancel"))
    app.action("brain_helpful")(_button("feedback", helpful=True))
    app.action("brain_gap")(_button("feedback", helpful=False))

    if NATURAL_LANGUAGE_ONLY:
        # Every slash command gets the same plain redirect. Only this listener exists for commands in this mode,
        # so nothing else answers and nothing is answered twice.
        @app.command(re.compile(r"^/"))
        def _slash_retired(ack):
            ack(SLASH_RETIRED_TEXT)

    log.info("brain bridge registered (natural language only: %s)", NATURAL_LANGUAGE_ONLY)
