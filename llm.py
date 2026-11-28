"""One-line LLM assessment per new program, via the Sprites gateway.

Written 2026-11-28 for Hacksgiving 2026. Stdlib only.

How it works on a Sprite
------------------------
The Sprites OpenRouter connector is *managed*: no key of our own. The agent
calls the gateway, which injects the connector credential:

    SPRITES_GATEWAY_URL=https://api.sprites.dev/v1/gateway/openrouter/<connection_id>
    SPRITES_MODEL=openrouter/free            # or any cheap model id

    POST {SPRITES_GATEWAY_URL}/chat/completions
    {"model": "<SPRITES_MODEL>", "messages": [...], "max_tokens": 120}

The gateway path is OpenAI-compatible (OpenRouter speaks the OpenAI chat
shape). The Sprite never holds a token; the credential lives encrypted in
the Fly.io org. No key is ever read from code, files, or chat.

How it works locally (no Sprite, no key)
----------------------------------------
If SPRITES_GATEWAY_URL is unset, the agent uses a rule-based one-liner
built from the gate result — so the service runs and is fully testable
without any credential. The LLM never decides the score: the gate in
scoring.py is always rule-based; the LLM only writes the plain-English
one-liner that goes on the digest card.
"""

import json
import os
import urllib.error
import urllib.request

GATEWAY_URL = os.environ.get("SPRITES_GATEWAY_URL", "").rstrip("/")
MODEL = os.environ.get("SPRITES_MODEL", "openrouter/free")
TIMEOUT = 20

SYSTEM_PROMPT = (
    "You are a terse bug-bounty scout. Given one new bounty program and its "
    "rule-based gate score, write exactly ONE plain-English sentence (max 25 "
    "words) saying whether a hunter should look at it and why. No hype, no "
    "exclamation marks, no markdown, no second sentence."
)


def _rule_oneliner(program, result):
    name = program.get("name") or program.get("slug") or "program"
    platform = program.get("platform") or "?"
    if result["verdict"] == "GO":
        return (f"{name} ({platform}) scores {result['score']}/10 — "
                f"{result['reason']}.")
    return (f"{name} ({platform}) is a pass: {result['reason']}.")


def assess(program, result):
    """Return a one-line assessment. LLM via gateway when configured,
    rule-based fallback otherwise (and on any gateway error)."""
    fallback = _rule_oneliner(program, result)
    if not GATEWAY_URL:
        return fallback, "rule-based (no gateway configured)"
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({
                "program": program.get("name"),
                "platform": program.get("platform"),
                "max_reward_usd": program.get("max_reward_usd"),
                "reward_asset": program.get("reward_asset"),
                "tvl_usd": program.get("tvl_usd"),
                "score": result["score"],
                "verdict": result["verdict"],
                "reason": result["reason"],
                "flags": result["flags"],
            })},
        ],
        "max_tokens": 120,
        "temperature": 0.2,
    }).encode("utf-8")
    try:
        req = urllib.request.Request(
            GATEWAY_URL + "/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = (data["choices"][0]["message"]["content"] or "").strip()
        text = " ".join(text.split())[:280]
        if not text:
            return fallback, "rule-based (gateway returned empty text)"
        return text, f"llm:{MODEL}"
    except Exception as exc:  # noqa: BLE001 — LLM failure never breaks a run
        return fallback, f"rule-based (gateway error: {type(exc).__name__})"
