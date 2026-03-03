"""
game_detector.py — Send screenshot to Claude Vision and identify the game.

Returns a GameState dataclass with the detected game type and extracted state.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import anthropic

from config import get_config

CLAUDE_MODEL = "claude-sonnet-4-20250514"

SYSTEM_PROMPT = """\
You are a game identification assistant. Your sole job is to analyze a screenshot
and return a JSON object identifying the game type and extracting the raw game state.

Rules:
- Respond ONLY with valid JSON. No prose, no markdown, no code fences.
- "game" must be exactly one of: "chess", "poker", "unknown"
- If you cannot confidently identify a supported game, use "unknown"
- Extract as much structured state as you can see; leave fields null if not visible

Schema:
{
  "game": "chess" | "poker" | "unknown",
  "confidence": 0.0-1.0,
  "state": { ...game-specific fields below... },
  "raw_description": "one sentence describing what you see"
}

For chess, "state" should include:
  { "fen": "<string or null>", "active_color": "w" | "b" | null, "board_orientation": "white_bottom" | "black_bottom" | null }

For poker, "state" should include:
  { "hole_cards": ["As", "Kd"] or null, "community_cards": ["2h", "7c", "Js"] or null,
    "pot": <number or null>, "to_call": <number or null>,
    "hero_stack": <number or null>, "position": "<string or null>",
    "num_players": <number or null>, "stage": "preflop" | "flop" | "turn" | "river" | null }

For unknown, "state" should be: {}

Card notation: use rank (A K Q J T 9-2) + suit (s h d c), e.g. "As", "Kh", "2d".\
"""

USER_PROMPT = "Identify the game in this screenshot and extract the game state."


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class GameState:
    game: str                          # "chess" | "poker" | "unknown"
    confidence: float = 0.0
    state: dict = field(default_factory=dict)
    raw_description: str = ""
    error: Optional[str] = None        # set when detection itself failed


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

def detect_game(image_bytes: bytes) -> GameState:
    """
    Send image_bytes (JPEG) to Claude Vision and return a GameState.

    Raises nothing — errors are captured in GameState.error.
    """
    cfg = get_config()
    api_key = cfg.effective_api_key()
    if not api_key:
        return GameState(game="unknown", error="ANTHROPIC_API_KEY not set")

    client = anthropic.Anthropic(api_key=api_key)

    b64 = base64.standard_b64encode(image_bytes).decode()

    try:
        message = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=512,
            system=SYSTEM_PROMPT,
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
                        {"type": "text", "text": USER_PROMPT},
                    ],
                }
            ],
            timeout=float(cfg.api_timeout_seconds),
        )
    except anthropic.APITimeoutError:
        return GameState(game="unknown", error="Analysis timeout — try again")
    except anthropic.APIError as exc:
        return GameState(game="unknown", error=f"API error: {exc}")

    raw_text = message.content[0].text.strip()
    return _parse_response(raw_text)


def _parse_response(text: str) -> GameState:
    """Parse JSON from Claude's response robustly."""
    # Strip any accidental markdown code fences
    cleaned = re.sub(r"^```[a-z]*\n?", "", text, flags=re.MULTILINE)
    cleaned = re.sub(r"\n?```$", "", cleaned, flags=re.MULTILINE).strip()

    try:
        data: dict[str, Any] = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return GameState(
            game="unknown",
            error=f"Could not parse Claude response: {exc}",
            raw_description=text[:200],
        )

    game = str(data.get("game", "unknown")).lower()
    if game not in ("chess", "poker", "unknown"):
        game = "unknown"

    return GameState(
        game=game,
        confidence=float(data.get("confidence", 0.0)),
        state=data.get("state") or {},
        raw_description=str(data.get("raw_description", "")),
    )


# ---------------------------------------------------------------------------
# CLI test — pass a JPEG file path as argument
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python game_detector.py <path/to/screenshot.jpg>")
        sys.exit(1)

    with open(sys.argv[1], "rb") as f:
        img_bytes = f.read()

    result = detect_game(img_bytes)
    print(f"Game    : {result.game}")
    print(f"Confidence: {result.confidence:.0%}")
    print(f"Description: {result.raw_description}")
    if result.error:
        print(f"Error   : {result.error}")
    else:
        print(f"State   : {json.dumps(result.state, indent=2)}")
