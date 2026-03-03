"""
main.py — Entry point for GameAdvisor.

Responsibilities
----------------
- Validate config / API key on startup
- On first run (no capture_region), launch the region selector
- Register the global hotkey (default F9) via `keyboard` library
- On hotkey press: run the capture → detect → analyze pipeline in a QThread
  so the UI never freezes
- Show results (or errors) in the always-on-top overlay
"""

from __future__ import annotations

import sys
import traceback
from typing import Optional

import keyboard
from PyQt6.QtCore import QObject, QRunnable, QThread, QThreadPool, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication, QMessageBox

from capture import capture_screen, run_region_selector
from config import get_config, reload_config
from game_detector import GameState, detect_game
from overlay import GameOverlay


# ---------------------------------------------------------------------------
# Worker — runs the full pipeline off the main thread
# ---------------------------------------------------------------------------

class _PipelineSignals(QObject):
    result = pyqtSignal(dict)
    error = pyqtSignal(str)


class _PipelineWorker(QRunnable):
    """
    Captures screen → detects game → runs the appropriate analyzer.
    Emits `signals.result` or `signals.error` on completion.
    """

    def __init__(self) -> None:
        super().__init__()
        self.signals = _PipelineSignals()

    @pyqtSlot()
    def run(self) -> None:
        try:
            cfg = get_config()

            # 1. Capture
            image_bytes = capture_screen()

            # 2. Detect
            game_state: GameState = detect_game(image_bytes)

            if game_state.error:
                self.signals.error.emit(game_state.error)
                return

            # 3. Route to analyzer
            result = _run_analyzer(game_state, image_bytes)

            if result.get("error"):
                self.signals.error.emit(result["error"])
            else:
                self.signals.result.emit(result)

        except Exception as exc:
            tb = traceback.format_exc()
            print(f"[pipeline] Unhandled error:\n{tb}")
            self.signals.error.emit(f"Unexpected error: {exc}")


def _run_analyzer(game_state: GameState, image_bytes: bytes) -> dict:
    """Dispatch to the correct analyzer module."""
    if game_state.game == "chess":
        from analyzers.chess_analyzer import analyze
    elif game_state.game == "poker":
        from analyzers.poker_analyzer import analyze
    else:
        from analyzers.generic_analyzer import analyze

    return analyze(game_state.state, image_bytes)


# ---------------------------------------------------------------------------
# Hotkey bridge
# ---------------------------------------------------------------------------

class HotkeyBridge(QObject):
    """
    The `keyboard` library fires callbacks on its own thread.
    This bridge re-emits as a Qt signal so we stay thread-safe.
    """
    triggered = pyqtSignal()


# ---------------------------------------------------------------------------
# Application controller
# ---------------------------------------------------------------------------

class GameAdvisor(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self._app = app
        self._pool = QThreadPool.globalInstance()
        self._pool.setMaxThreadCount(1)   # serialise analysis requests
        self._active = False              # prevent overlapping analyses

        self._cfg = get_config()
        self._overlay = GameOverlay()
        self._overlay.show()

        self._bridge = HotkeyBridge()
        self._bridge.triggered.connect(self._on_hotkey)

    def setup_hotkey(self) -> None:
        hotkey = self._cfg.hotkey
        try:
            keyboard.add_hotkey(hotkey, self._bridge.triggered.emit, suppress=False)
            print(f"[main] Hotkey registered: {hotkey}")
        except Exception as exc:
            _warn(
                f"Could not register hotkey '{hotkey}'.\n\n{exc}\n\n"
                "You may need to run as Administrator on Windows for global hotkeys."
            )

    def run_first_time_setup(self) -> bool:
        """If no capture region is saved, ask the user to draw one. Returns False to abort."""
        if self._cfg.capture_region is None:
            reply = QMessageBox.question(
                None,
                "GameAdvisor — First Run",
                "No capture region saved.\n\n"
                "Click OK to draw a capture region on screen,\n"
                "or Cancel to use full-screen capture.",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Ok:
                region = run_region_selector()
                if region:
                    self._cfg.capture_region = region
                    self._cfg.save()
                    print(f"[main] Region saved: {region}")
                    reload_config()
        return True

    @pyqtSlot()
    def _on_hotkey(self) -> None:
        if self._active:
            print("[main] Analysis already in progress — skipping.")
            return

        self._active = True
        self._overlay.show_loading()

        worker = _PipelineWorker()
        worker.signals.result.connect(self._on_result)
        worker.signals.error.connect(self._on_error)
        self._pool.start(worker)

    @pyqtSlot(dict)
    def _on_result(self, result: dict) -> None:
        self._active = False
        self._overlay.show_result(result)
        game = result.get("game", "?")
        rec = result.get("recommendation", "—")
        print(f"[main] Result: game={game}  rec={rec}")

    @pyqtSlot(str)
    def _on_error(self, message: str) -> None:
        self._active = False
        self._overlay.show_error(message)
        print(f"[main] Error: {message}")


# ---------------------------------------------------------------------------
# Startup helpers
# ---------------------------------------------------------------------------

def _check_api_key() -> bool:
    cfg = get_config()
    if not cfg.effective_api_key():
        QMessageBox.critical(
            None,
            "GameAdvisor — Missing API Key",
            "ANTHROPIC_API_KEY is not set.\n\n"
            "Add it to config.json  or  set the environment variable:\n"
            "  ANTHROPIC_API_KEY=sk-ant-...\n\n"
            "The application will exit.",
        )
        return False
    return True


def _warn(message: str) -> None:
    print(f"[warning] {message}")
    QMessageBox.warning(None, "GameAdvisor — Warning", message)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)   # overlay close != app quit

    # Validate API key before going further
    if not _check_api_key():
        return 1

    advisor = GameAdvisor(app)

    # First-run region setup (blocking dialog, must happen before exec)
    if not advisor.run_first_time_setup():
        return 0

    advisor.setup_hotkey()

    cfg = get_config()
    print(
        f"[main] GameAdvisor running.\n"
        f"       Hotkey  : {cfg.hotkey}\n"
        f"       Region  : {cfg.capture_region or 'full screen'}\n"
        f"       Stockfish: {cfg.stockfish_path}\n"
        f"Press Ctrl+C in this terminal to quit."
    )

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
