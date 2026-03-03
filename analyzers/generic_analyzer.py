"""
analyzers/generic_analyzer.py — Fallback analyzer for unrecognised games.

Sends the screenshot directly to Claude Vision and asks for strategic advice.
Returns a result dict consumed by overlay.py.
"""

from __future__ import annotations

import base64
import json
import re

import anthropic

from config import get_config

CLAUDE_MODEL = "claude-sonnet-4-20250514"

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

_GENERIC_SYSTEM = """\
You are a real-time game strategy assistant. The user has taken a screenshot of
a game you should analyze and provide the best next action. Respond with JSON only —
no prose, no markdown fences:
{
  "game_title": "<string or null>",
  "situation_summary": "<1-2 sentences describing what you see>",
  "recommendation": "<the specific recommended action>",
  "reasoning": "<2-3 sentences of strategic explanation>",
  "confidence": <number 0.0-1.0>
}
Be specific and actionable. If you recognise the game, name it in game_title.\
"""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def analyze(game_state_dict: dict, image_bytes: bytes) -> dict:
    """
    Generic game analysis via Claude Vision.

    Parameters
    ----------
    game_state_dict : the `state` field from GameState (usually empty for unknown)
    image_bytes     : preprocessed JPEG bytes

    Returns a result dict for overlay.py.
    """
    cfg = get_config()
    api_key = cfg.effective_api_key()
    if not api_key:
        return {"game": "unknown", "error": "ANTHROPIC_API_KEY not set"}

    client = anthropic.Anthropic(api_key=api_key)
    b64 = base64.standard_b64encode(image_bytes).decode()

    # Include any raw description already extracted by the detector
    raw_desc = game_state_dict.get("raw_description", "")
    user_text = "Analyze this game screenshot and recommend the best action."
    if raw_desc:
        user_text += f"\n\nContext from prior analysis: {raw_desc}"

    try:
        msg = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=512,
            system=_GENERIC_SYSTEM,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": user_text},
                    ],
                }
            ],
            timeout=float(cfg.api_timeout_seconds),
        )
    except anthropic.APITimeoutError:
        return {"game": "unknown", "error": "Analysis timeout — try again"}
    except anthropic.APIError as exc:
        return {"game": "unknown", "error": f"API error: {exc}"}

    text = msg.content[0].text.strip()
    text = re.sub(r"^```[a-z]*\n?", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n?```$", "", text, flags=re.MULTILINE).strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Claude didn't return JSON — show the raw description as advice
        return {
            "game": "unknown",
            "recommendation": "See reasoning",
            "reasoning": text[:400],
            "confidence": 0.5,
        }

    game_title = data.get("game_title") or "Unknown Game"
    return {
        "game": game_title,
        "recommendation": data.get("recommendation", "No recommendation"),
        "reasoning": data.get("reasoning", data.get("situation_summary", "")),
        "confidence": float(data.get("confidence", 0.5)),
        "situation_summary": data.get("situation_summary", ""),
    }


# ---------------------------------------------------------------------------
# CLI test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python generic_analyzer.py <screenshot.jpg>")
        sys.exit(1)

    with open(sys.argv[1], "rb") as f:
        img = f.read()

    result = analyze({}, img)
    print(json.dumps(result, indent=2))
