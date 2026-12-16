"""What Homewing keeps on this computer, if the user turned it on: task memory and training examples.

Task memory turns a finished task into a recipe. Typed words become blanks, so "send Dana hello" also teaches
"send Ben see you soon". A recipe is used once the same steps worked twice, or the user said the task went well.
Every replayed step passes the same safety gate as the model's.

A training example is one model turn exactly as it happened: the whole prompt, with the list of controls the
reply refers to, and the reply.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

from . import settings

LIMIT = 300
_GAP = r"[\s,.;:!?\"']+"
# "Open this one" depends on what is on show, so it must not be repeated somewhere else.
_POINTING = re.compile(r"\b(this|that|these|those|here|it|its|them|current|page|screen|first|last|next|previous|top|bottom)\b", re.I)  # fmt: skip
# A blank holds a name or a phrase. With one of these words it may hold another instruction.
_MORE = re.compile(r"[.;,\n]|\b(and|but|or|if|then|unless|except|only|also|instead|not|don't|before|after|when)\b", re.I)


def _read(name: str) -> list[dict]:
    path = settings.home() / name
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            rows.append(json.loads(line))
        except ValueError:  # a write was cut short
            continue
    return rows


def _write(name: str, rows: list[dict]) -> None:
    new = settings.home() / (name + ".tmp")
    settings.write_private(new, "".join(json.dumps(r) + "\n" for r in rows))
    os.replace(new, settings.home() / name)


# ------------------------------------------------------------------ task memory
def _pattern(request: str, typed: list[str]) -> tuple[str, list[int]] | None:
    """The request as a regular expression with a blank for each typed text."""
    marked, blanks, out = request.strip(), [], []
    for n in sorted(range(len(typed)), key=lambda n: -len(typed[n])):
        hit = re.search(r"(?<![\w\x00])" + re.escape(typed[n]) + r"(?![\w\x00])", marked, re.I) if typed[n].strip() else None  # fmt: skip
        if not hit:
            return None  # the model made this text up, so it would be wrong next time
        marked = marked[: hit.start()] + f" \x00{n}\x00 " + marked[hit.end() :]
    for word in re.split(_GAP, marked.strip(" ,.;:!?\"'")):
        if m := re.fullmatch("\x00(\\d+)\x00", word):
            if blanks and out[-1] == "(.+?)":
                return None  # two blanks in a row cannot be told apart
            blanks.append(int(m[1]))
            out.append("(.+?)")
        elif word:
            out.append(re.escape(word.lower()))
    if all(w == "(.+?)" for w in out):
        return None
    return r"\s*" + _GAP.join(out) + r"[\s.!?]*", blanks


def remember(request: str, start: str, steps: list[dict], answers: bool) -> str | None:
    """Keep a finished task. `start` is the page it began on. Returns its id, or None if it cannot be reused safely."""
    if len(steps) < 2:
        return None
    if steps[0]["do"] == "open":
        if _POINTING.search(request):
            return None
        start = ""
    elif not start or "?" in start:  # a page picked out by a query is rarely the same page next time
        return None
    if any(s["do"] == "open" and "?" in s["text"] for s in steps[1:]):
        return None
    made = _pattern(request, [s["text"] for s in steps if s["do"] == "type"])
    if not made:
        return None
    pattern, blanks = made
    kept, n = [], 0
    for step in steps:
        step = dict(step)
        if step["do"] == "type":
            step["text"], n = {"blank": blanks.index(n)}, n + 1
        kept.append(step)
    rows = _read("recipes.jsonl")
    same = [r for r in rows if r["pattern"] == pattern and r["start"] == start]
    proven = any(r["steps"] == kept for r in same)  # the model got here twice by itself
    recipe = {"id": uuid.uuid4().hex[:12], "pattern": pattern, "start": start, "steps": kept,
              "answers": answers, "trusted": proven}  # fmt: skip
    _write("recipes.jsonl", [*(r for r in rows if r not in same), recipe][-LIMIT:])
    return recipe["id"]


def recall(request: str, here: str) -> dict | None:
    """A trusted recipe for this request, with its blanks filled in."""
    for r in reversed(_read("recipes.jsonl")):
        if not r.get("trusted") or (r["start"] and r["start"] != here):
            continue
        m = re.fullmatch(r["pattern"], request.strip(), re.I | re.S)
        if m and not any(_MORE.search(t) for t in m.groups()):
            for step in r["steps"]:
                if isinstance(step.get("text"), dict):
                    step["text"] = m[step["text"]["blank"] + 1]
            return r
    return None


def forget(recipe_id: str | None = None) -> None:
    """Forget one recipe, or all of them."""
    _write("recipes.jsonl", [r for r in _read("recipes.jsonl") if recipe_id and r["id"] != recipe_id])


def trust(recipe_id: str) -> None:
    _write("recipes.jsonl", [{**r, "trusted": True} if r["id"] == recipe_id else r for r in _read("recipes.jsonl")])


# --------------------------------------------------------------- training data
def save_examples(request: str, turns: list[list[dict]], outcome: str) -> str | None:
    """Keep the turns of one task. Returns the task's id, for rate()."""
    if not turns:
        return None
    task = uuid.uuid4().hex[:12]
    rows = [{"task": task, "time": int(time.time()), "request": request, "outcome": outcome, "rating": None, "messages": t}
            for t in turns]  # fmt: skip
    text = "".join(json.dumps(r) + "\n" for r in rows)
    settings.write_private(settings.home() / "training.jsonl", text, append=True)
    return task


def rate(task: str, good: bool) -> None:
    _write("training.jsonl", [{**r, "rating": "good" if good else "bad"} if r["task"] == task else r
                              for r in _read("training.jsonl")])  # fmt: skip


def export(out: Path, only_good: bool = False) -> dict[str, int]:
    """Write train.jsonl and valid.jsonl in the chat format that mlx-lm, Axolotl, Unsloth and others read.

    Everything from one request stays together, however often it was asked, so that valid.jsonl holds only requests the
    training never saw. Exact repeats are left out."""
    rows = [r for r in _read("training.jsonl")
            if (r["rating"] == "good" if only_good else r["outcome"] == "done" and r["rating"] != "bad")]  # fmt: skip
    tasks = list(dict.fromkeys(r["task"] for r in rows))
    if not tasks:
        return {"tasks": 0, "train": 0, "valid": 0}  # and leave an earlier export alone
    asked = {r["task"]: " ".join(re.findall(r"\w+", r["request"].lower())) for r in rows}
    requests = list(dict.fromkeys(asked.values()))
    held_out = set(requests[9::10]) or set(requests[-1:] if len(requests) > 1 else [])
    rows = list({json.dumps(r["messages"]): r for r in rows}.values())
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, keep in (("train", lambda t: asked[t] not in held_out), ("valid", lambda t: asked[t] in held_out)):
        lines = [json.dumps({"messages": r["messages"]}) + "\n" for r in rows if keep(r["task"])]
        settings.write_private(out / f"{name}.jsonl", "".join(lines))
        counts[name] = len(lines)
    return {"tasks": len(tasks), **counts}
