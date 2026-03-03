"""
config.py — Load/save config.json with typed defaults.

Precedence: config.json > environment variables > built-in defaults.
On first run the file is created automatically with defaults.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

CONFIG_PATH = Path(__file__).parent / "config.json"

# Sentinel so we can detect "not set" vs an explicit None
_MISSING = object()


@dataclass
class CaptureRegion:
    x: int
    y: int
    width: int
    height: int


@dataclass
class Config:
    anthropic_api_key: str = ""
    hotkey: str = "F9"
    capture_region: Optional[CaptureRegion] = None
    stockfish_path: str = r"C:\stockfish\stockfish-windows-x86-64.exe"
    overlay_x: int = 50
    overlay_y: int = 50
    overlay_width: int = 380
    overlay_height: int = 220
    api_timeout_seconds: int = 30

    # ------------------------------------------------------------------
    # Convenience helpers
    # ------------------------------------------------------------------

    def effective_api_key(self) -> str:
        """Return API key from config or ANTHROPIC_API_KEY env var."""
        return self.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    def to_dict(self) -> dict:
        d = asdict(self)
        # CaptureRegion stored as nested dict; keep null when absent
        if self.capture_region is None:
            d["capture_region"] = None
        return d

    def save(self) -> None:
        CONFIG_PATH.write_text(json.dumps(self.to_dict(), indent=2))

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def load(cls) -> "Config":
        if not CONFIG_PATH.exists():
            cfg = cls()
            cfg.save()
            return cfg

        try:
            raw: dict = json.loads(CONFIG_PATH.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[config] Warning: could not parse config.json ({exc}), using defaults.")
            return cls()

        region_data = raw.pop("capture_region", None)
        capture_region: Optional[CaptureRegion] = None
        if isinstance(region_data, dict):
            try:
                capture_region = CaptureRegion(**region_data)
            except TypeError:
                pass  # malformed — ignore, will ask user to reselect

        # Only pass keys the dataclass actually knows about
        known_fields = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        filtered = {k: v for k, v in raw.items() if k in known_fields}

        cfg = cls(**filtered)
        cfg.capture_region = capture_region
        return cfg


# ---------------------------------------------------------------------------
# Module-level singleton — import and use anywhere
# ---------------------------------------------------------------------------

_config: Optional[Config] = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = Config.load()
    return _config


def reload_config() -> Config:
    global _config
    _config = Config.load()
    return _config


if __name__ == "__main__":
    cfg = get_config()
    print("Loaded config:")
    print(json.dumps(cfg.to_dict(), indent=2))
    print(f"API key present: {bool(cfg.effective_api_key())}")
