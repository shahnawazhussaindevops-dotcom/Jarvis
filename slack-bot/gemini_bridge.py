"""
Gemini adapter for the Jarvis Slack agent.

The agent loop works in one message format (text, tool use, tool result). This module converts that format to
Gemini's generateContent format and converts Gemini's answer back, so the loop itself does not change.
Standard library only, so it adds no dependency to the bot.
"""

import json
import urllib.error
import urllib.request

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
REQUEST_TIMEOUT_SECONDS = 30


def tools_to_gemini(tool_specs):
    """Converts the agent's tool specs to Gemini function declarations."""
    declarations = []
    for spec in tool_specs or []:
        tool = spec.get("toolSpec", spec)
        schema = (tool.get("inputSchema") or {}).get("json") or {"type": "object", "properties": {}}
        declarations.append({
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": schema,
        })
    return [{"functionDeclarations": declarations}] if declarations else []


def messages_to_gemini(messages):
    """Converts agent messages (text, toolUse, toolResult blocks) to Gemini contents."""
    names = {}
    contents = []
    for message in messages:
        role = "model" if message.get("role") == "assistant" else "user"
        parts = []
        for block in message.get("content", []):
            if block.get("text"):
                parts.append({"text": block["text"]})
            elif "toolUse" in block:
                call = block["toolUse"]
                names[call["toolUseId"]] = call["name"]
                parts.append({"functionCall": {"name": call["name"], "args": call.get("input") or {}}})
            elif "toolResult" in block:
                result = block["toolResult"]
                content = result.get("content") or []
                json_parts = [item["json"] for item in content if "json" in item]
                if json_parts:
                    payload = {"result": json_parts[0]}
                else:
                    text = " ".join(item.get("text", "") for item in content).strip()
                    payload = {"error": text} if result.get("status") == "error" else {"result": text}
                parts.append({"functionResponse": {"name": names.get(result.get("toolUseId"), "tool"), "response": payload}})
        if parts:
            contents.append({"role": role, "parts": parts})
    return contents


def _to_agent_shape(data):
    """Converts a Gemini response to the agent's message shape, with a stop reason."""
    candidates = data.get("candidates") or []
    if not candidates:
        feedback = json.dumps(data.get("promptFeedback") or {})[:200]
        raise RuntimeError(f"Gemini returned no candidates ({feedback})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    content = []
    has_call = False
    for index, part in enumerate(parts):
        if part.get("text"):
            content.append({"text": part["text"]})
        elif part.get("functionCall"):
            call = part["functionCall"]
            has_call = True
            content.append({
                "toolUse": {
                    "toolUseId": f"call_{index}_{call.get('name', '')}",
                    "name": call.get("name", ""),
                    "input": call.get("args") or {},
                }
            })
    if not content:
        content.append({"text": ""})
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": "tool_use" if has_call else "end_turn",
    }


def default_post(url, body, headers):
    """POST JSON with the standard library. Raises RuntimeError with a short, safe message on failure."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"Gemini HTTP {err.code}: {detail}") from None


def converse(system, messages, tool_specs, model, api_key, post=default_post, use_tools=True, max_tokens=1200):
    """One model call in the agent's shape. Raises RuntimeError when no key is set or the call fails."""
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set on this function")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": messages_to_gemini(messages),
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
    }
    if use_tools and tool_specs:
        body["tools"] = tools_to_gemini(tool_specs)
    data = post(GEMINI_URL.format(model=model), body, {"x-goog-api-key": api_key})
    return _to_agent_shape(data)
