# GameAdvisor — Claude Code Project Context

## What this project is
GameAdvisor is a Windows desktop overlay that analyses a live game screenshot
(captured via hotkey) and displays move recommendations in a transparent,
always-on-top PyQt6 window. It supports Chess (Stockfish + Claude Vision),
Poker (treys equity + Claude), and unknown games (direct Claude advice).

## Architecture at a glance
```
F9 keypress
  → capture.py       mss capture + Pillow JPEG preprocessing
  → game_detector.py Claude Vision → { game, state } JSON
  → analyzers/       game-specific analysis
      chess_analyzer.py   FEN → Stockfish (depth 15) → top 3 moves
      poker_analyzer.py   treys Monte Carlo equity → Claude EV advice
      generic_analyzer.py Claude Vision strategic advice
  → overlay.py       PyQt6 transparent widget, never steals focus
```

## Key files
| File | Purpose |
|---|---|
| `main.py` | Entry point, QApplication, hotkey wiring, QThreadPool pipeline |
| `config.py` | Typed Config dataclass, config.json load/save, env var fallback |
| `capture.py` | mss screen grab, Pillow resize (≤1920px), JPEG at 85% quality |
| `game_detector.py` | Single Claude Vision call → GameState dataclass |
| `overlay.py` | GameOverlay QWidget — draggable, minimisable, focus-safe |
| `analyzers/chess_analyzer.py` | Stockfish + Claude fallback |
| `analyzers/poker_analyzer.py` | treys + Claude |
| `analyzers/generic_analyzer.py` | Claude Vision direct advice |

## Claude model
All API calls use `claude-sonnet-4-20250514`.

## Config
`config.json` is created automatically on first run.
API key: set `ANTHROPIC_API_KEY` in environment, or add to `config.json`.
Stockfish path is configurable; if binary is absent the chess analyzer
falls back to Claude-only analysis and shows a warning in the overlay.

## Running in isolation (for testing individual modules)
```
python config.py                         # print loaded config
python capture.py                        # capture full screen → test_capture.jpg
python capture.py --select               # interactive region selector
python game_detector.py test_capture.jpg # detect game in a saved screenshot
python analyzers/chess_analyzer.py screenshot.jpg
python analyzers/poker_analyzer.py       # synthetic hand test
python analyzers/generic_analyzer.py screenshot.jpg
python overlay.py                        # standalone overlay demo with mock data
```

## Extending
- Add a new game: create `analyzers/<game>_analyzer.py` with an `analyze(state, image_bytes)` function
  returning the standard result dict, then add a branch in `main.py:_run_analyzer()`.
- Change Claude prompts: prompts are module-level constants named `_*_SYSTEM` in each file.
- Change hotkey: edit `config.json` → `hotkey`.

## Windows-specific notes
- The `keyboard` library requires Administrator privileges for global hotkeys.
- Run `main.py` as Admin if F9 does not trigger.
- Stockfish must be downloaded separately (see README.md).
