"""What the Mac app runs: the same session as the command line, spoken to in lines of JSON.

In:  {"do": "hello" | "prepare" | "listen" | "handsfree" | "ask" | "answer" | "stop" | "set" | "key" | "connect" | "unconnect"
            | "disconnect" | "quit", ...}
Out: {"on": "state" | "progress" | "listening" | "handsfree" | "called" | "loud" | "queued" | "level" | "heard" | "step" | "note" | "confirm" | "answer"
            | "connected" | "unconnected" | "error" | "idle", ...}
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
import time
import urllib.request
from array import array
from pathlib import Path
from urllib.parse import urlsplit

from . import agent, cli, connect, ears, instant, settings, sound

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
        self.ears: asyncio.Task | None = None  # hands-free listening, while it is on
        self.next: list[tuple[float, str, bool]] = []  # heard: when, what, and whether Homewing was called by name
        self.weighing: set[asyncio.Task] = set()  # deciding whether something was a request
        self.one = asyncio.Lock()  # one at a time, in the order they were said
        self.judge: str | None = None  # the model on this Mac that decides. Without one, the name is needed
        self.voice: subprocess.Popen | None = None  # says the answer aloud
        self.saying = ""  # what it said last
        self.quiet_at = 0.0  # when that voice stopped
        self.called_at = -99.0  # when only the name was said
        self.stopped_at = -99.0  # when Stop was last pressed
        self.waking: asyncio.Task | None = None
        self.sound_at = -99.0  # when a page last made a sound
        self.questions = 0
        self.linking: asyncio.Task | None = None
        self.models: list[str] = []  # what the connected account has
        self.shown: dict = {}  # the last progress that was sent
        self.ollama: subprocess.Popen | None = None

    # ------------------------------------------------------------- state
    def state(self) -> dict:
        from freefall.audio.local_speech import is_local, problem

        cfg = settings.load()
        missing = []
        service, _, model = cfg["model"].partition(":")
        keyed = service not in connect.SERVICES or bool(connect.key_for(service))
        if not keyed and service != "openai-compatible":
            missing.append("key")
        elif not cli.model_state(cfg)[0]:
            missing.append("model")
        if is_local(cfg["stt"]) and problem(cfg["stt"]):
            missing.append("speech")
        if CHANNEL == "chromium" and not has_browser():
            missing.append("browser")
        return {"on": "state", "missing": missing, "service": service, "model": model, "keyed": keyed, "models": self.models, **{k: cfg[k] for k in sorted(SWITCHES)}}

    @staticmethod
    def _cfg() -> dict:
        return {**settings.load(), "channel": CHANNEL}

    @staticmethod
    def _away() -> bool:
        return settings.load()["model"].partition(":")[0] in connect.SERVICES

    async def start_ollama(self) -> bool:
        """Use the Ollama that is running, else one that is installed, else our own copy."""
        if await asyncio.to_thread(cli.ollama_models) is not None:
            return True
        if not (found := self._has_ollama()):
            return False
        if self.ollama is None or self.ollama.poll() is not None:
            self.ollama = subprocess.Popen([found, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"})  # fmt: skip
        for _ in range(60):
            if await asyncio.to_thread(cli.ollama_models) is not None:
                return True
            await asyncio.sleep(0.5)
        return False

    @staticmethod
    def _has_ollama() -> str:
        own = settings.home() / "ollama" / "ollama"
        return shutil.which("ollama") or next(
            (str(p) for p in (Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama"),
                              Path("/Applications/Ollama.app/Contents/Resources/ollama"), own) if p.exists()), "")  # fmt: skip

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

    async def prepare(self, away: bool = False) -> None:
        """Get whatever is missing. Safe to run again after a failure: what is there is kept.

        `away`: the user wants a model from a service, so the one for this Mac, most of the download, is left out."""
        from freefall.audio import local_speech

        cfg = settings.load()
        free = shutil.disk_usage(settings.home()).free
        away = away or self._away()
        need = 3 if away else 8
        if {"model", "browser"} & set(self.state()["missing"]) and free < need * 1e9:
            raise RuntimeError(f"There is not enough free space on this Mac. Homewing needs about {need} GB.")
        if not away and not await self.start_ollama():
            await asyncio.to_thread(self._get_ollama)
            if not await self.start_ollama():
                raise RuntimeError("Ollama, which runs the model, did not start.")
        missing = self.state()["missing"]
        if "model" in missing and not away:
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
            if not self._away() and not await self.start_ollama():
                raise RuntimeError("Ollama, which runs the model, is not installed. Open Homewing's setup.")
            if CHANNEL == "chromium":
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers())
            s = cli.Session(self._cfg(), quiet=True)
            s.say = self._note
            s.confirm, s.tell = self._confirm, lambda step: self.send({"on": "step", "text": plain(step)})
            await s.__aenter__()
            self.session = s
        return self.session

    async def _confirm(self, what: str, why: str) -> bool:
        self.reply = asyncio.get_running_loop().create_future()
        self.questions += 1
        self.send({"on": "confirm", "what": what, "why": why, "id": self.questions})
        try:
            # Nobody may be there: a question raised by something overheard must not wait for a careless click later.
            return await asyncio.wait_for(self.reply, 90 if self.ears and not self.ears.done() else None)
        except asyncio.TimeoutError:
            return False
        finally:
            self.reply = None

    def _note(self, text: str) -> None:
        """Something the user has to do before the request can go on."""
        self.send({"on": "note", "text": text})
        self.saying = ears.nameless(text)
        self.voice = cli.speak(self.saying, self.session.cfg if self.session else settings.load())

    def _signing(self, request: str, typed: bool = False) -> bool:
        """While the user signs in, only what is about that counts."""
        if not (window := self.session and self.session.signing):
            return False
        if typed and ears.halts(request):
            self.halt()
        elif mail := instant.mailbox(request) or instant.mailbox(request + " for email"):
            self.session.use_mail(mail)
            window.ended.set()
        elif ears.DONE.match(request):
            window.ended.set()
        elif typed:
            self.send({"on": "note", "text": "First finish signing in and close that window. Or say stop."})
        return True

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
        if not is_local(cfg["stt"]):  # connecting a model sends text to it, never sound
            raise PermissionError("The app works only with speech recognition on this Mac.")
        if self.stt is None:  # kept, because loading it takes a moment
            self.stt = make_stt(cfg["stt"], Config())
        self.send({"on": "listening"})
        text = await cli.listen(cfg, chunks=self._levels(chunks or mic_chunks()), stt=self.stt)
        self.send({"on": "heard", "text": text})
        if text:
            await self.ask(text)

    # ---------------------------------------------------------- hands-free
    async def hands_free(self, chunks=None) -> None:
        """Listen until told to stop, and do what was meant for Homewing. The rest is dropped: not shown, kept or sent."""
        from freefall.audio import make_stt
        from freefall.audio.local_speech import is_local, problem
        from freefall.config import Config

        cfg = settings.load()
        if not is_local(cfg["stt"]):
            raise PermissionError("Hands-free listening works only with speech recognition on this Mac.")
        if why := problem(cfg["stt"]):
            raise RuntimeError(why)
        if self.stt is None:
            self.stt = make_stt(cfg["stt"], Config())
        await self.stt.warm()  # loading it blocks everything for a second, so not in the middle of a task
        self.judge = await self._pick_judge()
        self._wake()
        said: asyncio.Queue = asyncio.Queue(maxsize=4)
        hear = asyncio.create_task(ears.hear(chunks, said, deaf=self._talking, level=self._level))
        watch = asyncio.create_task(self._watch())
        try:
            self.send({"on": "handsfree", "value": True, "name": self.judge is None})
            while True:
                get = asyncio.create_task(said.get())
                await asyncio.wait({get, hear}, return_when=asyncio.FIRST_COMPLETED)
                if not get.done():
                    get.cancel()
                    return hear.result()  # the microphone went away: this raises why
                pcm, rate = get.result()
                began = time.monotonic() - len(pcm) / 2 / rate
                if (text := (await self.stt.transcribe(pcm, rate)).strip()) and not self._said(text, began):
                    return
        finally:
            for t in (hear, watch, *self.weighing):
                t.cancel()
            await asyncio.gather(hear, watch, *self.weighing, return_exceptions=True)
            self.next.clear()

    async def _pick_judge(self) -> str | None:
        """Always a model that runs on this Mac: what is said in the room goes nowhere before it is known to be a request."""
        if not (cli.ollama_models() or (self._has_ollama() and await self.start_ollama())):
            return None
        have = await asyncio.to_thread(cli.ollama_models) or []
        for spec in (settings.load()["model"], settings.DEFAULTS["model"]):
            vendor, _, name = spec.partition(":")
            if vendor == "ollama" and name in have and not await asyncio.to_thread(agent._runs_elsewhere, "http://127.0.0.1:11434", name):
                return name
        return None

    async def _ready(self, read: bool = True) -> None:
        """Have the model on this Mac in memory, with its instructions read, before it is needed. It stays for half an hour."""
        vendor, _, name = settings.load()["model"].partition(":")
        if vendor == "ollama":
            with contextlib.suppress(Exception):
                await asyncio.to_thread(ears.wake, name, agent.PROMPT if read else "")

    def _wake(self, read: bool = True) -> None:
        if self.waking is None or self.waking.done():
            self.waking = asyncio.create_task(self._ready(read))

    async def _watch(self) -> None:
        """Keep track of when Homewing's browser last made a sound: what a page says must not count as the user's words."""
        while True:
            if self.session is not None:
                with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
                    await self._sounds()
            await asyncio.sleep(0.5)

    async def _sounds(self) -> bool:
        """Whether macOS could tell."""
        if (loud := await asyncio.to_thread(sound.playing)) is None:
            return False
        if self.voice:
            loud.discard(self.voice.pid)
        if loud and await asyncio.to_thread(sound.ours, loud):
            self.sound_at = time.monotonic()
        return True

    async def _playing(self, began: float) -> bool:
        """Whether a page in Homewing's browser made a sound while this was said."""
        if self.session is None:
            return False
        try:
            if await self._sounds():
                return self.sound_at > began - 1
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return await self.session.browser.playing()

    def _talking(self) -> bool:
        """Homewing must not take its own voice for a request."""
        if self.voice and self.voice.poll() is None:
            self.quiet_at = time.monotonic() + 0.5  # the room goes on sounding for a moment
        return time.monotonic() < self.quiet_at

    def _level(self, v: float) -> None:
        self.send({"on": "level", "v": v})

    def _said(self, text: str, began: float | None = None) -> bool:
        """Act at once on "stop", and weigh the rest. False turns the listening off."""
        began = time.monotonic() if began is None else began
        called, request = ears.named(text)
        if ears.QUIT.match(request):
            return False
        if began < self.stopped_at:  # said before Stop was pressed, and only now written out
            return True
        if self.job and not self.job.done() and ears.halts(request) or self.weighing and ears.STOP.match(request):
            self.halt()
        elif self._signing(request):
            pass
        elif self.reply:  # it waits for a yes or no. A yes takes a click: anyone in the room, or a video, could say it
            if ears.NO.match(request):
                self.halt()
        elif called and not re.search(r"\w", request):
            self.called_at = time.monotonic()
            self.send({"on": "called"})
        else:
            called = called or began - self.called_at < 6
            if not called and began < self.quiet_at + 0.5 and ears.echoes(request, self.saying):
                return True  # the end of its own voice, from the room
            t = asyncio.create_task(self._weigh(request, called, began))
            self.weighing.add(t)
            t.add_done_callback(self.weighing.discard)
        return True

    async def _weigh(self, request: str, called: bool, began: float) -> None:
        async with self.one:
            playing = await self._playing(began)
            if not called:  # without the name, the model on this Mac decides. A playing video always needs the name
                if playing:
                    return self.send({"on": "loud"})  # so that the app can say that it needs its name now
                if self.judge is None or not 1 < len(request.split()) <= 60:
                    return
                before = self.session.history[-1][0] if self.session and self.session.history else ""
                if await asyncio.to_thread(ears.judge, request, self.judge, before) is not True:
                    return
            if self.reply:
                return
            self.called_at = -99.0
            self.next = [*self.next, (time.monotonic(), request, called and not playing)][-3:]
            if self.job is None or self.job.done():
                self.job = asyncio.create_task(self._run(self._work()))
            else:
                self.send({"on": "queued", "text": request})

    async def _work(self) -> None:
        while self.next:
            said_at, request, called = self.next.pop(0)
            if time.monotonic() - said_at < 120:  # later than that, the moment has passed
                self.send({"on": "heard", "text": request})
                await self.ask(request, sure=called)

    async def _ears(self) -> None:
        why = ""
        try:
            await self.hands_free()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            why = str(exc).split("\n")[0][:300] or type(exc).__name__
        self.send({"on": "handsfree", "value": False, "why": why})

    # ------------------------------------------------- a model from a service
    async def link(self, said: dict) -> None:
        """Connect the user's account with an AI service, after trying it."""
        try:
            if self.job and not self.job.done():
                raise RuntimeError("Homewing is still busy with a request. Try again when it has finished.")
            service, model, cfg = str(said.get("service")), str(said.get("model") or "").strip(), settings.load()
            if service not in connect.SERVICES:
                raise RuntimeError("Homewing does not know that service.")
            same = service == cfg["model"].partition(":")[0]
            url = connect.address(service, str(said.get("url") or (cfg["model_url"] if same else "")))
            if service == "openai-compatible" and (urlsplit(url).hostname or "").endswith("api.openai.com"):
                service = "openai"
            key = str(said.get("key") or (connect.key_for(service) if same else "")).strip()
            if key and not re.fullmatch(r"[!-~]+", key):
                raise RuntimeError("That does not look like a key. Copy only the key itself.")
            if not key and service != "openai-compatible":
                raise RuntimeError("Paste your key first.")
            have = await connect.models(service, key, url)
            if not (model := model or next(iter(have), "")):
                raise RuntimeError("Type the name of the model you want to use.")
            await connect.Connected(service, model, key, url).check()
        except Exception as exc:
            return self.send({"on": "unconnected", "text": str(exc).split("\n")[0][:300] or type(exc).__name__, "try": said.get("try")})
        connect.KEYS[service], self.models = key, have
        self._use(f"{service}:{model}", remote=not connect.is_here(url), url=url if service == "openai-compatible" else "")
        self.send({"on": "connected", "service": service, "try": said.get("try")})

    def _use(self, model: str, remote: bool, url: str = "") -> None:
        old = settings.load()
        settings.save({**old, "model": model, "allow_remote": remote, "model_url": url})
        if self.session:
            if remote and (old["model"].partition(":")[0], old["model_url"]) != (model.partition(":")[0], url):
                self.session.history = []  # what was asked before was not meant for this company
                self.next.clear()
            self.session.cfg.update(self._cfg())
            self.session.model = agent.get_model(self.session.cfg)
        self.send(self.state())

    async def _keyed(self, service: str, key: str) -> None:
        """The app hands over a key that the user gave before. What the account has is fetched for the menu."""
        connect.KEYS[service] = key
        self.send(self.state())
        with contextlib.suppress(Exception):
            self.models = await connect.models(service, key, settings.load()["model_url"])
            self.send(self.state())

    async def unlink(self) -> None:
        connect.KEYS.clear()
        self.models = []
        if self._has_ollama():
            await self.start_ollama()
        self._use(settings.DEFAULTS["model"], remote=False)

    async def ask(self, text: str, sure: bool = True) -> None:
        self.hush()
        self.send({"on": "step", "text": "Thinking"})
        s = await self._open()
        out = await s.ask(text, sure)
        said = cli.report(out)
        self.send({"on": "answer", "text": said, "ok": out.status in ("done", "asked")})
        self._wake(read=False)
        self.saying = ears.nameless(said)
        self.voice = cli.speak(self.saying, s.cfg)

    def hush(self) -> None:
        if self.voice and self.voice.poll() is None:
            self.voice.terminate()

    def halt(self) -> None:
        self.next.clear()
        for t in self.weighing:
            t.cancel()
        self.hush()
        if self.reply and not self.reply.done():
            self.reply.set_result(False)
        if self.session and self.session.stop:
            self.session.stop()
        elif self.job and not self.job.done():
            self.job.cancel()

    async def _run(self, job) -> None:
        while True:
            try:
                await job
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                self.send({"on": "error", "text": str(exc).split("\n")[0][:300] or type(exc).__name__})
            if not self.next:
                break
            job = self._work()  # said in the meantime
        self.send({"on": "idle"})

    async def handle(self, said: dict) -> bool:
        """Act on one line from the app. False means it wants to end."""
        do = said.get("do")
        if do == "quit":
            return False
        if do == "hello":
            if said.get("key") and said.get("service") == settings.load()["model"].partition(":")[0]:
                self.linking = asyncio.create_task(self._keyed(said["service"], str(said["key"])))
                return True
            if not self._away():
                await self.start_ollama()
                self._wake()
            self.send(self.state())
        elif do == "stop":
            self.stopped_at = time.monotonic()
            self.halt()
        elif do == "handsfree":
            on = self.ears is not None and not self.ears.done()
            if said.get("value") is True and not on:
                self.ears = asyncio.create_task(self._ears())
            elif said.get("value") is not True and on:
                self.ears.cancel()
        elif do == "key" and said.get("service") == settings.load()["model"].partition(":")[0]:
            self.linking = asyncio.create_task(self._keyed(said["service"], str(said.get("key") or "")))
        elif do in ("connect", "unconnect", "disconnect"):
            if self.linking:  # it changes nothing until its last step, so this leaves nothing half done
                self.linking.cancel()
            if do == "connect":
                self.linking = asyncio.create_task(self.link(said))
            elif do == "disconnect" and (self.job is None or self.job.done()):
                await self.unlink()
        elif do == "answer" and self.reply and not self.reply.done() and said.get("id", self.questions) == self.questions:
            self.reply.set_result(said.get("yes") is True)
        elif do == "set" and said.get("key") in SWITCHES:
            settings.save({**settings.load(), said["key"]: said.get("value") is True})
            if self.session:
                self.session.cfg.update(self._cfg())
            self.send(self.state())
        elif do == "ask" and self._signing(str(said.get("text", "")), typed=True):
            pass
        elif do in ("prepare", "listen", "ask"):
            if self.job and not self.job.done() or do == "listen" and self.ears and not self.ears.done():
                return True  # one thing at a time
            job = self.prepare(said.get("away") is True) if do == "prepare" else self.listen() if do == "listen" else self.ask(str(said.get("text", ""))[:2000])
            self.job = asyncio.create_task(self._run(job))
        return True

    async def close(self) -> None:
        for t in (self.ears, self.linking, self.waking):
            if t:
                t.cancel()
        if self.ears:
            await asyncio.gather(self.ears, return_exceptions=True)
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
