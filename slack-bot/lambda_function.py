import os
import sys
import hmac
import json
import time
import base64
import hashlib
import logging
import traceback
import importlib
import importlib.util
import importlib.machinery
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import parse_qs
from slack_bolt import App
from slack_bolt.adapter.aws_lambda import SlackRequestHandler

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("jarvis_lambda")

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "").strip()
SIGNING_SECRET = os.environ.get("SLACK_SIGNING_SECRET", "").strip()

app = App(
    token=BOT_TOKEN or "xoxb-missing",
    signing_secret=SIGNING_SECRET or "missing-secret",
    process_before_response=True,
    token_verification_enabled=False,
)

MODULES = (
    "shah_autoreply_module",
    "ccb_checkpoint_module",
    "gitlab_access_module",
    "gitlab_automation_module",
    "oncall_service",
    "access_request_module",
    "incident_module",
    "service_owner_module",
    "apm_status_module",
    "roster_module",
    "noc_templates",
    "noc_jarvisai_module",
    "ask_jarvis_module",
    "brain_bridge_module",
    "jarvis_mcp_agent",
)

REGISTERED_MODULES = []
FAILED_MODULES = {}


def _import_module_flexible(mod_name):
    try:
        return importlib.import_module(mod_name)
    except ModuleNotFoundError:
        bare_path = os.path.join(BASE_DIR, mod_name)
        if os.path.isfile(bare_path):
            loader = importlib.machinery.SourceFileLoader(mod_name, bare_path)
            spec = importlib.util.spec_from_loader(mod_name, loader)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                log.warning("Loaded extensionless module '%s' from %s", mod_name, bare_path)
                return mod
        raise


