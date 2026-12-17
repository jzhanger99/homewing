"""homewing: ask for things in a browser window of its own, by typing or by voice."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from freefall.safety.killswitch import KillSwitch

from . import __version__, agent, connect, instant, learn, rules, settings, signin

ON, OFF = {"on", "yes", "true", "1"}, {"off", "no", "false", "0"}
HELP = "Type a request, or: talk, good, bad, stop (Ctrl+C while it works), quit"


def speak(text: str, cfg: dict) -> subprocess.Popen | None:
    """Say the answer aloud with the voice of the operating system. Returns the voice, which ends when it has finished."""
    command = shutil.which("say") or shutil.which("espeak-ng") or shutil.which("espeak")
    if cfg["speak"] and command and text:
        args = [command, "-f", "-"] if command.endswith("say") else [command, "--stdin"]
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        p.stdin.write(text[:600])
        p.stdin.close()
        return p
    return None


async def read(prompt: str) -> str:
    """A line from the user. Waiting for the terminal, not for input(), lets Ctrl+C end it at once."""
    print(prompt, end="", flush=True)
    if sys.stdin.isatty() and os.name == "posix":
        loop, ready = asyncio.get_running_loop(), asyncio.Event()
        loop.add_reader(sys.stdin.fileno(), ready.set)
        try:
            await ready.wait()
        finally:
            loop.remove_reader(sys.stdin.fileno())
        line = sys.stdin.readline()
    else:
        line = await asyncio.to_thread(sys.stdin.readline)
    return line.strip() if line else "quit"


async def listen(cfg: dict, chunks=None, stt=None, patience: float = 12.0) -> str:
    """One spoken request, written out on this computer. Nothing is recorded to disk."""
    from freefall.audio import EnergyVAD, make_stt, mic_chunks
    from freefall.audio.local_speech import is_local, problem
    from freefall.config import Config

    if stt is None:
        if not is_local(cfg["stt"]) and not cfg["allow_remote"]:
            raise PermissionError(f"{cfg['stt']} sends your voice away from this computer. To allow it: homewing set allow_remote on")
        if why := is_local(cfg["stt"]) and problem(cfg["stt"]):
            raise RuntimeError(f"{why} To add speech: homewing speech install")
        stt = make_stt(cfg["stt"], Config())
    vad, heard, speaking = None, 0.0, False
    async for pcm, rate in chunks if chunks is not None else mic_chunks():
        # People stop to think in the middle of a request, so only a pause of over a second ends it.
        vad = vad or EnergyVAD(rate=rate, hangover_ms=1100, noise_escape_ms=1500)
        heard += len(pcm) / 2 / rate
        for event in vad.feed(pcm, emit_speech=False):
            speaking = event.kind == "start"
            if event.kind == "end" and (text := (await stt.transcribe(event.pcm, rate)).strip()):
                return text
        if heard > patience and not speaking:
            return ""
    for event in vad.flush() if vad else ():
        return (await stt.transcribe(event.pcm, rate)).strip()
    return ""


ABOUT = ("I use a web browser for you. Ask me a question, such as: what is the weather in Boston? Ask me to open something: pull up my email, or open YouTube and "
         "search for jazz. Or give me a small job on a website. I ask you before I send, buy or delete anything.")  # fmt: skip


class Session:
    def __init__(self, cfg: dict, quiet: bool = False):
        self.cfg, self.quiet = cfg, quiet
        self.tell = None
        self.history: list[tuple[str, str]] = []
        self.last: agent.Outcome | None = None
        self.stop = None  # stops the task that is running
        self.elsewhere = ""  # the user's site that was just opened in their everyday browser
        self.signing = None  # the window in which the user signs in, while it is open
        self.say = print  # tells the user something in the middle of a task

    async def __aenter__(self):
        if not self.cfg["browser"]:
            raise PermissionError("Browser control is off. To turn it on: homewing allow browser")
        self.quit = asyncio.current_task().cancel  # Ctrl+C between tasks ends Homewing, and closes its window
        with contextlib.suppress(NotImplementedError):  # Windows
            asyncio.get_running_loop().add_signal_handler(signal.SIGINT, self.quit)
        ok, note = model_state(self.cfg)
        if not ok:
            raise RuntimeError(note)
        self.model = agent.get_model(self.cfg)
        self.browser = agent.new_browser(self.cfg)
        await self.browser.start()
        return self

    async def __aexit__(self, *_):
        from freefall.providers._http import aclose_all

        await self.browser.close()
        await aclose_all()

    async def confirm(self, what: str, why: str) -> bool:
        print(f"\n  Homewing wants to: {what}\n  It asks because {why}.")
        return (await read("  Allow it this once? [y/N] ")).lower() in ("y", "yes")

    async def ask(self, request: str, sure: bool = True) -> agent.Outcome:
        kept = self.history  # a service that is connected meanwhile starts a new one
        if mail := instant.mailbox(request):
            self.use_mail(mail)
            self.last = agent.Outcome("done", f"Okay. From now on, your email is {instant.MAIL[mail]}.", 0)
            return self.last
        if instant.asks_for_help(request):
            self.last = agent.Outcome("asked", ABOUT, 0)
            return self.last
        if instant.which_bank(request):
            self.last = agent.Outcome("asked", "Which bank do you use? Say its name, for example: open my Chase account.", 0)
            kept.append((request, self.last.text))
            return self.last
        if out := await self._everyday(request):
            kept.append((request, out.text))
            self.last = out
            return out
        about, self.elsewhere = self.elsewhere, ""
        asked = None  # the account that the user was last asked to sign in to
        start = self.browser.url if self.browser.open else ""
        for _ in range(3):
            if not self.browser.open:  # the user closed the window
                self.browser = agent.new_browser(self.cfg)
                await self.browser.start()
            out = await self._once(request, sure, about)
            if asked and out.status == "done" and out.place and out.place not in self.cfg["signed_in"]:
                self.cfg["signed_in"] = [*self.cfg["signed_in"], out.place]
                settings.save({**settings.load(), "signed_in": self.cfg["signed_in"]})
            if out.status == "sign_in" and asked != out.account and not self.cfg["headless"] and (self.quiet or sys.stdin.isatty()):
                asked = out.account
                try:
                    if await self._sign_in(out):
                        self.browser = agent.new_browser(self.cfg)
                        self.browser.after_sign_in = True
                        await self.browser.start()
                        if not out.place and start.startswith("http"):  # the request may speak of the page that was open
                            await self.browser.show(start)
                        continue
                    out = agent.Outcome("stopped", "", out.seconds)
                except (RuntimeError, OSError, rules.Refused) as exc:
                    out = agent.Outcome("error", str(exc).split("\n")[0][:200], out.seconds)
            if out.status != "needs_you" or self.cfg["headless"] or not sys.stdin.isatty():
                break
            print(out.text)
            if (await read("Press Enter when you have done it, or type skip: ")).lower() == "skip":
                break
        self.last = out
        if sure or out.status in ("done", "asked"):
            kept.append((request, out.text))
        return out

    async def _everyday(self, request: str) -> agent.Outcome | None:
        """Only to see their own email or account, people use the browser that already knows them, as Freefall does."""
        site = instant.just_open(request, self.cfg["mail"])
        if not site or not self.cfg["everyday"] or self.cfg["headless"] or site in self.cfg["signed_in"]:
            return None
        began, url = time.monotonic(), instant.address(site)
        try:
            rules.check_url(url, self.cfg["blocked_sites"])
        except rules.Refused as exc:
            return agent.Outcome("error", str(exc), 0)
        if not await asyncio.to_thread(signin.everyday, url):
            return None
        self.elsewhere = site
        what = "your email" if site in instant.MAIL else instant.title(urlsplit(url).hostname or "")
        return agent.Outcome("done", f"I opened {what} in your own browser.", time.monotonic() - began, place=site)

    def use_mail(self, mail: str) -> None:
        self.cfg["mail"] = mail
        settings.save({**settings.load(), "mail": mail})

    async def _sign_in(self, out: agent.Outcome) -> bool:
        """Let the user sign in, in a normal window. False if they stopped it."""
        stopped = False
        self.signing = await self.browser.sign_in(out.locked)

        def stop() -> None:
            nonlocal stopped
            stopped = True
            self.signing.ended.set()

        self.stop = stop
        with contextlib.suppress(NotImplementedError):  # Windows
            asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop)
        try:
            elsewhere = " If your email is somewhere else, " + ("say" if self.quiet else "press Ctrl+C and type") + ": my email is Outlook."
            self.say(f"Please sign in to {out.account} in the window that just opened. I cannot see what you type there. "
                     + ("" if out.place else "Check first that it is the right site. ")
                     + "Close that window when you are done, and I will carry on." + (elsewhere if out.account == "Gmail" else ""))
            await self.signing.closed()
        finally:
            self.stop = self.signing = None
            with contextlib.suppress(NotImplementedError):
                asyncio.get_running_loop().add_signal_handler(signal.SIGINT, self.quit)
        return not stopped

    async def _once(self, request: str, sure: bool, about: str = "") -> agent.Outcome:
        kill, loop, began = KillSwitch(), asyncio.get_running_loop(), time.monotonic()
        show = (lambda _: None) if self.quiet else lambda m: print(f"  {m.split('  ', 1)[-1]}")
        task = asyncio.create_task(agent.run(request, self.browser, self.cfg, self.model, confirm=self.confirm, show=show,
                                             history=self.history, killswitch=kill, tell=self.tell, sure=sure, about=about))  # fmt: skip

        def stop() -> None:  # first the engine's own stop, then also whatever it is waiting for
            kill.trigger("you stopped it")
            task.cancel()

        self.stop = stop
        with contextlib.suppress(NotImplementedError):  # Windows
            loop.add_signal_handler(signal.SIGINT, stop)
        try:
            return await task
        except asyncio.CancelledError:
            if not kill.stopped:
                raise
            return agent.Outcome("stopped", "", time.monotonic() - began)
        except Exception as exc:
            text = "the browser window was closed" if not self.browser.open else str(exc).split("\n")[0][:200]
            return agent.Outcome("error", text or type(exc).__name__, time.monotonic() - began)
        finally:
            self.stop = None
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(signal.SIGINT, self.quit)


def report(out: agent.Outcome) -> str:
    text = {
        "done": out.text, "asked": out.text, "needs_you": out.text, "sign_in": out.text, "declined": "Okay, I stopped there.",
        "stopped": "Stopped.", "max_turns": "I could not finish that in the steps I am allowed.",
        "timeout": "I ran out of time on that.", "stuck": "I got stuck on that.",
    }.get(out.status) or f"That did not work: {out.text}"  # fmt: skip
    return text + (" (I could not check that figure on the page.)" if out.unconfirmed else "")


async def chat(cfg: dict, request: str, voice: bool) -> int:
    async with Session(cfg) as s:
        once = bool(request)
        if not once:
            print(f"Homewing {__version__}. {HELP}")
        while True:
            if not request:
                if voice:
                    if (await read("\nPress Enter and speak, or type: ")) in ("quit", "exit"):
                        return 0
                    print("Listening...")
                    request = await listen(cfg)
                    print(f"You said: {request}" if request else "I did not hear anything.")
                else:
                    request = await read("\nYou: ")
            word = request.lower().strip(" .!")
            if word in ("quit", "exit"):
                return 0
            if word == "talk":
                print("Listening...")
                request = await listen(cfg)
                print(f"You said: {request}" if request else "I did not hear anything.")
                continue
            if word in ("good", "bad"):
                rate(s.last, word == "good")
            elif request:
                out = await s.ask(request)
                text = report(out)
                print(f"\nHomewing: {text}  ({out.seconds:.1f} s)")
                speak(text, cfg)
                if once:
                    return 0 if out.status in ("done", "asked") else 1
            request = ""


def rate(out: agent.Outcome | None, good: bool) -> None:
    if out is None or not (out.training or out.recipe):
        print("There is nothing to rate. Task memory and training data are off, or the last task was not finished.")
        return
    if out.training:
        learn.rate(out.training, good)
    if out.recipe:
        learn.trust(out.recipe) if good else learn.forget(out.recipe)
    print("Thanks. Noted on this computer.")


def ollama_models() -> list[str] | None:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as r:
            return [m["name"] for m in json.load(r)["models"]]
    except (OSError, ValueError, KeyError):
        return None


def model_state(cfg: dict) -> tuple[bool, str]:
    from freefall.config import Config

    vendor, _, name = cfg["model"].partition(":")
    if vendor in connect.SERVICES and vendor != "openai-compatible" and not connect.key_for(vendor):
        return False, f"No key for {connect.SERVICES[vendor].name}. In Terminal, set {Config().key_envs[vendor][0]}"
    if vendor != "ollama" or os.environ.get("FREEFALL_OLLAMA_BASE_URL"):
        return True, "not checked"
    models = ollama_models()
    if models is None:
        return False, "Ollama is not running. Start the Ollama app, or run: ollama serve"
    if name in models or name + ":latest" in models:
        return True, "ready"
    return False, f"The model {name} is not installed. Run: ollama pull {name}"


def status(cfg: dict) -> int:
    from freefall.audio.local_speech import is_local, problem

    ok, note = model_state(cfg)
    print(f"Model        {cfg['model']}: {note}")
    why = problem(cfg["stt"]) if is_local(cfg["stt"]) else None
    print(f"Speech       {cfg['stt']}: {'not installed. Run: homewing speech install' if why else 'ready'}")
    for key, what in settings.PERMISSIONS.items():
        print(f"{key:20} {'on ' if cfg[key] else 'off'}  {what}")
    print(f"Files        {settings.home()}")
    return 0 if ok else 1


def setup() -> int:
    """First run: say what each permission allows, and turn on only what the user agrees to."""
    try:
        cfg = settings.load()
    except ValueError:  # a damaged file is replaced
        cfg = dict(settings.DEFAULTS)
    print("Homewing works on this computer and starts with everything off. You choose what to turn on.\n")
    for key, what in settings.PERMISSIONS.items():
        cfg[key] = input(f"{what}? [y/N] ").strip().lower() in ("y", "yes")
    settings.save(cfg)
    print()
    return status(cfg)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="homewing", description="A private voice agent for your browser.")
    p.add_argument("--version", action="version", version=f"homewing {__version__}")
    sub = p.add_subparsers(dest="cmd")
    do = sub.add_parser("ask", help='do one thing: homewing ask "how tall is the Eiffel Tower on Wikipedia"')
    do.add_argument("request", nargs="+")
    sub.add_parser("chat", help="keep a window open and take requests as you type them (the default)")
    sub.add_parser("talk", help="the same, by voice")
    sub.add_parser("app")  # what the Mac app runs: see app.py
    sub.add_parser("setup", help="choose permissions and check that everything is installed")
    sub.add_parser("status", help="show the model, speech and permissions")
    for name, help_ in (("allow", "turn a permission on"), ("deny", "turn a permission off")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("permission", choices=list(settings.PERMISSIONS))
    s = sub.add_parser("set", help="change a setting, such as: homewing set model ollama:qwen3.5:9b")
    s.add_argument("key", choices=[k for k in settings.DEFAULTS if k not in settings.PERMISSIONS and k != "blocked_sites"])
    s.add_argument("value")
    s = sub.add_parser("block", help="never open a site")
    s.add_argument("site")
    s = sub.add_parser("speech", help="download, check or remove the speech model")
    s.add_argument("action", choices=["install", "status", "remove"])
    s = sub.add_parser("export", help="write your saved tasks as training data for fine-tuning")
    s.add_argument("folder")
    s.add_argument("--only-good", action="store_true", help="only tasks you marked good")
    sub.add_parser("forget", help="delete all remembered tasks and training data")
    args = p.parse_args(argv)
    try:
        if args.cmd == "setup":
            return setup()
        if args.cmd == "app":
            from . import app

            return asyncio.run(app.main())
        cfg = settings.load()
        if args.cmd in (None, "chat", "talk", "ask"):
            request = " ".join(args.request) if args.cmd == "ask" else ""
            return asyncio.run(chat(cfg, request, args.cmd == "talk"))
        if args.cmd == "status":
            return status(cfg)
        if args.cmd in ("allow", "deny"):
            cfg[args.permission] = args.cmd == "allow"
            settings.save(cfg)
            print(f"{args.permission} is now {'on' if cfg[args.permission] else 'off'}.")
        elif args.cmd == "set":
            old, new = settings.DEFAULTS[args.key], args.value
            if isinstance(old, bool):
                if new.lower() not in ON | OFF:
                    raise ValueError("Use on or off.")
                new = new.lower() in ON
            elif isinstance(old, int):
                new = int(new)
            if args.key == "model":
                agent.check_name(new)
            if args.key == "max_turns" and not 1 <= new <= 50:
                raise ValueError("Use a number from 1 to 50.")
            cfg[args.key] = new
            settings.save(cfg)
            print(f"{args.key} is now {args.value}.")
        elif args.cmd == "block":
            cfg["blocked_sites"] = sorted({*cfg["blocked_sites"], rules.site_name(args.site)})
            settings.save(cfg)
            print("Blocked: " + ", ".join(cfg["blocked_sites"]))
        elif args.cmd == "speech":
            from freefall.cli import main as engine

            return engine(["speech-model", args.action, cfg["stt"]])
        elif args.cmd == "export":
            n = learn.export(Path(args.folder).expanduser(), args.only_good)
            if not n["tasks"]:
                print("Nothing to export yet. Turn it on with: homewing allow save_training_data")
                return 1
            print(f"{n['tasks']} tasks: {n['train']} examples in train.jsonl, {n['valid']} in valid.jsonl.")
            if not n["valid"]:
                print("Trainers want a few tasks in valid.jsonl too. Save at least two tasks, better fifty or more.")
            print("They hold the text of pages you visited. Check them before you share them.")
        elif args.cmd == "forget":
            for name in ("recipes.jsonl", "training.jsonl"):
                (settings.home() / name).unlink(missing_ok=True)
            print("Forgotten.")
        return 0
    except (KeyboardInterrupt, asyncio.CancelledError):
        print()
        return 130
    except Exception as exc:  # a person reads this, so no traceback
        print(f"homewing: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}", file=sys.stderr)
        return 1
