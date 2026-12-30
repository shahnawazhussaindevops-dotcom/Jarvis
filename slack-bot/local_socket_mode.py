"""
Runs the Jarvis Slack bot on localhost over Socket Mode. Nothing public is needed: Slack connects out to this process.

Run it with Python 3.12 (the Lambda runtime version), from the folder that holds lambda_function.py:

    python local_socket_mode.py

Tokens are read from the environment of the shell that runs this. They are never written to a file:
    SLACK_BOT_TOKEN        xoxb-...  bot token (OAuth)
    SLACK_APP_TOKEN        xapp-...  app-level token with connections:write (Socket Mode)
    SLACK_SIGNING_SECRET   the app's signing secret (the module reads it on import)
    BRAIN_BRIDGE_ENABLED   true
    BRAIN_ASYNC_INLINE     true      work runs in this process, no Lambda invoke
    JARVIS_BRAIN_API_URL   http://localhost:4000
    BRAIN_BOT_SECRET       the same value the localhost backend was started with

Modules that need the Lambda file system (/tmp) or a Linux-only binary may report a failed registration here.
They work in the deployed Lambda, and the brain bridge is not affected by them.
"""

import os
import sys


def main():
    bot_token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
    app_token = os.environ.get("SLACK_APP_TOKEN", "").strip()
    if not bot_token.startswith("xoxb-"):
        sys.exit("SLACK_BOT_TOKEN must be the bot token (starts with xoxb-).")
    if not app_token.startswith("xapp-"):
        sys.exit("SLACK_APP_TOKEN must be the app-level token (starts with xapp-). Socket Mode needs it.")
    if not os.environ.get("SLACK_SIGNING_SECRET", "").strip():
        sys.exit("SLACK_SIGNING_SECRET is required, because the bot module reads it on import.")

    # Imported after the checks, because the module reads its environment on import.
    import lambda_function
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    print("[local] Jarvis Slack bot starting over Socket Mode.")
    print(f"[local] registered modules: {', '.join(lambda_function.REGISTERED_MODULES)}")
    if lambda_function.FAILED_MODULES:
        print(f"[local] modules that did not load here (see the note in this file): {', '.join(lambda_function.FAILED_MODULES)}")
    SocketModeHandler(lambda_function.app, app_token).start()


if __name__ == "__main__":
    main()
