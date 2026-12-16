"""What the Mac app runs: the same session as the command line, spoken to in lines of JSON.

In:  {"do": "hello" | "prepare" | "listen" | "ask" | "answer" | "stop" | "set" | "quit", ...}
Out: {"on": "state" | "progress" | "listening" | "level" | "heard" | "step" | "confirm" | "answer" | "error" | "idle", ...}
It opens no port: only the app that started it can talk to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from array import array
from pathlib import Path

from . import cli, settings

OLLAMA = "https://github.com/ollama/ollama/releases/download/v0.40.22/ollama-darwin.tgz"
OLLAMA_SHA256 = "52d17a0e4611b998c30aab437361a93503e0a9d0c9dc89e8f7eec21794aaa042"
# The app has a browser of its own: Chrome for Testing, as Playwright ships it. When an app starts the user's normal
# Chrome, Chrome reads a file in that Chrome's folder and links to its own program, and macOS reports both as the app's doing.
CHANNEL = "chromium"
SWITCHES = {*settings.PERMISSIONS, "speak"}


def plain(step: str) -> str:
    """A step in everyday words."""
    if m := re.match(r'open "(.*)"$', step):
        host = re.sub(r"^(?:https?://)?(?:www\.)?([^/?#]*).*", r"\1", m[1])
        return f"Opening {host or m[1]}"
    for start, words in (("press cmd+[", "Going back"), ("press pagedown", "Scrolling down"), ("press pageup", "Scrolling up"),
                         ("press return", "Submitting"), ('press "', 'Pressing "'), ("type ", "Typing "), ("choose ", "Choosing ")):  # fmt: skip
        if step.startswith(start):
            return words + step[len(start):]
    return "Working"


def browsers() -> Path:
    return settings.home() / "browsers"


def has_browser() -> bool:
    import playwright

    known = json.loads((Path(playwright.__file__).parent / "driver/package/browsers.json").read_text())["browsers"]
    revision = next(b["revision"] for b in known if b["name"] == "chromium")
    return (browsers() / f"chromium-{revision}" / "INSTALLATION_COMPLETE").exists()


class App:
    def __init__(self, send):
        self.send = send
        self.session: cli.Session | None = None
        self.job: asyncio.Task | None = None
        self.reply: asyncio.Future | None = None
        self.stt = None
        self.shown: dict = {}  # the last progress that was sent
        self.ollama: subprocess.Popen | None = None

    # ------------------------------------------------------------- state
    def state(self) -> dict:
        from freefall.audio.local_speech import is_local, problem

        cfg = settings.load()
        missing = []
        if not cli.model_state(cfg)[0]:
            missing.append("model")
        if is_local(cfg["stt"]) and problem(cfg["stt"]):
            missing.append("speech")
        if CHANNEL == "chromium" and not has_browser():
            missing.append("browser")
        return {"on": "state", "missing": missing, **{k: cfg[k] for k in sorted(SWITCHES)}}

    async def start_ollama(self) -> bool:
        """Use the Ollama that is running, else one that is installed, else our own copy."""
        if await asyncio.to_thread(cli.ollama_models) is not None:
            return True
        own = settings.home() / "ollama" / "ollama"
        found = shutil.which("ollama") or next(
            (str(p) for p in (Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama"),
                              Path("/Applications/Ollama.app/Contents/Resources/ollama"), own) if p.exists()), "")  # fmt: skip
        if not found:
            return False
        if self.ollama is None or self.ollama.poll() is not None:
            self.ollama = subprocess.Popen([found, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"})  # fmt: skip
        for _ in range(60):
            if await asyncio.to_thread(cli.ollama_models) is not None:
                return True
            await asyncio.sleep(0.5)
        return False

    # ----------------------------------------------------------- first run
    def _progress(self, what: str, done: float = 0, total: float = 0) -> None:
        now = {"on": "progress", "what": what, "part": round(done / total, 2) if total else None}
        if now != self.shown:
            self.shown = now
            self.send(now)

    def _get_ollama(self) -> None:
        folder = settings.home() / "ollama"
        folder.mkdir(exist_ok=True)
        pack, digest, done = folder / "download.tgz", hashlib.sha256(), 0
        with urllib.request.urlopen(OLLAMA, timeout=60) as r, pack.open("wb") as f:
            total = int(r.headers.get("content-length") or 0)
            while chunk := r.read(1 << 20):
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                self._progress("Getting the engine that runs the model", done, total)
        if digest.hexdigest() != OLLAMA_SHA256:
            pack.unlink()
            raise RuntimeError("The download of Ollama was damaged. Please try again.")
        with tarfile.open(pack) as t:
            t.extractall(folder, filter="data")
        pack.unlink()

    def _get_model(self, name: str) -> None:
        ask = urllib.request.Request("http://127.0.0.1:11434/api/pull", json.dumps({"model": name}).encode())
        with urllib.request.urlopen(ask, timeout=600) as r:
            for line in r:
                said = json.loads(line)
                if said.get("error"):
                    raise RuntimeError(said["error"])
                if (said.get("total") or 0) > 50e6:  # the small parts would make the bar jump
                    self._progress("Getting the model", said.get("completed") or 0, said["total"])

    async def prepare(self) -> None:
        """Get whatever is missing. Safe to run again after a failure: what is there is kept."""
        from freefall.audio import local_speech

        cfg = settings.load()
        free = shutil.disk_usage(settings.home()).free
        if "model" in self.state()["missing"] and free < 8e9:
            raise RuntimeError("There is not enough free space on this Mac. Homewing needs about 8 GB.")
        if not await self.start_ollama():
            await asyncio.to_thread(self._get_ollama)
            if not await self.start_ollama():
                raise RuntimeError("Ollama, which runs the model, did not start.")
        missing = self.state()["missing"]
        if "model" in missing:
            await asyncio.to_thread(self._get_model, cfg["model"].partition(":")[2])
        if "speech" in missing:
            self._progress("Getting speech recognition")
            await asyncio.to_thread(local_speech.install, cfg["stt"], lambda part: self._progress("Getting speech recognition", part, 1))
        if "browser" in missing:
            self._progress("Getting a browser")
            p = await asyncio.create_subprocess_exec(sys.executable, "-m", "playwright", "install", "--no-shell", "chromium",
                                                     env={**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers())},
                                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # fmt: skip
            async for line in p.stdout:
                if m := re.search(rb"(\d+)% of", line):
                    self._progress("Getting a browser", int(m[1]), 100)
            if await p.wait() or not has_browser():
                raise RuntimeError("The browser could not be downloaded. Check your internet connection and try again.")
        self.send(self.state())

    # ------------------------------------------------------------- working
    async def _open(self) -> cli.Session:
        if self.session is None:
            if not await self.start_ollama():
                raise RuntimeError("Ollama, which runs the model, is not installed. Open Homewing's setup.")
            if CHANNEL == "chromium":
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers())
            s = cli.Session({**settings.load(), "channel": CHANNEL}, quiet=True)
            s.confirm, s.tell = self._confirm, lambda step: self.send({"on": "step", "text": plain(step)})
            await s.__aenter__()
            self.session = s
        return self.session

    async def _confirm(self, what: str, why: str) -> bool:
        self.reply = asyncio.get_running_loop().create_future()
        self.send({"on": "confirm", "what": what, "why": why})
        try:
            return await self.reply
        finally:
            self.reply = None

    async def _levels(self, chunks):
        async for pcm, rate in chunks:
            a = array("h", pcm)
            self.send({"on": "level", "v": round(min(1.0, math.sqrt(sum(x * x for x in a) / max(1, len(a))) / 6000), 2)})
            yield pcm, rate

    async def listen(self, chunks=None) -> None:
        from freefall.audio import make_stt, mic_chunks
        from freefall.audio.local_speech import is_local
        from freefall.config import Config

        cfg = settings.load()
        if self.stt is None and is_local(cfg["stt"]):  # kept, because loading it takes a moment. cli.listen refuses remote ones
            self.stt = make_stt(cfg["stt"], Config())
        self.send({"on": "listening"})
        text = await cli.listen(cfg, chunks=self._levels(chunks or mic_chunks()), stt=self.stt)
        self.send({"on": "heard", "text": text})
        if text:
            await self.ask(text)

    async def ask(self, text: str) -> None:
        self.send({"on": "step", "text": "Thinking"})
        s = await self._open()
        out = await s.ask(text)
        said = cli.report(out)
        self.send({"on": "answer", "text": said, "ok": out.status in ("done", "asked")})
        cli.speak(said, s.cfg)

    def halt(self) -> None:
        if self.reply and not self.reply.done():
            self.reply.set_result(False)
        if self.session and self.session.stop:
            self.session.stop()
        elif self.job and not self.job.done():
            self.job.cancel()

    async def _run(self, job) -> None:
        try:
            await job
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.send({"on": "error", "text": str(exc).split("\n")[0][:300] or type(exc).__name__})
        self.send({"on": "idle"})

    async def handle(self, said: dict) -> bool:
        """Act on one line from the app. False means it wants to end."""
        do = said.get("do")
        if do == "quit":
            return False
        if do == "hello":
            await self.start_ollama()
            self.send(self.state())
        elif do == "stop":
            self.halt()
        elif do == "answer" and self.reply and not self.reply.done():
            self.reply.set_result(said.get("yes") is True)
        elif do == "set" and said.get("key") in SWITCHES:
            settings.save({**settings.load(), said["key"]: said.get("value") is True})
            if self.session:
                self.session.cfg.update(settings.load())
            self.send(self.state())
        elif do in ("prepare", "listen", "ask"):
            if self.job and not self.job.done():
                return True  # one thing at a time
            job = self.prepare() if do == "prepare" else self.listen() if do == "listen" else self.ask(str(said.get("text", ""))[:2000])
            self.job = asyncio.create_task(self._run(job))
        return True

    async def close(self) -> None:
        self.halt()
        if self.job:
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(self.job, 5)
        if self.session:
            await self.session.__aexit__()
        if self.ollama and self.ollama.poll() is None:
            self.ollama.terminate()


async def main() -> int:
    out = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)  # anything a library prints must not reach the app as if it were a message
    sys.stdout = sys.stderr
    loop = asyncio.get_running_loop()

    def send(message: dict) -> None:
        line = json.dumps(message) + "\n"
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(out.write, line)

    app = App(send)
    lines = asyncio.StreamReader(limit=1 << 20)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(lines), sys.stdin)
    try:
        while line := await lines.readline():  # it ends when the app does
            try:
                said = json.loads(line)
            except ValueError:
                continue
            if isinstance(said, dict) and not await app.handle(said):
                break
    finally:
        await app.close()
    return 0
