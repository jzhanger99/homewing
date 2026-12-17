"""A normal browser window in which the user signs in to a site.

Nothing controls this window: Homewing cannot see it, click in it or read what is typed there. It uses the same profile as
Homewing's browser, so the site knows the user there afterwards. Homewing's own window is closed meanwhile, because a
profile fits one browser at a time."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path


def windows(pid: int) -> dict[int, bool] | None:
    """A program's windows by number, and whether each is on the screen. None where that cannot be told."""
    if sys.platform != "darwin":
        return None
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    except OSError:
        return None
    ref = ctypes.c_void_p
    cg.CGWindowListCopyWindowInfo.restype, cg.CGWindowListCopyWindowInfo.argtypes = ref, [ctypes.c_uint32, ctypes.c_uint32]
    cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [ref]
    cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = ref, [ref, ctypes.c_long]
    cf.CFDictionaryGetValue.restype, cf.CFDictionaryGetValue.argtypes = ref, [ref, ref]
    cf.CFNumberGetValue.argtypes, cf.CFRelease.argtypes = [ref, ctypes.c_int, ref], [ref]

    def number(row, name: str) -> float:
        out = ctypes.c_double()
        value = cf.CFDictionaryGetValue(row, ref.in_dll(cg, name))
        return out.value if value and cf.CFNumberGetValue(value, 13, ctypes.byref(out)) else -1  # 13: a double

    if not (rows := cg.CGWindowListCopyWindowInfo(0, 0)):
        return None
    try:
        found = [cf.CFArrayGetValueAtIndex(rows, i) for i in range(cf.CFArrayGetCount(rows))]
        return {int(number(r, "kCGWindowNumber")): bool(cf.CFDictionaryGetValue(r, ref.in_dll(cg, "kCGWindowIsOnscreen")))
                for r in found if number(r, "kCGWindowOwnerPID") == pid and number(r, "kCGWindowLayer") == 0}  # fmt: skip
    finally:
        cf.CFRelease(rows)


def program(channel: str, own: str) -> str:
    """The browser itself. `own` is the one that Playwright brought."""
    if channel == "chromium":
        return own
    mac = "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    places = [Path("/") / mac, Path.home() / mac, Path("/opt/google/chrome/chrome")]
    places += [Path(os.environ[k]) / "Google/Chrome/Application/chrome.exe" for k in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)") if os.environ.get(k)]
    found = next(filter(None, map(shutil.which, ("google-chrome", "google-chrome-stable", "chrome"))), "")
    return found or next((str(p) for p in places if p.exists()), "")


def _keep_no_passwords(profile: Path) -> None:
    """Stop this browser from offering to save the password: Homewing's profile is not a place for one."""
    path = profile / "Default" / "Preferences"
    with contextlib.suppress(OSError, ValueError):
        prefs = json.loads(path.read_text()) if path.exists() else {}
        prefs["credentials_enable_service"] = False
        prefs.setdefault("profile", {})["password_manager_enabled"] = False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(prefs))


LEFT = "homewing-sign-in.pid"


def everyday(url: str) -> bool:
    """Show a page in the browser that the user uses every day. Homewing cannot see or control anything there."""
    try:
        if sys.platform == "darwin":
            return subprocess.run(["/usr/bin/open", url], capture_output=True, timeout=15).returncode == 0
        return webbrowser.open(url)
    except (OSError, subprocess.SubprocessError, webbrowser.Error):
        return False


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


async def end_left_over(profile: Path) -> bool:
    """After a crash, a sign-in window may still hold the profile. True if there was one, which is ended now."""
    try:
        pid, *owner = map(int, (profile / LEFT).read_text().split())
        if owner and owner[0] != os.getpid() and _runs(owner[0]):
            raise RuntimeError("Homewing is already open. Close the other one first.")
        (profile / LEFT).unlink()
        what = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5).stdout
        if f"--user-data-dir={profile}" not in what:  # the number belongs to another program by now
            return False
        os.kill(pid, 15)
        for _ in range(50):
            await asyncio.sleep(0.1)
            os.kill(pid, 0)
        return False
    except ProcessLookupError:
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


class Window:
    def __init__(self, browser: str, profile: Path, url: str, args: list[str] = []):  # noqa: B006
        _keep_no_passwords(profile)
        # The two about keys match how Homewing's browser stores cookies. Otherwise it could not read them afterwards.
        self.app = subprocess.Popen(
            [browser, f"--user-data-dir={profile}", "--use-mock-keychain", "--password-store=basic", "--no-first-run",
             "--no-default-browser-check", "--new-window", *args, url],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")  # fmt: skip
        (profile / LEFT).write_text(f"{self.app.pid} {os.getpid()}")
        self.profile = profile
        self.ended = asyncio.Event()  # the user said that they are done, or stopped it

    async def closed(self, most: float = 900) -> None:
        """Wait until the user has closed the window, then end the browser, which saves the sign-in."""
        # Chrome also has hidden windows of its own. One that was on the screen and no longer exists was closed by the
        # user; a minimised one still exists.
        shown: set[int] = set()
        gone = 0
        try:
            async with asyncio.timeout(most):
                while self.app.poll() is None and not self.ended.is_set() and gone < 3:
                    now = await asyncio.to_thread(windows, self.app.pid)
                    if now is not None:
                        shown |= {n for n, visible in now.items() if visible}
                        gone = gone + 1 if shown and not shown & now.keys() else 0  # a site may close one and open the next
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.ended.wait(), 0.5)
        except TimeoutError:
            pass
        finally:
            if self.app.poll() is None:
                self.app.terminate()
            for _ in range(50):
                if self.app.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            else:
                self.app.kill()
            (self.profile / LEFT).unlink(missing_ok=True)
