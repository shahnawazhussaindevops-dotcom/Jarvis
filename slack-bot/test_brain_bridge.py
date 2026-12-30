"""Unit tests for brain_bridge_module. Run from this folder with: python -m unittest -v test_brain_bridge

Slack and the Jarvis backend are replaced by fakes, so no network call is made.
"""

import io
import json
import os
import unittest
from unittest import mock

os.environ["JARVIS_BRAIN_API_URL"] = "https://brain.test"
os.environ["BRAIN_BOT_SECRET"] = "test-bot-secret-0123456789"

import brain_bridge_module as bridge  # noqa: E402


class FakeClient:
    def __init__(self, email="someone@lenskart.in", bot_replied=True):
        self.email = email
        self.bot_replied = bot_replied
        self.posts = []
        self.ephemeral = []
        self.users_calls = 0

    def users_info(self, user):
        self.users_calls += 1
        return {"user": {"real_name": "Someone Lenskart", "profile": {"email": self.email}}}

    def chat_postMessage(self, **kwargs):
        self.posts.append(kwargs)

    def chat_postEphemeral(self, **kwargs):
        self.ephemeral.append(kwargs)

    def conversations_replies(self, **kwargs):
        messages = [{"user": "U_HUMAN", "text": "start"}]
        if self.bot_replied:
            messages.append({"user": "U_BOT", "text": "answer"})
        return {"messages": messages}


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeApp:
    def __init__(self):
        self.events = {}
        self.actions = {}
        self.commands = []

    def event(self, name):
        def deco(fn):
            self.events[name] = fn
            return fn
        return deco

    def action(self, name):
        def deco(fn):
            self.actions[name] = fn
            return fn
        return deco

    def command(self, name):
        def deco(fn):
            self.commands.append((name, fn))
            return fn
        return deco


