"""Settings in ~/.homewing/config.json (HOMEWING_HOME moves the folder). Only the user can read the files."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import rules

DEFAULTS: dict[str, Any] = {
    "model": "ollama:qwen3.5:4b",  # any Freefall provider spec; only local ones run unless allow_remote is on
    "allow_remote": False,
    "model_url": "",  # the address of an openai-compatible model
    "everyday": True,  # "pull up my email" opens it in the browser that you use every day, where you are signed in
    "signed_in": [],  # the sites that you signed in to in Homewing's own browser
    "mail": "gmail",  # where "my email" is: gmail, outlook, yahoo mail or icloud mail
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
    path.chmod(0o700)
    return path


def load() -> dict[str, Any]:
    path = home() / "config.json"
    try:
        saved = dict(json.loads(path.read_text())) if path.exists() else {}
    except (ValueError, TypeError) as exc:
        raise ValueError(f"The settings file is damaged. Delete it and run: homewing setup ({path})") from exc
    # A value of the wrong kind counts as not set.
    cfg = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])}}
    cfg["max_turns"] = min(max(cfg["max_turns"], 1), 50)
    cfg["blocked_sites"] = [rules.site_name(s) for s in cfg["blocked_sites"]]  # a bad entry stops here, not silently
    for key in (*PERMISSIONS, "allow_remote"):  # anything but a plain true is a no
        cfg[key] = cfg[key] is True
    return cfg


def save(cfg: dict[str, Any]) -> None:
    write_private(home() / "config.json", json.dumps(cfg, indent=2) + "\n")


def write_private(path: Path, text: str, append: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as fh:
        os.chmod(path, 0o600)  # also when the file was there before
        fh.write(text)
