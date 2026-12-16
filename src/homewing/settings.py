"""Settings in ~/.homewing/config.json (HOMEWING_HOME moves the folder). Only the user can read the files."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "model": "ollama:qwen3.5:4b",  # any Freefall provider spec; only local ones run unless allow_remote is on
    "allow_remote": False,
    "stt": "parakeet:v3",  # speech to text on this computer
    "channel": "chrome",  # "chromium" uses the browser Playwright installs
    "headless": False,
    "see_screen": False,  # also send the model a screenshot; slower, and needed only for picture-heavy pages
    # Permissions: everything is off until the user turns it on.
    "browser": False,
    "remember_tasks": False,
    "save_training_data": False,
    "blocked_sites": [],
    "max_turns": 12,
    "speak": True,
}
PERMISSIONS = {
    "browser": "Open, read, click and type in Homewing's own Chrome window (not your normal Chrome)",
    "remember_tasks": "Keep the steps of finished tasks on this computer, so repeats are fast",
    "save_training_data": "Keep what the model saw and did on this computer, so you can train your own model",
}


def home() -> Path:
    path = Path(os.environ.get("HOMEWING_HOME") or Path.home() / ".homewing")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def load() -> dict[str, Any]:
    path = home() / "config.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    cfg = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
    for key in (*PERMISSIONS, "allow_remote"):  # anything but a plain true is a no
        cfg[key] = cfg[key] is True
    return cfg


def save(cfg: dict[str, Any]) -> None:
    write_private(home() / "config.json", json.dumps(cfg, indent=2) + "\n")


def write_private(path: Path, text: str, append: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)
