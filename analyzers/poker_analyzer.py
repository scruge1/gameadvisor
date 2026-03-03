"""
analyzers/poker_analyzer.py — Poker hand analysis via treys + Claude.

Strategy
--------
1. Receive GameState.state dict from the game_detector (hole cards, community cards,
   pot size, stack, position, players, stage).
2. Use `treys` to compute hand rank and Monte Carlo equity estimate.
3. Build a structured prompt that includes the equity data.
4. Ask Claude for a final fold/call/raise recommendation with EV reasoning.

Returns a result dict consumed by overlay.py.
"""

from __future__ import annotations

import json
import random
import re
from typing import Optional

import anthropic

from config import get_config

CLAUDE_MODEL = "claude-sonnet-4-20250514"

# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

_POKER_SYSTEM = """\
You are a GTO poker advisor. You will receive structured game state (hole cards,
community cards, pot, stack, position, number of players, stage) plus equity data
calculated by treys. Return ONLY valid JSON — no prose, no markdown fences:
{
  "action": "fold" | "call" | "raise",
  "sizing": "<string or null>",
  "reasoning": "<2-3 sentences: EV logic, equity, position considerations>",
  "equity": <number 0.0-1.0 as calculated>,
  "confidence": <number 0.0-1.0>
}
"sizing" examples: "2.5x", "pot", "half pot", "all-in", or null for fold/call.
Be concise. Focus on mathematical EV. Do not include any text outside the JSON object.\
"""


# ---------------------------------------------------------------------------
# Card conversion helpers
# ---------------------------------------------------------------------------

# Notation map: our detector uses "As", "Kh", "2d" etc.
# treys uses integers; its Card.new() accepts e.g. "As", "Kh"

def _parse_cards(card_strings: list[str]) -> list[int]:
    """Convert list of card strings to treys Card integers. Skip invalid."""
    from treys import Card
    result = []
    for s in card_strings:
        s = s.strip()
        if len(s) >= 2:
            try:
                result.append(Card.new(s))
            except Exception:
                pass
    return result


# ---------------------------------------------------------------------------
# Equity via Monte Carlo
# ---------------------------------------------------------------------------

def _estimate_equity(
    hole_cards: list[str],
    community_cards: list[str],
    num_players: int,
    simulations: int = 2000,
) -> float:
    """
    Monte Carlo equity estimate.  Returns win rate as a float 0–1.
    Falls back to 0.5 on any error.
    """
    try:
        from treys import Card, Deck, Evaluator
    except ImportError:
        return 0.5

    try:
        hero = _parse_cards(hole_cards)
        board = _parse_cards(community_cards)

        if len(hero) != 2:
            return 0.5

        evaluator = Evaluator()
        opponents = max(1, num_players - 1)

        # All known cards — exclude from deck
        known = set(hero + board)
        full_deck_strs = [
            r + s
            for r in "AKQJT98765432"
            for s in "shdc"
        ]

        def _card_int(cs: str) -> int:
            from treys import Card as C
            return C.new(cs)

        remaining = [_card_int(c) for c in full_deck_strs if _card_int(c) not in known]

        wins = 0
        for _ in range(simulations):
            random.shuffle(remaining)
            needed_board = 5 - len(board)
            sim_board = board + remaining[:needed_board]
            cursor = needed_board

            hero_score = evaluator.evaluate(sim_board, hero)
            won = True
            for _ in range(opponents):
                opp_hand = remaining[cursor: cursor + 2]
                cursor += 2
                if len(opp_hand) < 2:
                    break
                opp_score = evaluator.evaluate(sim_board, opp_hand)
                if opp_score <= hero_score:  # lower = better in treys
                    won = False
                    break
            if won:
                wins += 1

        return wins / simulations

    except Exception:
        return 0.5


# ---------------------------------------------------------------------------
# Hand strength label
# ---------------------------------------------------------------------------