# When the brain bridge is on, it owns mentions and direct messages. The older agent must not also answer them.
BRAIN_BRIDGE_ENABLED = os.environ.get("BRAIN_BRIDGE_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
# Natural language only (BRAIN_ONLY=true): the bridge is the only module that loads. Slash commands are retired.
NATURAL_LANGUAGE_ONLY = os.environ.get("BRAIN_ONLY", "").strip().lower() in ("1", "true", "yes", "on")

for _mod_name in MODULES:
    if NATURAL_LANGUAGE_ONLY and _mod_name != "brain_bridge_module":
        log.info("Skipped %s: natural language only", _mod_name)
        continue
    if _mod_name == "jarvis_mcp_agent" and BRAIN_BRIDGE_ENABLED:
        log.info("Skipped jarvis_mcp_agent: the brain bridge owns mentions and direct messages")
        continue
    try:
        _mod = _import_module_flexible(_mod_name)
        if hasattr(_mod, "register"):
            _mod.register(app)
            REGISTERED_MODULES.append(_mod_name)
            log.info("Registered %s", _mod_name)
    except ModuleNotFoundError:
        log.info("Optional module %s not present — skipped", _mod_name)
    except Exception as _reg_err:
        FAILED_MODULES[_mod_name] = str(_reg_err)
        log.error("Failed registering %s:\n%s", _mod_name, traceback.format_exc())

slack_handler = SlackRequestHandler(app=app)


def _verify_slack_sig(headers, raw_body, max_skew=300):
    if not SIGNING_SECRET:
        return False
    try:
        ts = headers.get("x-slack-request-timestamp", "")
        sig = headers.get("x-slack-signature", "")
        if not ts or not sig or abs(time.time() - int(ts)) > max_skew:
            return False
        expected = "v0=" + hmac.new(
            SIGNING_SECRET.encode("utf-8"),
            f"v0:{ts}:{raw_body}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig)
    except Exception:
        return False


def _verify_internal_async_sig(headers, raw_body):
    if not SIGNING_SECRET:
        return False
    try:
        ts = headers.get("x-jarvis-async-ts", "")
        sig = headers.get("x-jarvis-async-sig", "")
        if not ts or not sig or abs(time.time() - int(ts)) > 120:
            return False
        expected = hmac.new(
            SIGNING_SECRET.encode("utf-8"),
            f"async:{ts}:{raw_body}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig)
    except Exception:
        return False


def _json_http(status, obj):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Jarvis-Passcode",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        },
        "body": json.dumps(obj, ensure_ascii=False),
    }


def _serve_builtin_web_ui_and_api(event):
    rc = event.get("requestContext") or {}
    http_info = rc.get("http") or {}
    method = (http_info.get("method") or event.get("httpMethod") or "GET").upper()
    path = http_info.get("path") or event.get("rawPath") or event.get("path") or "/"
    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}

    if path == "/api/internal-async" and method == "POST":
        raw_body = event.get("body") or "{}"
        if event.get("isBase64Encoded") and raw_body:
            raw_body = base64.b64decode(raw_body).decode("utf-8", errors="replace")
        if not _verify_internal_async_sig(headers, raw_body):
            return _json_http(403, {"ok": False, "error": "forbidden"})
        payload = json.loads(raw_body)
        src = payload.get("source", "")
        if src == "jarvis.gitlab_access_async":
            import gitlab_access_module
            return _json_http(200, gitlab_access_module.handle_async_gitlab_access_event(payload, app.client))
        if src == "jarvis.gitlab_async":
            import gitlab_automation_module
            return _json_http(200, gitlab_automation_module.handle_async_gitlab_event(payload, app.client))
        if src == "jarvis.ccb_async":
            import ccb_checkpoint_module
            return _json_http(200, ccb_checkpoint_module.handle_async_ccb_event(payload, app.client))
        return _json_http(400, {"ok": False, "error": f"unknown async source {src}"})

    if path == "/api/bot-health" and method == "GET":
        return _json_http(200, {
            "ok": True,
            "registered_modules": REGISTERED_MODULES,
            "failed_modules": FAILED_MODULES,
        })

    try:
        import jarvis_web_portal
        if jarvis_web_portal.can_handle_http(event):
            return jarvis_web_portal.handle_http_event(event, app.client)
    except ModuleNotFoundError:
        pass

    if method == "OPTIONS":
        return _json_http(200, {"ok": True})

    if method == "GET" and path in ("", "/", "/ui", "/index.html"):
        for candidate in ("jarvis_web_ui.html", "Jarvis.lens.html"):
            ui_path = os.path.join(BASE_DIR, candidate)
            if os.path.exists(ui_path):
                with open(ui_path, encoding="utf-8") as f:
                    return {
                        "statusCode": 200,
                        "headers": {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache"},
                        "body": f.read(),
                    }
        return _json_http(200, {"status": "Jarvis Slack Bot Active", "registered_modules": REGISTERED_MODULES})

    raw_body = event.get("body") or "{}"
    if event.get("isBase64Encoded") and raw_body:
        raw_body = base64.b64decode(raw_body).decode("utf-8", errors="replace")
    body = json.loads(raw_body) if raw_body.strip().startswith("{") else {}

    if path == "/api/slack-sync" and method == "POST":
        ch = (body.get("channel") or "").strip()
        txt = (body.get("text") or "").strip()
        uname = (body.get("user_name") or "Web Portal").strip()
        if not ch or not txt:
            return _json_http(400, {"ok": False, "error": "channel and text required"})
        app.client.chat_postMessage(channel=ch, text=f"🌐 *Synced from jarvis.lens* _(by {uname})_\n{txt}")
        return _json_http(200, {"ok": True})

    if path == "/api/chat" and method == "POST":
        msg = (body.get("message") or "").strip()
        try:
            import jarvis_mcp_agent
            uid = ((body.get("user") or {}).get("uid")) or "U0BU96QG5F1"
            ans = jarvis_mcp_agent.run_jarvis_agent(msg, [], uid, channel_name="web-portal")
            return _json_http(200, {"reply": ans, "trace": ["jarvis_mcp_agent.run_jarvis_agent()"]})
        except Exception as e:
            return _json_http(200, {"reply": f"✅ **Jarvis Active!** Received `{msg}`.", "trace": [str(e)]})

    return None


def handler(event, context):
    try:
        # 1. Async background workers (GitLab Access, GitLab Preprod Pipeline/Create, Checkpoint CCB)
        if isinstance(event, dict) and event.get("source") == "jarvis.gitlab_access_async":
            import gitlab_access_module
            res = gitlab_access_module.handle_async_gitlab_access_event(event, app.client)
            return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(res)}

        if isinstance(event, dict) and event.get("source") == "jarvis.gitlab_async":
            import gitlab_automation_module
            res = gitlab_automation_module.handle_async_gitlab_event(event, app.client)
            return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(res)}

        if isinstance(event, dict) and event.get("source") == "jarvis.ccb_async":
            import ccb_checkpoint_module
            res = ccb_checkpoint_module.handle_async_ccb_event(event, app.client)
            return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(res)}

        # Brain bridge: the background half of a mention, DM, thread reply or button press.
        if isinstance(event, dict) and event.get("source") == "jarvis.brain_async":
            import brain_bridge_module
            res = brain_bridge_module.handle_async_brain_event(event, app.client)
            return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(res)}

        # 2. EventBridge 5-minute scheduled checks
        if isinstance(event, dict) and (
            event.get("source") in ("aws.events", "jarvis.shift_check", "jarvis.ccb_check")
            or event.get("detail-type") == "Scheduled Event"
        ):
            out = {}
            if event.get("source") != "jarvis.ccb_check":
                try:
                    import oncall_service
                    out["shift_check"] = oncall_service.run_shift_check_once(app.client, force=bool(event.get("force")))
                except Exception as sc_err:
                    log.error("Shift check error:\n%s", traceback.format_exc())
                    out["shift_check_error"] = str(sc_err)

                try:
                    import roster_module
                    out["roster_prewarm"] = roster_module.prewarm_current_rosters()
                except Exception as pw_err:
                    out["roster_prewarm_note"] = str(pw_err)

            try:
                import ccb_checkpoint_module
                out["ccb_30min_alerts"] = ccb_checkpoint_module.run_ccb_30min_notifier(app.client)
            except Exception as ccb_err:
                log.error("CCB 30-min notifier error:\n%s", traceback.format_exc())
                out["ccb_30min_error"] = str(ccb_err)

            return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(out)}

        if isinstance(event, dict):
            headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}

            qsp = event.get("queryStringParameters") or {}
            if isinstance(qsp, dict) and qsp.get("shah_gif"):
                import shah_autoreply_module
                return shah_autoreply_module.serve_gif_http_response()

            is_slack_request = bool(headers.get("x-slack-signature"))
            if not is_slack_request:
                rc = event.get("requestContext") or {}
                http_info = rc.get("http") or {}
                method = (http_info.get("method") or event.get("httpMethod") or "").upper()
                path = http_info.get("path") or event.get("rawPath") or event.get("path") or ""
                if method in ("GET", "OPTIONS") or path.startswith("/api/"):
                    web_resp = _serve_builtin_web_ui_and_api(event)
                    if web_resp is not None:
                        return web_resp

            if headers.get("x-slack-retry-num"):
                return {"statusCode": 200, "body": ""}

            raw_body = event.get("body") or ""
            if event.get("isBase64Encoded") and raw_body:
                raw_body = base64.b64decode(raw_body).decode("utf-8", errors="replace")

            if not NATURAL_LANGUAGE_ONLY and ("oncall-roaster-month" in raw_body or "oncall-roaster-date" in raw_body) and "command=" in raw_body:
                if _verify_slack_sig(headers, raw_body):
                    form = {k: v[0] for k, v in parse_qs(raw_body, keep_blank_values=True).items() if v}
                    cmd_name = form.get("command", "")
                    if cmd_name in ("/oncall-roaster-month", "/oncall-roaster-date"):
                        try:
                            import roster_module
                            kind = "month" if "month" in cmd_name else "date"
                            roster_module.deliver_roster_job(
                                kind,
                                form.get("text") or "",
                                form.get("channel_id") or "",
                                form.get("user_id") or "",
                                form.get("response_url") or "",
                                app.client,
                            )
                            return {"statusCode": 200, "body": ""}
                        except Exception as exc:
                            tb = traceback.format_exc()[-500:]
                            return {
                                "statusCode": 200,
                                "headers": {"Content-Type": "application/json"},
                                "body": json.dumps({
                                    "response_type": "ephemeral",
                                    "text": f":warning: Roster error: `{exc}`\n```{tb}```",
                                }),
                            }

        if not BOT_TOKEN or not SIGNING_SECRET:
            return {"statusCode": 500, "body": "Missing SLACK_BOT_TOKEN or SLACK_SIGNING_SECRET"}

        return slack_handler.handle(event, context)

    except Exception as top_exc:
        log.error("Unhandled Lambda error:\n%s", traceback.format_exc())
        raw_b = str((event or {}).get("body", "")) if isinstance(event, dict) else ""
        if "view_submission" in raw_b:
            return {"statusCode": 200, "body": ""}
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps({"response_type": "ephemeral", "text": f":warning: Jarvis runtime error: `{top_exc}`"}),
        }


lambda_handler = handler