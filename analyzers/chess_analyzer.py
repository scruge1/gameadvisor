"""
analyzers/chess_analyzer.py — Chess position analysis.

Strategy
--------
1. Receive GameState from game_detector (may already contain a FEN in state.fen).
2. If FEN is missing, ask Claude Vision to extract it from the screenshot.
3. Feed FEN into Stockfish (via the `stockfish` library) → top 3 moves + centipawn scores.
4. If Stockfish binary not found → fall back to pure Claude analysis with a warning.

Returns a result dict consumed by overlay.py.
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Optional

import anthropic

from config import get_config

CLAUDE_MODEL = "claude-sonnet-4-20250514"

# ---------------------------------------------------------------------------
# System prompts
# ---------------------------------------------------------------------------

_FEN_EXTRACTION_SYSTEM = """\
You are a chess position extractor. Analyze the screenshot and return ONLY a valid
FEN string representing the board position you see. Include the active color field
if determinable (e.g., append " w - - 0 1" or " b - - 0 1" for the full FEN).
Do not explain. Output only the FEN string, nothing else.
If the board is not visible or you cannot determine the position, output the single
word: UNKNOWN\
"""

_CLAUDE_ONLY_SYSTEM = """\
You are a chess coach analyzing a position from a screenshot. The user wants a move
recommendation. Respond with JSON only — no prose, no markdown fences:
{
  "moves": [
    { "move": "<SAN>", "reasoning": "<brief tactical/strategic explanation>", "score_label": "Best" },
    { "move": "<SAN>", "reasoning": "...", "score_label": "Good" },
    { "move": "<SAN>", "reasoning": "...", "score_label": "Acceptable" }
  ],
  "active_color": "white" | "black",
  "position_summary": "<one sentence summary of the position>"
}
Provide exactly 3 moves ordered best to acceptable. Use standard algebraic notation.\
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_client() -> anthropic.Anthropic:
    cfg = get_config()
    return anthropic.Anthropic(api_key=cfg.effective_api_key())


def _b64(image_bytes: bytes) -> str:
    return base64.standard_b64encode(image_bytes).decode()


def _strip_fences(text: str) -> str:
    text = re.sub(r"^```[a-z]*\n?", "", text, flags=re.MULTILINE)
    return re.sub(r"\n?```$", "", text, flags=re.MULTILINE).strip()


# ---------------------------------------------------------------------------
# FEN extraction (only called when game_detector didn't return a FEN)
# ---------------------------------------------------------------------------

def _extract_fen(image_bytes: bytes) -> Optional[str]:
    """Ask Claude to extract a FEN from the screenshot.  Returns None on failure."""
    cfg = get_config()
    client = _get_client()
    try:
        msg = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=128,
            system=_FEN_EXTRACTION_SYSTEM,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": _b64(image_bytes),
                            },
                        },
                        {"type": "text", "text": "Extract the FEN from this chess position."},
                    ],
                }
            ],
            timeout=float(cfg.api_timeout_seconds),
        )
    except anthropic.APIError:
        return None

    fen = msg.content[0].text.strip()
    if fen.upper() == "UNKNOWN" or not fen:
        return None
    return fen


# ---------------------------------------------------------------------------
# Stockfish analysis
# ---------------------------------------------------------------------------

def _analyze_with_stockfish(fen: str) -> list[dict]:
    """
    Return top-3 moves as list of dicts: {move, score, score_label, reasoning}.
    Raises FileNotFoundError if Stockfish binary not found.
    """
    from stockfish import Stockfish, StockfishException  # local import — optional dep

    cfg = get_config()
    sf_path = cfg.stockfish_path

    if not os.path.isfile(sf_path):
        raise FileNotFoundError(f"Stockfish not found at: {sf_path}")

    sf = Stockfish(path=sf_path, depth=15, parameters={"Threads": 2, "Hash": 128})

    try:
        if not sf.is_fen_valid(fen):
            raise ValueError(f"Invalid FEN: {fen}")
        sf.set_fen_position(fen)
        top_moves = sf.get_top_moves(3)
    except StockfishException as exc:
        raise RuntimeError(f"Stockfish error: {exc}") from exc

    results = []
    labels = ["Best", "Good", "Acceptable"]
    for i, move_info in enumerate(top_moves[:3]):
        uci = move_info.get("Move", "")
        centipawn = move_info.get("Centipawn")
        mate = move_info.get("Mate")

        if mate is not None:
            score_str = f"Mate in {abs(mate)}"
            score_val = 10000 if mate > 0 else -10000
        else:
            score_val = centipawn if centipawn is not None else 0
            score_str = f"{score_val:+d} cp"

        results.append({
            "move": _uci_to_san(sf, fen, uci),
            "uci": uci,
            "score": score_val,
            "score_label": f"{labels[i]}  ({score_str})",
            "reasoning": _stockfish_reasoning(score_val, mate, i),
        })

    return results


