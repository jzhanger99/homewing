"""Homewing's browser: the client side of the Freefall engine, driving its own Chrome window.

It gives the engine what the Mac app gives it: frames, a numbered table of controls, and an
executor for command lines. Controls are acted on through the page itself, not by screen position.
"""

from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit

from freefall.act.events import HeldState
from freefall.act.executor import ExecResult
from freefall.capture.ring import FrameRing
from freefall.elements import ElementStore, ElementTable, parse_table
from freefall.types import Frame

from . import rules, settings
from .instant import to_url
from .page_scripts import COLLECT, DESCRIBE, TEXT

SIZE = (1280, 800)
MAX_CONTROLS = 110
ROLES = {
    "link": "AXLink", "button": "AXButton", "tab": "AXTab", "menuitem": "AXMenuItem", "option": "AXMenuItem",
    "checkbox": "AXCheckBox", "switch": "AXCheckBox", "radio": "AXRadioButton", "select": "AXPopUpButton",
    "combobox": "AXComboBox", "field": "AXTextField", "textbox": "AXTextField", "searchbox": "AXSearchField",
}  # fmt: skip
KEYS = {
    "return": "Enter", "escape": "Escape", "tab": "Tab", "space": "Space", "up": "ArrowUp", "down": "ArrowDown",
    "left": "ArrowLeft", "right": "ArrowRight", "pageup": "PageUp", "pagedown": "PageDown", "home": "Home",
    "end": "End", "delete": "Backspace", "forwarddelete": "Delete", "cmd": "ControlOrMeta", "shift": "Shift",
    "option": "Alt", "control": "Control",
}  # fmt: skip
SIGNATURE = (
    "() => [location.href, document.readyState, document.getElementsByTagName('*').length,"
    " document.body ? document.body.innerText.length : 0].join(' ')"
)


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

    def lines(self, space: str = "pixels", limit: int = MAX_CONTROLS) -> list[str]:
        out = []
        shown = [self.infos[n]["label"] for n in list(self.elements)[:limit]]
        for n in list(self.elements)[:limit]:
            i = self.infos[n]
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
        self.more_below = self.money = self.robot = False
        self.focus: dict | None = None
        self._pw = self._ctx = self._page = None
        self._handles: dict[int, tuple] = {}
        self._signature = ""
        self._inflight: dict = {}
        self._count = 0

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        channel = self.cfg["channel"]
        try:
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(settings.home() / "browser-profile"),
                channel=None if channel == "chromium" else channel,
                headless=self.cfg["headless"],
                chromium_sandbox=True,  # Playwright turns Chrome's sandbox off by default
                viewport={"width": SIZE[0], "height": SIZE[1]},
                accept_downloads=False,
            )
        except BaseException:
            await self.close()
            raise
        self._ctx.set_default_timeout(6000)
        self._ctx.on("page", self._use)
        self._use(self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page())
        await self._ctx.route("**/*", self._guard)

    def _use(self, page) -> None:
        self._page = page
        page.on("request", self._began)
        page.on("requestfinished", lambda r: self._inflight.pop(r, None))
        page.on("requestfailed", lambda r: self._inflight.pop(r, None))
        page.on("close", lambda _: setattr(self, "_page", None) if self._page is page else None)

    async def _guard(self, route) -> None:
        """Blocked sites stay blocked however a page gets there: links, redirects and scripts included."""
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
            if ready and not loading and now - start >= least and now - still >= 0.3:
                return
            await asyncio.sleep(0.08)

    async def observe(self, full: bool = False) -> Frame:
        """Read the page: a frame, its numbered controls and its text."""
        page = await self.page()
        infos, handles, sizes = [], [], []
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
            for i, row in enumerate(rows):
                if row and len(infos) < MAX_CONTROLS:
                    info, box = tidy(row[0]), row[1]
                    x, y = max(0, box["x"] + dx), max(0, box["y"] + dy)
                    w, h = min(box["w"], SIZE[0] - x), min(box["h"], SIZE[1] - y)
                    if w >= 2 and h >= 2:
                        infos.append(info)
                        handles.append((found, i))
                        sizes.append({"x": x, "y": y, "w": w, "h": h})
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
        self.money = rules.takes_money(self.url, self.text)
        fields = [i["label"] for i in infos if i.get("editable") or i["role"] == "checkbox"]
        self.robot = rules.robot_check(self.url, self.text, fields)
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

    async def _shot(self, page) -> bytes:
        if not self.cfg["see_screen"]:
            return b""
        try:
            return await page.screenshot(type="jpeg", quality=70, scale="css", timeout=4000)
        except Exception:
            return b""

    async def _focused(self, page, table: PageTable) -> dict | None:
        """The table's element that has keyboard focus, for the safety gate."""
        for n, (found, i) in self._handles.items():
            if table.infos[n].get("editable") or table.infos[n]["role"] in ("button", "link"):
                try:
                    if await found.evaluate("(a, i) => a[i] === a[i].getRootNode().activeElement", i):
                        return table.elements[n]
                except Exception:
                    continue
        return None

    # --------------------------------------------------------------- acting
    def release_all(self) -> list:
        self.held.keys.clear()
        self.held.button = None
        return []

    async def execute(self, cmd, frame: Frame | None) -> ExecResult:
        """Run one approved command line, then look at the page again."""
        res = ExecResult(cmd)
        acts = cmd.verb in {"el_press", "el_type", "el_focus", "click", "double", "scroll", "press", "type", "open", "wait"}
        try:
            if acts:
                self._inflight.clear()
                await self._act(cmd)
            elif cmd.verb in {"move", "drag", "hold", "release", "copy"}:
                res.error = f"{cmd.verb} does not work in the browser"
        except rules.Refused as exc:
            res.error = str(exc)
        except Exception as exc:
            res.error = "it did not react. Something may cover it, so try another control" if "Timeout" in str(exc) else " ".join(str(exc).split("Call log:")[0].split())[:200] or type(exc).__name__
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
            # An earlier line of this turn changed the page. Follow the control only if it is clearly the same one.
            same = [m for m, el in (table.elements.items() if table else ())
                    if (el["role"], el.get("title"), el.get("dialog"))
                    == tuple(cmd.args["element"].get(k) for k in ("role", "title", "dialog"))]  # fmt: skip
            if len(same) != 1:
                raise rules.Refused("the page changed, so that control is no longer the same. Use the new list")
            n = same[0]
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
                await handle.click(timeout=4000)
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
            else:
                await handle.fill(a["text"])
                await handle.focus()
        elif cmd.verb in ("click", "double"):
            count = 2 if cmd.verb == "double" else a.get("count", 1)
            await page.mouse.click(a["x"], a["y"], button=a.get("button", "left"), click_count=count)
        elif cmd.verb == "scroll":
            await page.mouse.move(a["x"], a["y"])
            await page.mouse.wheel(a["dx"], a["dy"])
        elif cmd.verb == "type":
            await page.keyboard.insert_text(a["text"])
        elif cmd.verb == "press":
            keys = set(a["keys"])
            if keys == {"cmd", "["}:
                await page.go_back(wait_until="domcontentloaded", timeout=10000)
            elif keys == {"cmd", "]"}:
                await page.go_forward(wait_until="domcontentloaded", timeout=10000)
            elif keys == {"cmd", "r"}:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            elif keys == {"cmd", "l"}:
                raise rules.Refused('there is no address bar here. Use: open "address"')
            else:
                await page.keyboard.press("+".join(KEYS.get(k, k) for k in a["keys"]))
        elif cmd.verb == "wait":
            await asyncio.sleep(min(a["ms"], 5000) / 1000)

    def describe(self, n: int) -> dict:
        """What identifies a control from one visit to the next (task memory)."""
        info = self.elements.latest.infos[n]
        return {"role": info["role"], "label": info["label"], "near": info["near"]}

    @property
    def site(self) -> str:
        return urlsplit(self.url).hostname or ""