class BridgeTests(unittest.TestCase):
    def setUp(self):
        bridge._seen.clear()
        bridge._profiles.clear()

    def test_confirm_and_cancel_buttons_appear_when_an_action_is_waiting(self):
        reply = "Access to lk-juno as developer. Dry run.\n\nReply `confirm 1F2B4A` to run it, or `cancel 1F2B4A` to drop it."
        blocks = bridge.answer_blocks(reply, "request", "give me access")
        actions = [b for b in blocks if b["type"] == "actions"]
        self.assertEqual(len(actions), 1)
        ids = {e["action_id"]: e["value"] for e in actions[0]["elements"]}
        self.assertEqual(ids, {"brain_confirm": "1F2B4A", "brain_cancel": "1F2B4A"})

    def test_feedback_buttons_appear_on_knowledge_answers_and_stay_under_slack_limit(self):
        long_question = "why " * 200
        blocks = bridge.answer_blocks("Here is what I can verify.", "knowledge", long_question)
        elements = blocks[-1]["elements"]
        self.assertEqual({e["action_id"] for e in elements}, {"brain_helpful", "brain_gap"})
        for element in elements:
            self.assertLessEqual(len(element["value"]), 2000, "a Slack button value must stay under 2000 characters")
            self.assertIn("q", json.loads(element["value"]))

    def test_no_feedback_buttons_on_a_plain_action_result(self):
        blocks = bridge.answer_blocks("Cancelled. Nothing was changed.", "request", "cancel")
        self.assertEqual([b["type"] for b in blocks], ["section"])

    def test_mention_is_removed_from_the_question(self):
        self.assertEqual(bridge.clean_text("<@UBOT>   why is   juno slow? ", "UBOT"), "why is juno slow?")

    def test_only_company_domains_are_accepted(self):
        self.assertTrue(bridge.is_company_email("a@lenskart.com"))
        self.assertTrue(bridge.is_company_email("a@lenskart.in"))
        self.assertFalse(bridge.is_company_email("a@gmail.com"))
        self.assertFalse(bridge.is_company_email("a.lenskart.com@evil.example"))
        self.assertFalse(bridge.is_company_email(""))

    def test_identity_is_cached_for_the_ttl(self):
        client = FakeClient()
        first = bridge.identity(client, "U1")
        second = bridge.identity(client, "U1")
        self.assertEqual(first, second)
        self.assertEqual(client.users_calls, 1)
        self.assertEqual(first["email"], "someone@lenskart.in")

    def test_a_redelivered_slack_event_is_dropped(self):
        self.assertTrue(bridge.dedupe("evt-1"))
        self.assertFalse(bridge.dedupe("evt-1"))
        self.assertFalse(bridge.dedupe(""))

    def test_mention_gets_a_threaded_answer_with_the_identity_and_thread(self):
        client = FakeClient()
        captured = {}

        def fake_brain(path, payload):
            captured["path"] = path
            captured["payload"] = payload
            return 200, {"reply": "Here is what I can verify.", "path": "knowledge", "mode": "offline"}

        event = {"kind": "mention", "user_id": "U1", "channel": "C1", "ts": "111.1", "thread_ts": None, "text": "<@UBOT> why is juno slow?", "bot_uid": "UBOT"}
        with mock.patch.object(bridge, "call_brain", fake_brain):
            result = bridge.handle_async_brain_event(event, client)
        self.assertTrue(result["ok"])
        self.assertEqual(captured["path"], "/api/brain/slack")
        self.assertEqual(captured["payload"]["user_email"], "someone@lenskart.in")
        self.assertEqual(captured["payload"]["channel_id"], "C1")
        self.assertEqual(captured["payload"]["thread_ts"], "111.1")
        self.assertEqual(captured["payload"]["message"], "why is juno slow?")
        self.assertEqual(client.posts[-1]["thread_ts"], "111.1")
        self.assertTrue(any(b["type"] == "actions" for b in client.posts[-1]["blocks"]))

    def test_a_dm_shares_one_conversation_key_and_replies_without_a_thread(self):
        captured = {}

        def fake_brain(path, payload):
            captured.setdefault("thread_ids", []).append(payload["thread_ts"])
            return 200, {"reply": "ok", "path": "knowledge"}

        client = FakeClient()
        first = {"kind": "dm", "user_id": "U1", "channel": "D1", "ts": "7.1", "text": "give me AWS access", "bot_uid": "UBOT"}
        second = {"kind": "dm", "user_id": "U1", "channel": "D1", "ts": "7.9", "text": "account 123456789012", "bot_uid": "UBOT"}
        with mock.patch.object(bridge, "call_brain", fake_brain):
            bridge.handle_async_brain_event(first, client)
            bridge.handle_async_brain_event(second, client)
        self.assertEqual(captured["thread_ids"], [None, None], "both DM turns must share the same conversation key")
        self.assertNotIn("thread_ts", client.posts[-1], "a DM reply goes straight into the DM")

    def test_the_bot_secret_is_sent_as_a_header(self):
        captured = {}

        def fake_urlopen(request, timeout):
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            captured["timeout"] = timeout
            return FakeResponse(json.dumps({"reply": "ok"}).encode("utf-8"))

        with mock.patch.object(bridge.urllib.request, "urlopen", fake_urlopen):
            status, body = bridge.call_brain("/api/brain/slack", {"message": "hi"})
        self.assertEqual(status, 200)
        self.assertEqual(captured["headers"]["x-jarvis-bot-secret"], "test-bot-secret-0123456789")
        self.assertLessEqual(captured["timeout"], 25)

    def test_thread_reply_is_answered_only_inside_a_jarvis_thread(self):
        # The fake thread's bot message carries U_BOT, so the event must name that same bot user.
        event = {"kind": "thread", "user_id": "U1", "channel": "C1", "ts": "222.2", "thread_ts": "111.1", "text": "and the pool?", "bot_uid": "U_BOT"}
        calls = []

        def fake_brain(path, payload):
            calls.append(payload)
            return 200, {"reply": "ok", "path": "knowledge"}

        with mock.patch.object(bridge, "call_brain", fake_brain):
            skipped = bridge.handle_async_brain_event(event, FakeClient(bot_replied=False))
            answered = bridge.handle_async_brain_event(event, FakeClient(bot_replied=True))
        self.assertEqual(skipped.get("skipped"), "not a Jarvis thread")
        self.assertTrue(answered["ok"])
        self.assertEqual(len(calls), 1, "only the Jarvis thread gets an answer")

    def test_a_non_company_account_is_refused_before_any_brain_call(self):
        calls = []
        with mock.patch.object(bridge, "call_brain", lambda *a: calls.append(a) or (200, {})):
            client = FakeClient(email="someone@gmail.com")
            event = {"kind": "dm", "user_id": "U9", "channel": "D1", "ts": "5.5", "text": "hello", "bot_uid": "UBOT"}
            result = bridge.handle_async_brain_event(event, client)
        self.assertEqual(calls, [])
        self.assertEqual(result.get("skipped"), "not a company account")
        self.assertIn("company accounts only", client.posts[-1]["text"])

    def test_a_brain_failure_gets_one_plain_line_and_no_internal_detail(self):
        client = FakeClient()
        with mock.patch.object(bridge, "call_brain", lambda *a: (500, {"error": "Traceback: secret stack detail"})):
            event = {"kind": "mention", "user_id": "U1", "channel": "C1", "ts": "1.1", "text": "<@UBOT> status?", "bot_uid": "UBOT"}
            result = bridge.handle_async_brain_event(event, client)
        self.assertFalse(result["ok"])
        text = client.posts[-1]["text"]
        self.assertEqual(text, bridge.FRIENDLY_FAILURE)
        self.assertNotIn("Traceback", text)

    def test_a_validation_message_from_the_backend_is_shown_as_it_is(self):
        self.assertEqual(bridge.friendly_error(400, {"error": "Email must be a company address."}), "Email must be a company address.")
        self.assertEqual(bridge.friendly_error(401, {"error": "nope"}), bridge.FRIENDLY_FAILURE)

    def test_confirm_button_sends_the_confirm_command_for_the_clicker(self):
        seen = {}

        def fake_brain(path, payload):
            seen["message"] = payload["message"]
            seen["email"] = payload["user_email"]
            return 200, {"reply": "Status: triggered."}

        event = {"kind": "confirm", "user_id": "U1", "channel": "C1", "thread_ts": "1.1", "value": "1f2b4a"}
        with mock.patch.object(bridge, "call_brain", fake_brain):
            result = bridge.handle_async_brain_event(event, FakeClient())
        self.assertTrue(result["ok"])
        self.assertEqual(seen["message"], "confirm 1F2B4A")
        self.assertEqual(seen["email"], "someone@lenskart.in")

    def test_feedback_button_posts_helpful_or_gap_and_thanks_the_user_privately(self):
        seen = {}

        def fake_brain(path, payload):
            seen.setdefault("calls", []).append((path, payload))
            return 200, {"ok": True}

        value = json.dumps({"q": "why is juno slow", "r": "check the pool"})
        client = FakeClient()
        with mock.patch.object(bridge, "call_brain", fake_brain):
            bridge.handle_async_brain_event({"kind": "feedback", "helpful": True, "user_id": "U1", "channel": "C1", "thread_ts": "1.1", "value": value}, client)
            bridge.handle_async_brain_event({"kind": "feedback", "helpful": False, "user_id": "U1", "channel": "C1", "thread_ts": "1.1", "value": value}, client)
        first = seen["calls"][0][1]
        second = seen["calls"][1][1]
        self.assertEqual(seen["calls"][0][0], "/api/brain/slack/feedback")
        self.assertTrue(first["helpful"])
        self.assertFalse(second["helpful"])
        self.assertEqual(first["question"], "why is juno slow")
        self.assertEqual(len(client.ephemeral), 2)

    def test_the_answer_is_acknowledged_before_the_work_is_dispatched(self):
        order = []
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", True):
            bridge.register(app)
        body = {"event_id": "Ev1", "authorizations": [{"user_id": "UBOT"}], "event": {"user": "U1", "channel": "C1", "ts": "3.3", "text": "<@UBOT> hi"}}

        def ack():
            order.append("ack")

        with mock.patch.object(bridge, "dispatch", lambda payload, client: order.append("dispatch") or True):
            app.events["app_mention"](body=body, ack=ack, client=FakeClient())
        self.assertEqual(order, ["ack", "dispatch"])

    def test_dispatch_runs_inline_when_the_background_invoke_cannot_start(self):
        client = FakeClient()
        calls = []

        def fake_brain(path, payload):
            calls.append(path)
            return 200, {"reply": "inline answer", "path": "knowledge"}

        payload = {"kind": "mention", "user_id": "U1", "channel": "C1", "ts": "9.9", "text": "<@UBOT> status", "bot_uid": "UBOT", "dedupe_key": "inline-1"}
        with mock.patch.object(bridge, "call_brain", fake_brain):
            # boto3 is absent in this test environment, so the invoke fails and the inline path must answer.
            with mock.patch.dict("sys.modules", {"boto3": None}):
                self.assertTrue(bridge.dispatch(payload, client))
        self.assertEqual(calls, ["/api/brain/slack"])
        self.assertEqual(client.posts[-1]["text"], "inline answer")

    def test_localhost_mode_runs_inline_without_any_lambda_call(self):
        client = FakeClient()
        payload = {"kind": "mention", "user_id": "U1", "channel": "C1", "ts": "8.8", "text": "<@UBOT> hi", "bot_uid": "UBOT", "dedupe_key": "local-1"}
        invoked = mock.Mock()
        fake_boto3 = mock.Mock()
        fake_boto3.client.return_value.invoke = invoked
        with mock.patch.object(bridge, "INLINE_ONLY", True), mock.patch.dict("sys.modules", {"boto3": fake_boto3}):
            with mock.patch.object(bridge, "call_brain", lambda *a: (200, {"reply": "local answer", "path": "knowledge"})):
                self.assertTrue(bridge.dispatch(payload, client))
        invoked.assert_not_called()
        self.assertEqual(client.posts[-1]["text"], "local answer")

    def test_a_redelivered_event_is_not_dispatched_twice(self):
        payload = {"kind": "mention", "dedupe_key": "same-event"}
        handle = mock.Mock(return_value={"ok": True})
        with mock.patch.object(bridge, "handle_async_brain_event", handle):
            with mock.patch.dict("sys.modules", {"boto3": None}):
                self.assertTrue(bridge.dispatch(payload, FakeClient()))
                self.assertFalse(bridge.dispatch(payload, FakeClient()))
        self.assertEqual(handle.call_count, 1)

    def test_register_does_nothing_unless_the_bridge_is_enabled(self):
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", False):
            bridge.register(app)
        self.assertEqual(app.events, {})
        self.assertEqual(app.actions, {})

    def test_register_wires_mentions_dms_threads_and_every_button(self):
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", True):
            bridge.register(app)
        self.assertEqual(set(app.events), {"app_mention", "message"})
        self.assertEqual(set(app.actions), {"brain_confirm", "brain_cancel", "brain_helpful", "brain_gap"})

    def test_natural_language_only_retires_every_slash_command_with_one_redirect(self):
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", True), mock.patch.object(bridge, "NATURAL_LANGUAGE_ONLY", True):
            bridge.register(app)
        self.assertEqual(len(app.commands), 1)
        pattern, handler = app.commands[0]
        self.assertIsNotNone(pattern.match("/gitlab-access"))
        self.assertIsNotNone(pattern.match("/ccb"))
        self.assertIsNone(pattern.match("hello"))
        replies = []
        handler(ack=lambda text: replies.append(text))
        self.assertEqual(replies, [bridge.SLASH_RETIRED_TEXT])
        self.assertIn("plain language", replies[0])

    def test_without_the_flag_no_slash_redirect_is_added(self):
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", True), mock.patch.object(bridge, "NATURAL_LANGUAGE_ONLY", False):
            bridge.register(app)
        self.assertEqual(app.commands, [])

    def test_bot_messages_and_the_bots_own_mentions_are_ignored_by_the_message_handler(self):
        app = FakeApp()
        with mock.patch.object(bridge, "BRIDGE_ENABLED", True):
            bridge.register(app)
        seen = []
        with mock.patch.object(bridge, "dispatch", lambda payload, client: seen.append(payload) or True):
            ack = lambda: None  # noqa: E731
            app.events["message"](body={"authorizations": [{"user_id": "UBOT"}], "event": {"text": "<@UBOT> hi", "channel_type": "im", "user": "U1", "ts": "1.1", "channel": "D1"}}, ack=ack, client=FakeClient())
            app.events["message"](body={"authorizations": [{"user_id": "UBOT"}], "event": {"text": "bot says hi", "bot_id": "B1", "channel_type": "im", "ts": "1.2", "channel": "D1"}}, ack=ack, client=FakeClient())
            app.events["message"](body={"authorizations": [{"user_id": "UBOT"}], "event": {"text": "a DM", "channel_type": "im", "user": "U1", "ts": "1.3", "channel": "D1"}}, ack=ack, client=FakeClient())
        self.assertEqual([p["kind"] for p in seen], ["dm"])


if __name__ == "__main__":
    unittest.main()
