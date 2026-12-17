"""Homewing's browser: the client side of the Freefall engine, driving its own Chrome window.

It gives the engine what the Mac app gives it: frames, a numbered table of controls, and an
executor for command lines. Controls are acted on through the page itself, not by screen position.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from freefall.act.events import HeldState
from freefall.act.executor import ExecResult
from freefall.capture.ring import FrameRing
from freefall.elements import ElementStore, ElementTable, parse_table
from freefall.types import Frame

from .instant import WEB_SEARCH
from . import rules, settings, signin
from .instant import to_url
from .page_scripts import ACTIVE, COLLECT, DESCRIBE, ITEMS, TEXT

SIZE = (1280, 800)
MAX_CONTROLS = 110
ROLES = {
    "link": "AXLink", "button": "AXButton", "tab": "AXTab", "menuitem": "AXMenuItem", "option": "AXMenuItem",
    "checkbox": "AXCheckBox", "switch": "AXCheckBox", "radio": "AXRadioButton", "select": "AXPopUpButton",
    "combobox": "AXComboBox", "field": "AXTextField", "textbox": "AXTextField", "searchbox": "AXSearchField",
}  # fmt: skip
# The only keys there are. Letters would be typing, or shortcuts that some sites use to delete and archive.
KEYS = {
    "return": "Enter", "escape": "Escape", "tab": "Tab", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft",
    "right": "ArrowRight", "pageup": "PageUp", "pagedown": "PageDown", "home": "Home", "end": "End",
}  # fmt: skip
MOVES = {("cmd", "["): "go_back", ("cmd", "]"): "go_forward", ("cmd", "r"): "reload"}
MAX_FURTHER = 40  # controls further down or up the page that fit the request
PAGING = re.compile(r"^\W*(next|previous|older|newer|more|(?:show|load|see|view) (?:more|all))\b", re.I)
SIGNATURE = (
    "() => [location.href, document.readyState, document.getElementsByTagName('*').length,"
    " document.body ? document.body.innerText.length : 0].join(' ')"
)


@contextlib.contextmanager
def own_process_group():
    """Start Playwright's helper apart from the terminal, so that Ctrl+C stops the task and not the browser."""
    real = asyncio.create_subprocess_exec
    asyncio.create_subprocess_exec = functools.partial(real, start_new_session=True) if os.name == "posix" else real
    try:
        yield
    finally:
        asyncio.create_subprocess_exec = real


def _reason(exc: Exception) -> str:
    text = " ".join(str(exc).split("Call log:")[0].split())
    if "ERR_NAME_NOT_RESOLVED" in text:
        return "there is no such site, or it is blocked"
    if "net::ERR" in text:
        return "the site cannot be reached"
    return re.sub(r"^\w+\.\w+: ", "", text)[:200]


def tidy(info: dict) -> dict:
    """What a page says about a control, cleaned, with private values dropped."""
    for key in ("label", "near", "dialog", "value"):
        info[key] = " ".join(rules.clean(info.get(key) or "").split())
    info["also"] = [rules.clean(a) for a in info.get("also") or []]
    info["select"] = [rules.clean(o) for o in info["select"]] if info.get("select") else None
    if rules.is_secret(info) or rules.has_card(info["value"]):
        info["secret"], info["value"] = True, ""
    return info


class PageTable(ElementTable):
    """Freefall's element table, written the way a small model reads best: no positions, but the row and options."""

    infos: dict[int, dict]

    def lines(self, space: str = "pixels", limit: int = MAX_CONTROLS + MAX_FURTHER) -> list[str]:
        out, away = [], False
        shown = [self.infos[n]["label"] for n in list(self.elements)[:limit]]
        for n in list(self.elements)[:limit]:
            i = self.infos[n]
            if i["away"] and not away:
                away = True
                out.append("Elsewhere on this page:")
            line = f'#{n} {i["role"]} "{i["label"]}"'
            if i["near"] and i["near"] != i["label"] and (not i["label"] or shown.count(i["label"]) > 1):
                line += f' in "{i["near"]}"'
            if i.get("secret"):
                line += " (private: the user fills this in)"
            elif i["value"]:
                line += f' = "{i["value"]}"'
            if i["role"] in ("checkbox", "radio", "switch"):
                line += " (on)" if i.get("checked") else " (off)"
            if i["select"]:
                line += " options: " + ", ".join(i["select"][:12])
            out.append(line)
        return out