def _hand_rank_label(hole_cards: list[str], community_cards: list[str]) -> str:
    """Return a human-readable hand rank string, or empty string on failure."""
    try:
        from treys import Card, Evaluator
        hero = _parse_cards(hole_cards)
        board = _parse_cards(community_cards)
        if len(hero) != 2 or len(board) < 3:
            return ""
        ev = Evaluator()
        rank = ev.evaluate(board, hero)
        return ev.class_to_string(ev.get_rank_class(rank))
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Claude recommendation
# ---------------------------------------------------------------------------

def _ask_claude(state_payload: dict) -> dict:
    cfg = get_config()
    client = anthropic.Anthropic(api_key=cfg.effective_api_key())

    user_msg = json.dumps(state_payload, indent=2)

    try:
        msg = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=400,
            system=_POKER_SYSTEM,
            messages=[{"role": "user", "content": user_msg}],
            timeout=float(cfg.api_timeout_seconds),
        )
    except anthropic.APITimeoutError:
        return {"error": "Analysis timeout — try again"}
    except anthropic.APIError as exc:
        return {"error": f"API error: {exc}"}

    text = msg.content[0].text.strip()
    # Strip accidental fences
    text = re.sub(r"^```[a-z]*\n?", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n?```$", "", text, flags=re.MULTILINE).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"error": "Could not parse Claude response", "raw": text[:300]}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def analyze(game_state_dict: dict, image_bytes: bytes) -> dict:
    """
    Analyze a poker hand.

    Parameters
    ----------
    game_state_dict : the `state` field from GameState
    image_bytes     : not used for poker (state already extracted by detector)

    Returns a result dict for overlay.py.
    """
    hole_cards: list[str] = game_state_dict.get("hole_cards") or []
    community_cards: list[str] = game_state_dict.get("community_cards") or []
    pot: Optional[float] = game_state_dict.get("pot")
    to_call: Optional[float] = game_state_dict.get("to_call")
    hero_stack: Optional[float] = game_state_dict.get("hero_stack")
    position: Optional[str] = game_state_dict.get("position")
    num_players: int = int(game_state_dict.get("num_players") or 2)
    stage: Optional[str] = game_state_dict.get("stage")

    if not hole_cards:
        return {
            "game": "poker",
            "error": "Could not detect hole cards in screenshot",
        }

    # Compute equity
    equity = _estimate_equity(hole_cards, community_cards, num_players)
    hand_label = _hand_rank_label(hole_cards, community_cards)

    # Build payload for Claude
    payload = {
        "hole_cards": hole_cards,
        "community_cards": community_cards,
        "stage": stage or "unknown",
        "pot": pot,
        "to_call": to_call,
        "hero_stack": hero_stack,
        "position": position,
        "num_players": num_players,
        "equity_estimate": round(equity, 3),
        "hand_rank": hand_label or None,
    }

    data = _ask_claude(payload)
    if "error" in data:
        return {"game": "poker", "error": data["error"]}

    action = data.get("action", "fold").lower()
    sizing = data.get("sizing")
    reasoning = data.get("reasoning", "")
    confidence = float(data.get("confidence", 0.6))

    # Build a concise recommendation string
    if action == "raise" and sizing:
        recommendation = f"RAISE  {sizing}"
    elif action == "call":
        recommendation = "CALL"
    else:
        recommendation = "FOLD"

    if hand_label:
        recommendation = f"{recommendation}  ({hand_label})"

    return {
        "game": "poker",
        "recommendation": recommendation,
        "reasoning": reasoning,
        "confidence": confidence,
        "equity": equity,
        "action": action,
        "sizing": sizing,
        "hand_label": hand_label,
    }


# ---------------------------------------------------------------------------
# CLI test (uses synthetic state — no real screenshot needed)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    sample_state = {
        "hole_cards": ["As", "Kh"],
        "community_cards": ["Ac", "7d", "2s"],
        "pot": 120,
        "to_call": 40,
        "hero_stack": 800,
        "position": "BTN",
        "num_players": 4,
        "stage": "flop",
    }

    result = analyze(sample_state, b"")
    print(json.dumps(result, indent=2))
