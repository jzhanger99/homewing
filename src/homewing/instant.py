"""Instant steps: requests whose first step is plain from the words, done without asking the model.

`steps()` returns the steps and whether they are the whole request. "Open YouTube and search for jazz" is complete;
"look up Ada Lovelace on Wikipedia and tell me who her father was" gets a head start, and the model does the rest.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus

WEB_SEARCH = "https://duckduckgo.com/?q="
SITES = {
    "youtube": "youtube.com", "gmail": "mail.google.com", "google": "google.com", "github": "github.com",
    "reddit": "reddit.com", "twitter": "x.com", "wikipedia": "en.wikipedia.org", "amazon": "amazon.com",
    "google maps": "google.com/maps", "google docs": "docs.google.com", "google drive": "drive.google.com",
    "google calendar": "calendar.google.com", "hacker news": "news.ycombinator.com",
}  # fmt: skip

SEARCH = {
    "google": "https://www.google.com/search?q=", "youtube": "https://www.youtube.com/results?search_query=",
    "amazon": "https://www.amazon.com/s?k=", "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
    "github": "https://github.com/search?q=", "reddit": "https://www.reddit.com/search/?q=",
    "google maps": "https://www.google.com/maps/search/",
}  # fmt: skip
_ON = "|".join(sorted(SEARCH, key=len, reverse=True))
_SITE = "|".join(sorted(map(re.escape, SITES), key=len, reverse=True))
_POLITE = re.compile(r"^(?:(?:hey|ok|okay|please|can you|could you|would you|will you|now|just|homewing)[\s,]+)+|[\s,]+(?:please|for me)$", re.I)
_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and then\s+|\s+then\s+|\s+and\s+)(?=(?:open|go|visit|search|look|find|tell|say|play|click|press|show|give|read|"
                    r"what|who|when|where|how|which|check|see|add|type|write|change|turn|scroll|pick|choose|select|sort|get|let|delete|remove|buy|send|book|order|tick|fill|count|compare|sign|log|put|post|use|start|watch)\b)", re.I)  # fmt: skip
FIRST_VIDEO = "first video"  # the press is worked out once the results are on show
_ADDRESS = r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:/\S*)?"
NAV = {"go back": "press cmd+[", "back": "press cmd+[", "go forward": "press cmd+]", "reload": "press cmd+r", "refresh": "press cmd+r",
       "scroll down": "press pagedown", "scroll up": "press pageup", "page down": "press pagedown", "page up": "press pageup"}  # fmt: skip


def to_url(text: str) -> str:
    """`github.com`, a full address or a well-known name as an address; anything else is searched for."""
    text = text.strip()
    if text.lower() in SITES:
        return "https://" + SITES[text.lower()]
    if m := re.fullmatch(rf"(.+?),? (?:on |in )?({_ON})", text, re.I):
        return SEARCH[m[2].lower()] + quote_plus(m[1])  # "Marie Curie Wikipedia"
    if m := re.fullmatch(r"(wikipedia|youtube|github|reddit|google maps)[: ]+(?:for |search )?(.+)", text, re.I):
        return SEARCH[m[1].lower()] + quote_plus(m[2])  # "Wikipedia Norway population"
    if re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)\S", text, re.I):
        return text  # the gate refuses every scheme but http and https
    if re.match(r"^(localhost|[\w-]+(\.[\w-]+)+)(:\d+)?([/?#]\S*)?$", text):
        return ("http://" if text.startswith(("localhost", "127.")) else "https://") + text
    return WEB_SEARCH + quote_plus(text)


def _one(text: str) -> tuple[str, str] | None:
    """(kind, what) for one plain instruction: an address to open, a search or a key."""
    text = text.strip(" .!?")
    while text != (text := _POLITE.sub("", text).strip()):
        pass
    if re.fullmatch(r"(?:play|open|start|watch|click|click on) (?:the )?(?:first|top) (?:video|one|result)", text, re.I):
        return "video", ""
    if text.lower() in NAV:
        return "line", NAV[text.lower()]
    if m := re.fullmatch(rf"(?:open|go to|visit|launch|start|bring up|show me|on|check)\s+(?:the |my )?({_ADDRESS})", text, re.I):
        return "open", m[1]
    if m := re.fullmatch(rf"(?:open|go to|visit|launch|start|bring up|show me|on|check|use)\s+(?:the |my )?({_SITE})(?: website| site)?", text, re.I):
        return "open", "https://" + SITES[m[1].lower()]
    if m := re.fullmatch(rf"(?:search|look up|look on|google)(?: the web| online)?(?: (?:on )?({_ON}))? for (.+?)(?: on ({_ON}))?", text, re.I):
        return "search " + (m[1] or m[3] or "").lower(), m[2]
    if m := re.fullmatch(r"(?:(?:show me|find|get|give me|open) )?(?:the )?(?:way|route|directions?) from (.+?) to (.+?)(?: on google maps)?", text, re.I):
        return "open", f"https://www.google.com/maps/dir/{quote_plus(m[1])}/{quote_plus(m[2])}/"
    if m := re.fullmatch(rf"(?:find|show me|look for) (.+?) on ({_ON})", text, re.I):
        return "search " + m[2].lower(), m[1]
    if m := re.fullmatch(rf"(?:look up|google|search) (.+?)(?: (?:on|in) ({_ON}))?", text, re.I):
        return "search " + (m[2] or "").lower(), m[1]
    return None


_PAIR = re.compile(r"^(?:which|what|who)\b[^,]*,(?: according to wikipedia,)? (?:the )?([^,]+?) or (?:the )?([^,?]+?)(?:,? (?:according to|on) wikipedia)?[?.! ]*$", re.I)


def pair(request: str) -> tuple[str, str] | None:
    """The two things that a request wants compared by their Wikipedia pages."""
    m = _PAIR.match(request.strip()) if "wikipedia" in request.lower() else None
    return (m[1].strip(), m[2].strip()) if m else None


_ASKS = re.compile(r"^(?:(?:tell me|find out|check|do you know|i want to know|show me|get me)\s+)?(?:(?:what|who|when|where|which|how|is|are|does|did|was|were|will)(?:'s|\b)"
                   r"|(?:the )?(?:weather|forecast|news|score)\b)(?! about\b)", re.I)  # fmt: skip
# Words that point at the open page, at what was said before, or at the user.
_POINTS = re.compile(r"\b(?:this|that|here|there|it|its|these|those|them|they|their|he|she|him|his|her|page|site|website|tab|my|mine|i|me|you|your|we|our|listed|above|below)\b", re.I)
_TOPIC = re.compile(r"\b(?:weather|forecast|temperature|news|score|stock price|exchange rate|population|capital of|president of|time is it in|time in)\b", re.I)
_NAME = re.compile(r"\b[A-Z0-9][\w'’.-]*(?: (?:(?:of|the|de|la|van|von|and) )?[A-Z0-9][\w'’.-]*)*")
_DATES = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|january|february|march|april|may|june|july|august|september|october|november|december"
_NO_NAME = re.compile(rf"[\d\W]*(?:[ap]\.?m|{_DATES})?[\d\W]*|[A-Z]{{2,4}}", re.I)
_PLACE = rf"(?:the )?(?!(?:{_DATES}|celsius|fahrenheit)\b)(?-i:[A-Z])[\w'’.-]*"
# Questions about the world at large, which mean the same whatever page is open. Nothing in them is about the user.
_PUBLIC = re.compile(
    rf"\b(?:weather|forecast|temperature)\b.{{0,25}}? (?:in|for) {_PLACE}|\btime is it in {_PLACE}"
    rf"|^who (?:wrote|directed|painted|composed|invented|discovered) {_PLACE}"
    rf"|\b(?:capital|population|president|prime minister|ceo) of {_PLACE}|^what(?:'s| is) the (?:latest )?news (?:about|on) (?-i:[A-Z]{{3,}})\b|^who won the {_PLACE}.* (?:in|of) \d{{4}}$|^how (?:high|tall|deep|long|old|far) is {_PLACE}", re.I)  # fmt: skip
_PRIVATE = re.compile(r"\b(?:e-?mails?|mails?|inbox|messages?|repl(?:y|ied)|said|say|wrote to|meetings?|appointments?|orders?|payments?|paid|transfers?|invoices?|account|password|results? (?:from|of))\b|\d{6,}", re.I)


def question(request: str, page: str = "", free: bool = True, before: bool = False) -> str:
    """Where to look for the answer to a question that has nothing to do with the open page, else nothing.

    Without this the model first has to read that page, which is slow, and it may even answer from it. A wrong guess
    would send a question about the user's own mail to a search site. So with a page of any kind open, only questions
    about the world at large go there at once. `free`: no page is open, or only search results. `before`: something was
    said before, which a question without a name may follow up on."""
    text = request.strip(" .!?")
    while text != (text := _POLITE.sub("", text).strip()):
        pass
    if not _ASKS.match(text) or len(_SPLIT.split(text)) > 1 or pair(request) or len(text.split()) > 25 or _PRIVATE.search(text):
        return ""
    wiki = re.compile(r",?\s*\b(?:according to|on|in|from) wikipedia\b,?\s*", re.I)
    about = " ".join(wiki.sub(" ", text).split())
    rest = re.sub(r"^(?:tell me|show me|get me)\s+", "", about, flags=re.I)
    if _POINTS.search(rest) and not re.search(r"\btime is it in\b", rest, re.I) or re.search(rf"{_ADDRESS}", rest) or re.search(rf"\b(?:{_SITE})\b", rest, re.I):
        return ""
    names = [n for n in _NAME.findall(re.sub(r"^\S+\s*", "", rest)) if not _NO_NAME.fullmatch(n)]
    if not (_PUBLIC.search(rest) or wiki.search(text) and names or free and (names or not page.strip() and not before)):
        return ""
    marks = [re.sub(r"^the ", "", n, flags=re.I) for n in names] + _TOPIC.findall(rest)
    if page.strip() and all(re.search(rf"\b{re.escape(m)}\b", page, re.I) for m in marks):  # it may be about the page
        return ""
    if wiki.search(text):
        return SEARCH["wikipedia"] + quote_plus(names[0]) if len(names) == 1 else ""
    return WEB_SEARCH + quote_plus(rest)


def steps(request: str) -> tuple[list[str], bool]:
    """Command lines to run at once, and whether they finish the request."""
    if two := pair(request):
        return [f'open "{SEARCH["wikipedia"]}{quote_plus(name)}"' for name in two], False
    out: list[str] = []
    site = ""
    parts = _SPLIT.split(request.strip())
    for part in parts:
        step = _one(part)
        if step is None:
            return out, False
        kind, what = step
        if kind == "video":
            if not (out and "youtube.com/results" in out[-1]):
                return out, False
            out.append(FIRST_VIDEO)
            continue
        if kind == "line":
            out.append(what)
            continue
        if kind == "open":
            url = what if "://" in what else "https://" + what
            site = next((s for s in SEARCH if url.rstrip("/") == "https://" + SITES[s]), "other")
            if out and out[-1].startswith("open"):
                out.pop()
        else:
            where = kind.removeprefix("search ").strip()
            if not where and site == "other":
                return out, False  # "open example.com and search for socks" means search there
            if re.match(r"(?:it|that|this|them|these|those)\b", what, re.I):
                return out, False
            site = where or site
            url = SEARCH.get(site, WEB_SEARCH) + quote_plus(what)
            if out and out[-1].startswith("open"):
                out.pop()  # the search page replaces the front page
        out.append(f'open "{url}"')
    return out, True
