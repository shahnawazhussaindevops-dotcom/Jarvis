import re

DOC = "https://docs.google.com/document/d/1aXGcCvo9hD5LzwaDYSQds7iGiIYnX4VDUlDNZBEWaZs/edit?tab=t.0#heading=h.wmduw4qgn7se"

TOOLS = {
    "claude": ("Claude", ["valar claude on", "valar claude-desktop on"]),
    "claude_code": ("Claude Code", ["valar claude on"]),
    "claude_cowork": ("Claude Cowork", ["valar claude-desktop on"]),
    "cursor": ("Cursor", ["valar cursor on"]),
    "codex": ("Codex", ["valar codex on"]),
}

ALIASES = {
    "claudecode": "claude_code",
    "code": "claude_code",
    "cowork": "claude_cowork",
    "claudecowork": "claude_cowork",
}

def steps(key):
    name, cmds = TOOLS[key]
    cmd_text = "\n".join(cmds)
    return (
        ":key: *How to get " + name + " access*\n"
        "Access to Claude Code, Claude Cowork, Cursor and Codex is routed through an internal proxy. "
        "Automatic backend access is expected to go live by *November 30, 2026* (Mac and Windows). "
        "If it is not working or not yet enabled, follow these steps:\n\n"
        "*Step 1: Request access*\n"
        "Email pratiti.basu@lenskart.com and ravi.verma1@lenskart.com\n"
        "Subject: `Access Request for Valar App / AI Tools Proxy`\n\n"
        "*Step 2: Mac Terminal setup (zsh / bash)*\n"
        "```curl -fsSL https://raw.githubusercontent.com/valarhq/valar-code-cli/main/install.sh | sh\n"
        "valar proxy enable\n" + cmd_text + "```\n"
        "*Step 3: Windows PowerShell setup*\n"
        "```irm https://raw.githubusercontent.com/valarhq/valar-code-cli/main/install.ps1 | iex\n"
        "valar proxy enable\n" + cmd_text + "```\n"
        "*Next steps:* quit your terminal and the application, then start a new session on " + name + ".\n"
        "Limits are assigned as per org policy. For an extension, email pratiti.basu@lenskart.com and get approval from ramneekk@valyoo.in or vikram.gaur@lenskart.com.\n"
        "<" + DOC + "|Full document>"
    )

def menu():
    btns = []
    for k, v in TOOLS.items():
        btns.append({"type": "button", "text": {"type": "plain_text", "text": v[0]},
                     "action_id": "ga_" + k, "value": k})
    return [{"type": "section", "text": {"type": "mrkdwn", "text": "*Which access do you need?*"}},
            {"type": "actions", "elements": btns}]

def _handle(ack, command, respond):
    ack()
    t = command.get("text", "").strip().lower().replace(" ", "_").replace("-", "_")
    t = ALIASES.get(t, t)
    if t in TOOLS:
        return respond(steps(t))
    respond(blocks=menu(), text="Which access do you need?")

def register(app):
    @app.command("/get-ai-access")
    def get_ai_access(ack, command, respond):
        _handle(ack, command, respond)

    @app.command("/get-access")
    def get_access(ack, command, respond):
        _handle(ack, command, respond)

    @app.action(re.compile(r"ga_.+"))
    def pick(ack, body, respond):
        ack()
        respond(steps(body["actions"][0]["value"]), replace_original=False)