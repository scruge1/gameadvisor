"""
capture.py — Screen capture via mss + Pillow preprocessing.

Public API
----------
capture_screen() -> bytes          # JPEG bytes ready for Claude Vision
run_region_selector() -> CaptureRegion  # blocks until user draws a region
"""

from __future__ import annotations

import io
from typing import Optional

import mss
import mss.tools
from PIL import Image

from config import CaptureRegion, get_config

# Maximum width sent to Claude — keeps token cost low
MAX_WIDTH = 1920
JPEG_QUALITY = 85


# ---------------------------------------------------------------------------
# Core capture
# ---------------------------------------------------------------------------

def capture_screen(region: Optional[CaptureRegion] = None) -> bytes:
    """
    Capture the screen (or a sub-region) and return preprocessed JPEG bytes.

    Parameters
    ----------
    region:
        If None, falls back to the region stored in config, then full primary
        monitor if still None.

    Returns
    -------
    JPEG bytes suitable for encoding as base64 and sending to Claude Vision.
    """
    cfg = get_config()
    active_region = region or cfg.capture_region

    with mss.mss() as sct:
        if active_region:
            monitor = {
                "left": active_region.x,
                "top": active_region.y,
                "width": active_region.width,
                "height": active_region.height,
            }
        else:
            # Primary monitor (index 1; index 0 is the virtual full-desktop)
            monitor = sct.monitors[1]

        raw = sct.grab(monitor)
        # mss returns BGRA; Pillow needs RGBA or RGB
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    return _preprocess(img)


def _preprocess(img: Image.Image) -> bytes:
    """Resize if wider than MAX_WIDTH, then encode to JPEG."""
    if img.width > MAX_WIDTH:
        ratio = MAX_WIDTH / img.width
        new_size = (MAX_WIDTH, int(img.height * ratio))
        img = img.resize(new_size, Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Region selector (PyQt6 drag-to-select overlay)
# ---------------------------------------------------------------------------

def run_region_selector() -> Optional[CaptureRegion]:
    """
    Show a full-screen transparent overlay; user click-drags to define the
    capture region.  Returns a CaptureRegion or None if cancelled (Esc).

    Must be called from the main thread with a QApplication already running,
    or this function creates a temporary one.
    """
    # Import here to avoid circular import and keep capture.py usable
    # in headless / CLI tests without PyQt6 installed.
    try:
        from PyQt6.QtCore import QPoint, QRect, Qt
        from PyQt6.QtGui import QColor, QPainter, QPen
        from PyQt6.QtWidgets import QApplication, QWidget
    except ImportError:
        print("[capture] PyQt6 not available — cannot run region selector.")
        return None

    import sys

    _app = QApplication.instance() or QApplication(sys.argv)

    result: list[Optional[CaptureRegion]] = [None]  # mutable container for closure

    class RegionSelector(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self._start: Optional[QPoint] = None
            self._end: Optional[QPoint] = None
            self._drawing = False

            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setWindowOpacity(0.3)
            self.setCursor(Qt.CursorShape.CrossCursor)
            # Span all monitors via the virtual desktop geometry
            screen = QApplication.primaryScreen()
            if screen:
                self.setGeometry(screen.virtualGeometry())
            self.showFullScreen()

        def keyPressEvent(self, event):  # type: ignore[override]
            if event.key() == Qt.Key.Key_Escape:
                result[0] = None
                self.close()

        def mousePressEvent(self, event):  # type: ignore[override]
            if event.button() == Qt.MouseButton.LeftButton:
                self._start = event.pos()
                self._drawing = True

        def mouseMoveEvent(self, event):  # type: ignore[override]
            if self._drawing:
                self._end = event.pos()
                self.update()

        def mouseReleaseEvent(self, event):  # type: ignore[override]
            if event.button() == Qt.MouseButton.LeftButton and self._start:
                self._end = event.pos()
                self._drawing = False
                rect = QRect(self._start, self._end).normalized()
                if rect.width() > 10 and rect.height() > 10:
                    # Map widget-local coords to screen global coords
                    global_origin = self.mapToGlobal(rect.topLeft())
                    result[0] = CaptureRegion(
                        x=global_origin.x(),
                        y=global_origin.y(),
                        width=rect.width(),
                        height=rect.height(),
                    )
                self.close()

        def paintEvent(self, event):  # type: ignore[override]
            if self._start and self._end:
                painter = QPainter(self)
                rect = QRect(self._start, self._end).normalized()
                # Dark overlay outside selection
                painter.fillRect(self.rect(), QColor(0, 0, 0, 100))
                # Clear the selected region
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
                painter.fillRect(rect, QColor(0, 0, 0, 255))
                painter.setCompositionMode(
                    QPainter.CompositionMode.CompositionMode_SourceOver
                )
                # Border
                pen = QPen(QColor(0, 200, 255), 2)
                painter.setPen(pen)
                painter.drawRect(rect)

    selector = RegionSelector()
    selector.show()
    _app.exec()  # blocks until selector closes

    return result[0]


# ---------------------------------------------------------------------------
# CLI test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    if "--select" in sys.argv:
        print("Draw a region on screen (Esc to cancel)...")
        region = run_region_selector()
        if region:
            print(f"Selected region: {region}")
            cfg = get_config()
            cfg.capture_region = region
            cfg.save()
            print("Saved to config.json")
        else:
            print("Cancelled.")
    else:
        print("Capturing screen...")
        data = capture_screen()
        out_path = "test_capture.jpg"
        with open(out_path, "wb") as f:
            f.write(data)
        print(f"Saved {len(data):,} bytes → {out_path}")
        print("Run with --select to interactively define a capture region.")