def _uci_to_san(sf, fen: str, uci: str) -> str:
    """Convert UCI move string to SAN using python-chess if available, else return UCI."""
    try:
        import chess
        board = chess.Board(fen)
        move = chess.Move.from_uci(uci)
        return board.san(move)
    except Exception:
        return uci


def _stockfish_reasoning(cp: int, mate: Optional[int], rank: int) -> str:
    if mate is not None:
        return f"Forced mate in {abs(mate)} — {'winning' if mate > 0 else 'opponent mates'}."
    if rank == 0:
        return "Engine's top choice — maximises position advantage."
    if cp > 200:
        return "Maintains significant winning advantage."
    if cp > 50:
        return "Slight edge — solid positional choice."
    if cp >= -50:
        return "Approximately equal — stable continuation."
    return "Concedes some advantage but avoids worse lines."


# ---------------------------------------------------------------------------
# Claude-only fallback
# ---------------------------------------------------------------------------

def _analyze_with_claude(image_bytes: bytes) -> dict:
    cfg = get_config()
    client = _get_client()
    try:
        msg = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=512,
            system=_CLAUDE_ONLY_SYSTEM,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": _b64(image_bytes),
                            },
                        },
                        {"type": "text", "text": "What are the best 3 moves in this position?"},
                    ],
                }
            ],
            timeout=float(cfg.api_timeout_seconds),
        )
    except anthropic.APITimeoutError:
        return {"error": "Analysis timeout — try again"}
    except anthropic.APIError as exc:
        return {"error": f"API error: {exc}"}

    text = _strip_fences(msg.content[0].text.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"error": "Could not parse Claude response", "raw": text[:300]}

    return data


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def analyze(game_state_dict: dict, image_bytes: bytes) -> dict:
    """
    Analyze a chess position.

    Parameters
    ----------
    game_state_dict : the `state` field from GameState (may contain "fen", "active_color")
    image_bytes     : preprocessed JPEG bytes for Claude Vision fallbacks

    Returns a result dict for overlay.py with keys:
      game, moves, recommendation, reasoning, confidence, active_color, warning (optional)
    """
    fen: Optional[str] = game_state_dict.get("fen")
    active_color: str = game_state_dict.get("active_color") or "?"

    # Step 1: Try Stockfish path
    cfg = get_config()
    sf_available = os.path.isfile(cfg.stockfish_path)

    if sf_available:
        # Ensure we have a FEN
        if not fen:
            fen = _extract_fen(image_bytes)

        if fen:
            try:
                moves = _analyze_with_stockfish(fen)
                color_name = "White" if active_color == "w" else "Black" if active_color == "b" else "?"
                return {
                    "game": "chess",
                    "moves": moves,
                    "recommendation": moves[0]["move"] if moves else "—",
                    "reasoning": f"Stockfish depth-15 analysis. Active: {color_name}",
                    "confidence": 0.95,
                    "active_color": active_color,
                    "fen": fen,
                }
            except (FileNotFoundError, RuntimeError, ValueError) as exc:
                # Fall through to Claude-only with warning
                warning = f"Stockfish error ({exc}) — using Claude analysis."
        else:
            warning = "Could not extract FEN — using Claude analysis."
    else:
        warning = (
            f"Stockfish not found at '{cfg.stockfish_path}'. "
            "See README for install instructions. Using Claude analysis."
        )

    # Step 2: Claude-only fallback
    data = _analyze_with_claude(image_bytes)
    if "error" in data:
        return {"game": "chess", "error": data["error"]}

    moves = data.get("moves", [])
    summary = data.get("position_summary", "")
    active = data.get("active_color", active_color)

    return {
        "game": "chess",
        "moves": moves,
        "recommendation": moves[0]["move"] if moves else "—",
        "reasoning": summary,
        "confidence": 0.70,
        "active_color": active,
        "warning": warning,
    }


# ---------------------------------------------------------------------------
# CLI test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python chess_analyzer.py <screenshot.jpg>")
        sys.exit(1)

    with open(sys.argv[1], "rb") as f:
        img = f.read()

    # Simulate detector already providing a FEN (use empty dict to force extraction)
    res = analyze({}, img)
    print(json.dumps(res, indent=2))