def axlike(n: int, info: dict, box: dict) -> dict:
    """A control in the shape Freefall's table and safety gate read."""
    role = ROLES.get(info["role"], "AXButton")
    if role == "AXTextField" and info.get("search"):
        role = "AXSearchField"
    other = " / ".join(a for a in info["also"] if a != info["label"])
    return {"n": n, "role": role, "title": info["label"], "help": other, "value": info["value"],
            "dialog": info["dialog"], **{k: round(v) for k, v in box.items()}}  # fmt: skip


class Browser:
    """The ring, the element store and the executor of one Homewing window."""

    def __init__(self, cfg: dict, clock, killswitch):
        self.cfg, self.clock, self.killswitch = cfg, clock, killswitch
        self.ring, self.elements, self.held = FrameRing(8), ElementStore(), HeldState()
        self.text = self.title = self.url = ""
        self.more_below = self.money = self.robot = self.signed_out = self.sign_in_page = False
        self.focus: dict | None = None
        self._pw = self._ctx = self._page = None
        self._handles: dict[int, tuple] = {}
        self._signature = ""
        self.wanted: set[str] = set()  # words of the request: controls elsewhere on the page with these are listed too
        self.choose = None  # picks the item the request means from the page's main list: (items) -> {"says", "href"} or None
        self.pick: dict | None = None
        self.missing = False  # the site said that there is no page at this address
        self._status: dict[str, int] = {}
        self.after_sign_in = False  # many banks forget the user when a browser ends, unless it takes up where it left off
        self.ask = None  # asks the user about a question the page put up: async (message) -> bool
        self._refused = ""  # the page's question that was answered with no
        self._inflight: dict = {}
        self._count = 0

    async def playing(self) -> bool:
        """Whether a page makes sound right now: what a video says must not count as a request."""
        for page in self._ctx.pages if self._ctx else []:
            for frame in page.frames:
                try:
                    if await asyncio.wait_for(frame.evaluate(
                        "[...document.querySelectorAll('video,audio')].some(m => !m.paused && !m.ended && !m.muted && m.volume > 0)"), 1):  # fmt: skip
                        return True
                except Exception:  # a frame that is loading or gone
                    continue
        return False

    # ------------------------------------------------------------ lifecycle
    @property
    def profile(self) -> Path:
        channel = self.cfg["channel"]
        return settings.home() / ("browser-profile" if channel == "chrome" else f"browser-profile-{channel}")  # a profile fits one browser

    @property
    def _args(self) -> list[str]:
        """Chrome itself cannot find a blocked site, whatever leads there: redirects, frames and scripts included."""
        blocked = ", ".join(f"MAP {s} ~NOTFOUND, MAP *.{s} ~NOTFOUND" for s in self.cfg["blocked_sites"])
        return [f"--host-resolver-rules={blocked}"] if blocked else []

    async def sign_in(self, url: str) -> signin.Window:
        """Close this window, and open a normal one in which the user signs in. It is not controlled or read."""
        rules.check_url(url, self.cfg["blocked_sites"])
        if not self.program:
            raise RuntimeError("Google Chrome was not found, so there is no window to sign in with.")
        await self.close()
        return signin.Window(self.program, self.profile, url, self._args)

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        with own_process_group():
            self._pw = await async_playwright().start()
        channel = self.cfg["channel"]
        await signin.end_left_over(self.profile)
        try:
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(self.profile),
                channel=None if channel == "chromium" else channel,
                headless=self.cfg["headless"],
                chromium_sandbox=True,  # Playwright turns Chrome's sandbox off by default
                viewport={"width": SIZE[0], "height": SIZE[1]},
                accept_downloads=False,
                handle_sigint=False,
                args=[*self._args, *(["--restore-last-session"] if self.after_sign_in else [])],
            )
        except BaseException as exc:
            await self.close()
            said = str(exc).lower()
            if "already in use" in said or "processsingleton" in said or "existing browser session" in said:
                raise RuntimeError("Homewing is already open. Close the other one first.") from exc
            if "is not found" in said or "executable doesn't exist" in said:
                raise RuntimeError("Google Chrome was not found. Install it, or use Chromium: playwright install chromium, then homewing set channel chromium") from exc
            raise
        self.program = signin.program(channel, self._pw.chromium.executable_path)
        self._ctx.set_default_timeout(6000)
        self._ctx.on("page", self._use)
        self._ctx.on("close", lambda _: setattr(self, "_ctx", None))
        if self.after_sign_in:  # what the user had open in that window is not part of the task
            fresh = await self._ctx.new_page()
            for page in [p for p in self._ctx.pages if p is not fresh]:
                await page.close()
            self._use(fresh)
        else:
            self._use(self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page())
        await self._ctx.route("**/*", self._guard)

    async def show(self, url: str) -> None:
        with contextlib.suppress(Exception):
            rules.check_url(url, self.cfg["blocked_sites"])
            await (await self.page()).goto(url, wait_until="domcontentloaded")
            await self.settle()
            await self.observe()

    def _use(self, page) -> None:
        self._page = page
        page.on("request", self._began)
        page.on("dialog", self._dialog)
        page.on("response", self._answered)
        page.on("requestfinished", lambda r: self._inflight.pop(r, None))
        page.on("requestfailed", lambda r: self._inflight.pop(r, None))
        page.on("close", lambda _: setattr(self, "_page", None) if self._page is page else None)

    @property
    def open(self) -> bool:
        return self._ctx is not None

    async def _dialog(self, dialog) -> None:
        """A site's own "Are you sure?" box. The user answers it, not the model."""
        message = " ".join(rules.clean(dialog.message, 300).split())
        yes = dialog.type in ("alert", "beforeunload")
        if dialog.type == "confirm" and self.ask:
            yes = await self.ask(message)
        if not yes:
            self._refused = f'the page asked "{message}" and the answer was no'
        with contextlib.suppress(Exception):
            await (dialog.accept() if yes else dialog.dismiss())

    async def _guard(self, route) -> None:
        """Refuse addresses that may not be opened. Redirects do not pass here: Chrome and observe() stop those."""
        request = route.request
        if request.is_navigation_request():
            try:
                rules.check_url(request.url, self.cfg["blocked_sites"])
            except rules.Refused:
                if request.url.startswith("http"):
                    await route.abort()
                    return
        await route.continue_()

    def _began(self, request) -> None:
        if request.resource_type in ("document", "xhr", "fetch"):
            self._inflight[request] = time.monotonic()

    def _answered(self, response) -> None:
        with contextlib.suppress(Exception):  # a request from a worker has no frame
            if response.request.is_navigation_request() and response.frame.parent_frame is None:
                self._status[response.url.split("#")[0]] = response.status

    async def page(self):
        if self._page is None or self._page.is_closed():
            pages = self._ctx.pages
            if pages:
                self._page = pages[-1]
            else:
                self._use(await self._ctx.new_page())
        return self._page

    async def close(self) -> None:
        for thing, stop in ((self._ctx, "close"), (self._pw, "stop")):
            try:
                if thing:
                    await getattr(thing, stop)()
            except Exception:
                pass
        self._pw = self._ctx = self._page = None

    # -------------------------------------------------------------- reading
    async def settle(self, least: float = 0.25, most: float = 5.0) -> None:
        """Wait until the page has stopped loading and changing.

        Real sites answer a click at once and fill in the content later, so a page counts as ready only when it
        held still for a moment with no recent request open. Long-running connections do not hold it up."""
        page = await self.page()
        start = time.monotonic()
        last, still = None, start
        while (now := time.monotonic()) - start < most and not self.killswitch.stopped:
            try:
                async with asyncio.timeout(2):
                    sign = await page.evaluate(SIGNATURE)
            except Exception:  # between two pages
                sign = None
            if sign is None or sign != last:
                last, still = sign, now
            loading = any(now - t < 2.5 for t in self._inflight.values())
            ready = sign is not None and " loading " not in sign
            if sign and page.url.startswith(WEB_SEARCH) and now - start < 4:
                there = int(sign.rsplit(" ", 1)[1]) > 1500  # the results come after the rest of the page, and maps and pictures after them
                ready, loading = ready and there, loading and now - start < 1.2
            if ready and not loading and now - start >= least and now - still >= 0.3:
                return
            await asyncio.sleep(0.08)

    async def observe(self, full: bool = False) -> Frame:
        """Read the page: a frame, its numbered controls and its text."""
        page = await self.page()
        try:
            if page.url.startswith("http"):
                rules.check_url(page.url, self.cfg["blocked_sites"])
        except rules.Refused:
            await page.goto("about:blank")  # a redirect led here: leave without reading anything
        self.pick = None
        if self.choose:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3):
                    items = await page.evaluate(ITEMS)
                self.pick = self.choose([{k: rules.clean(v) for k, v in i.items()} for i in items])
        infos, handles, sizes = [], [], []
        further: list[tuple] = []
        for frame in page.frames[:6]:
            try:
                async with asyncio.timeout(4):
                    if frame.url.startswith("http"):
                        rules.check_url(frame.url, self.cfg["blocked_sites"])
                    found = await frame.evaluate_handle(COLLECT)
                    rows = await found.evaluate(
                        f"a => a.map(el => {{ const d = ({DESCRIBE})(el), r = el.getBoundingClientRect();"
                        " return d && [d, {x: r.x, y: r.y, w: r.width, h: r.height}] })"
                    )
                    dx = dy = 0
                    if frame.parent_frame:
                        box = await (await frame.frame_element()).bounding_box()
                        if not box:
                            continue
                        dx, dy = box["x"], box["y"]
            except Exception:  # blocked, or it went away while loading
                continue
            links: dict[str, str] = {}  # a card often links its picture and its title to the same place: list one
            for i, row in enumerate(rows):
                if row:
                    info, box = tidy(row[0]), row[1]
                    info["site"] = urlsplit(frame.url).hostname or ""
                    if info["role"] == "link" and info["label"]:
                        name, before = info["label"].rstrip(".… "), links.get(info["href"])
                        if before and before.startswith(name):
                            continue
                        links[info["href"]] = info["label"]
                    info["away"] = not -box["h"] < box["y"] + dy < SIZE[1]
                    if info["away"]:
                        further.append((info, (found, i)))
                        continue
                    if len(infos) >= MAX_CONTROLS:
                        continue
                    x, y = max(0, box["x"] + dx), max(0, box["y"] + dy)
                    w, h = min(box["w"], SIZE[0] - x), min(box["h"], SIZE[1] - y)
                    if w >= 2 and h >= 2:
                        infos.append(info)
                        handles.append((found, i))
                        sizes.append({"x": x, "y": y, "w": w, "h": h})
        for info, handle in sorted(further, key=lambda f: -self._fits(f[0]))[:MAX_FURTHER]:
            if self._fits(info):
                infos.append(info)
                handles.append(handle)
                sizes.append({"x": 0, "y": 0, "w": 2, "h": 2})  # nothing here goes by position
        try:
            async with asyncio.timeout(5):
                self.text = rules.clean(await page.evaluate(TEXT, True))
                self.title = rules.clean(await page.title(), 120)
                self.more_below = await page.evaluate(
                    "() => { const e = document.scrollingElement;"
                    " return !!e && e.scrollHeight - e.scrollTop - e.clientHeight > 40 }"
                )
        except Exception:
            self.text, self.title, self.more_below = "", "", False
        self.url = page.url
        self.missing = self._status.get(self.url.split("#")[0]) in (404, 410)
        self.money = rules.takes_money(self.url, self.text)
        fields = [i["label"] for i in infos if i.get("editable") or i["role"] == "checkbox"]
        self.robot = rules.robot_check(self.url, self.text, fields)
        self.signed_out = rules.signed_out(self.url, [i["label"] for i in infos if i["role"] in ("link", "button")])
        # a page that is there to sign in, not one that only has a link for it
        self.sign_in_page = rules.sign_in_page(self.url) or self.signed_out and any(i.get("editable") and re.search(r"pass.?(?:word|code)", i["label"], re.I) for i in infos)
        shot = await self._shot(page)
        self._count += 1
        data = {
            "table": f"t{self._count}", "frame_seq": self._count, "frame": list(SIZE),
            "elements": [axlike(n, info, box) for n, (info, box) in enumerate(zip(infos, sizes), 1)],
        }  # fmt: skip
        table = parse_table(data)
        table.__class__ = PageTable
        table.infos = {n: infos[n - 1] for n in table.elements}
        self._handles = {n: handles[n - 1] for n in table.elements}
        self.focus = await self._focused(page, table)
        sign = "\n".join([self.url, self.text, *table.lines()])
        changed, self._signature = sign != self._signature, sign
        self.elements.put(table)
        return self.ring.push(Frame(shot, *SIZE, t=self.clock.now(), changed=changed), seq=self._count)

    def _fits(self, info: dict) -> float:
        """How well a control that is not on screen fits the request."""
        if self.pick and self.pick["href"] and info.get("href") == self.pick["href"]:
            return 9
        words = {w[:6] for w in re.findall(r"[^\W_]{2,}", info["label"].lower())}
        hits = len(words & {w[:6] for w in self.wanted})
        return hits / (1 + len(words)) ** 0.5 if hits else 0.1 if PAGING.search(info["label"]) else 0

    async def _shot(self, page) -> bytes:
        if not self.cfg["see_screen"]:
            return b""
        try:
            return await page.screenshot(type="jpeg", quality=70, scale="css", timeout=4000)
        except Exception:
            return b""

    async def _focused(self, page, table: PageTable) -> dict | None:
        """The table's element that has keyboard focus, for the safety gate."""
        for found in {id(f): f for f, _ in self._handles.values()}.values():  # one list for each frame
            try:
                at = await found.evaluate("a => a.findIndex(el => el === el.getRootNode().activeElement)")
            except Exception:
                continue
            for n, (f, i) in self._handles.items():
                if f is found and i == at and (table.infos[n].get("editable") or table.infos[n]["role"] in ("button", "link")):
                    return table.elements[n]
        return None

    # --------------------------------------------------------------- acting
    def release_all(self) -> list:
        self.held.keys.clear()
        self.held.button = None
        return []

    async def execute(self, cmd, frame: Frame | None) -> ExecResult:
        """Run one approved command line, then look at the page again."""
        res = ExecResult(cmd)
        acts = cmd.verb in {"el_press", "el_type", "el_focus", "scroll", "press", "type", "open", "wait"}
        try:
            if acts:
                self._inflight.clear()
                self._refused = ""
                await self._act(cmd)
                res.error = self._refused or None
            elif cmd.verb in {"click", "double", "move", "drag", "hold", "release", "copy"}:
                res.error = "that does not work here. Use: press #N"
        except rules.Refused as exc:
            res.error = str(exc)
        except Exception as exc:
            res.error = "it did not react. Something may cover it, so try another control" if "Timeout" in str(exc) else _reason(exc) or type(exc).__name__
        res.posted_t = self.clock.now()
        res.injected = acts and res.error is None
        if acts:
            await self.settle(0.35 if cmd.verb in ("el_press", "click", "press", "open") else 0.1)
            await self.observe()
        return res

    async def _live(self, cmd):
        """The control a line names, if it is still the one the model saw."""
        table, n = self.elements.latest, cmd.args["el"]
        if table is None or table.table != cmd.args.get("table"):
            raise rules.Refused("the page changed, so that control is no longer the same. Use the new list")
        found, i = self._handles[n]
        handle = (await found.evaluate_handle("(a, i) => a[i]", i)).as_element()
        info = await handle.evaluate(DESCRIBE) if handle else None
        if not info:
            raise rules.Refused("that control is gone. Use the new list")
        info, seen = tidy(info), table.infos[n]
        if (info["role"], info["label"], info["dialog"]) != (seen["role"], seen["label"], seen["dialog"]):
            raise rules.Refused("that control just changed its name. Use the new list")
        return handle, info

    async def _act(self, cmd) -> None:
        page, a = await self.page(), cmd.args
        if cmd.verb == "open":
            url = rules.check_url(to_url(a["text"]), self.cfg["blocked_sites"])
            if not self.cfg["headless"]:
                await page.bring_to_front()
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        elif cmd.verb in ("el_press", "el_focus"):
            handle, info = await self._live(cmd)
            if cmd.verb == "el_focus" or info.get("editable"):
                await handle.focus()
            elif info["select"]:
                raise rules.Refused(f'this is a menu. Choose an option with: type #{a["el"]} "option"')
            else:
                await handle.click(trial=True, timeout=4000)
                await handle.click(timeout=120000)  # the page may put up a question that the user has to answer
        elif cmd.verb == "el_type":
            handle, info = await self._live(cmd)
            if info.get("secret"):
                raise rules.Refused("this is a private field. The user has to fill it in")
            if info["select"]:
                wanted = a["text"].strip().lower()
                options = [o for o in info["select"] if o.lower() == wanted]
                options = options or [o for o in info["select"] if wanted in o.lower()]
                if len(options) != 1:
                    raise rules.Refused("there is no such option")
                await handle.select_option(label=options[0])
            elif not info.get("editable"):
                raise rules.Refused(f'this is a {info["role"]}, not a field. To use it: press #{a["el"]}. To tell the user something: answer "..."')
            elif rules.has_card(a["text"]):
                raise rules.Refused("Homewing never types card numbers. The user does that")
            else:
                await handle.fill(a["text"])
                await handle.focus()
        elif cmd.verb == "scroll":
            await page.mouse.move(a["x"], a["y"])
            await page.mouse.wheel(a["dx"], a["dy"])
        elif cmd.verb == "type":
            await self._may_type(page, a["text"])
            await page.keyboard.insert_text(a["text"])
        elif cmd.verb == "press":
            keys = tuple(a["keys"])
            if keys in MOVES:
                await getattr(page, MOVES[keys])(wait_until="domcontentloaded", timeout=12000)
            elif len(keys) == 1 and keys[0] in KEYS:
                await page.keyboard.press(KEYS[keys[0]])
            else:
                raise rules.Refused('that key is not available. To write text: type #N "text". To go somewhere: open "address"')
        elif cmd.verb == "wait":
            await asyncio.sleep(min(a["ms"], 5000) / 1000)

    async def _may_type(self, page, text: str) -> None:
        """Look at the field that really has the keyboard, at the last moment, wherever it is on the page."""
        frame = page.main_frame
        for _ in range(8):
            handle = (await frame.evaluate_handle(ACTIVE)).as_element()
            inner = await handle.content_frame() if handle else None
            if inner is None:
                break
            frame = inner
        info = await handle.evaluate(DESCRIBE) if handle else None
        if not info or not info.get("editable"):
            raise rules.Refused('no field is in use. Name it: type #N "text"')
        if tidy(info).get("secret"):
            raise rules.Refused("this is a private field. The user has to fill it in")
        there = await handle.evaluate("el => String(el.value ?? el.innerText ?? '')")
        if rules.has_card(there + text) or rules.has_card(text + there):
            raise rules.Refused("Homewing never types card numbers. The user does that")

    def describe(self, n: int) -> dict:
        """What identifies a control from one visit to the next (task memory)."""
        info = self.elements.latest.infos[n]
        return {"role": info["role"], "label": info["label"], "near": info["near"]}

    @property
    def site(self) -> str:
        return urlsplit(self.url).hostname or ""
