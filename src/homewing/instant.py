"""Instant steps: requests whose first step is plain from the words, done without asking the model.

`steps()` returns the steps and whether they are the whole request. "Open YouTube and search for jazz" is complete;
"look up Ada Lovelace on Wikipedia and tell me who her father was" gets a head start, and the model does the rest.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus, urlsplit

WEB_SEARCH = "https://duckduckgo.com/?q="
SITES = {
    "youtube": "youtube.com", "gmail": "mail.google.com", "google": "google.com", "github": "github.com",
    "reddit": "reddit.com", "twitter": "x.com", "wikipedia": "en.wikipedia.org", "amazon": "amazon.com",
    "google maps": "google.com/maps", "google docs": "docs.google.com", "google drive": "drive.google.com",
    "google calendar": "calendar.google.com", "hacker news": "news.ycombinator.com", "google photos": "photos.google.com",
    "google sheets": "sheets.google.com", "google slides": "slides.google.com", "google contacts": "contacts.google.com",
    "google translate": "translate.google.com", "google news": "news.google.com", "outlook": "outlook.live.com/mail/0/",
    "yahoo mail": "mail.yahoo.com", "icloud mail": "icloud.com/mail", "icloud": "icloud.com", "netflix": "netflix.com",
    "spotify": "open.spotify.com", "facebook": "facebook.com", "instagram": "instagram.com", "linkedin": "linkedin.com",
    "whatsapp": "web.whatsapp.com", "chatgpt": "chatgpt.com", "ebay": "ebay.com", "etsy": "etsy.com", "tiktok": "tiktok.com",
    "pinterest": "pinterest.com", "twitch": "twitch.tv", "imdb": "imdb.com", "dropbox": "dropbox.com", "airbnb": "airbnb.com",
}  # fmt: skip
# The user's own things: what they are called, and where they are. They need a sign-in, once, in Homewing's browser.
MAIL = {"gmail": "Gmail", "outlook": "Outlook", "yahoo mail": "Yahoo Mail", "icloud mail": "iCloud Mail"}
_OWN = {
    "mail": r"e-?mails?|mails?|inbox|mailbox", "google calendar": r"calendar|schedule|agenda", "google photos": r"photos?|pictures",
    "google docs": r"documents|docs", "google drive": r"drive", "google contacts": r"contacts",
}  # fmt: skip
ACCOUNT = {*MAIL, "google calendar", "google photos", "google docs", "google drive", "google contacts", "google sheets", "google slides",
           "icloud", "whatsapp"}  # fmt: skip
# Where to sign in, for sites that show an advertisement first. The others lead there by themselves.
WAY_IN = {
    "gmail": "https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/u/0/",
    "google calendar": "https://accounts.google.com/ServiceLogin?continue=https://calendar.google.com/calendar/u/0/r",
    "google photos": "https://photos.google.com/login", "google drive": "https://drive.google.com/drive/u/0/my-drive",
    "outlook": "https://outlook.live.com/owa/?nlp=1", "yahoo mail": "https://login.yahoo.com/?done=https%3A%2F%2Fmail.yahoo.com%2F",
}  # fmt: skip

SEARCH = {
    "google": "https://www.google.com/search?q=", "youtube": "https://www.youtube.com/results?search_query=",
    "amazon": "https://www.amazon.com/s?k=", "wikipedia": "https://en.wikipedia.org/w/index.php?search=",
    "github": "https://github.com/search?q=", "reddit": "https://www.reddit.com/search/?q=",
    "google maps": "https://www.google.com/maps/search/",
}  # fmt: skip
_ON = "|".join(sorted(SEARCH, key=len, reverse=True))
_SITE = "|".join(sorted(map(re.escape, SITES), key=len, reverse=True))
_POLITE = re.compile(r"^(?:(?:hey|hi|ok|okay|so|please|can you|could you|would you|will you|can we|can i|could i|may i|let's|i want you to|i need you to|i want to|i need to|i'd like to|i would like to|i'd like you to|now|just|go ahead and|homewing)[\s,]+)+|[\s,]+(?:please|for me|now|right now|real quick|up)$", re.I)
# Ways to say "open".
_OPEN = r"(?:open(?: up)?|go to|go on|visit|launch|start|load|bring up|pull up|pull|bring|get me (?:in)?to|take me to|navigate to|show me|show|let me see|see|look at|get into|access|(?:sign|log) ?in ?to|on|check)"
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
    if m := re.fullmatch(rf"{_OPEN}\s+(?:the |my )?({_ADDRESS})", text, re.I):
        return "open", m[1]
    if m := re.fullmatch(rf"(?:{_OPEN}|use)\s+(?:the |my )?({_SITE})(?: (?:website|site|page|account|app|homepage))?", text, re.I):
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


_SEES = re.compile(rf"(?:{_OPEN}|get|find) (?:me )?(?:into )?(?:my (?:own |personal |work |google )?|(?=e-?mails?$|inbox$))(.+?)(?: (?:page|account|app|site|website))?", re.I)
_THINGS = "|".join(_OWN.values())
_LOOKS = re.compile(  # it wants to know or do something with them: opening them is only the first step
    rf"\b(?:in|on|from|through|of) my (?:google )?({_THINGS})\b(?!\s+(?:address|password|list|app\b|settings))"
    rf"|\b(?:read|check|show|search|summari[sz]e|look (?:at|through)|go through|find|open|pull up|get|see)\b(?: me)?(?: all| some| any)? (?:of )?my (?:\w+ )?({_THINGS})\b(?!\s+(?:address|password|list|settings))"
    r"|\b(?:any|new|unread|latest|last|recent|newest) (?:\w+ )?(e-?mails?|mails?)\b(?!\s+(?:address|app|service|provider))"
    r"|^(?:send|write|draft|compose|reply to) (?:me )?(?:an?|the|my) (?:\w+ )?(e-?mails?)\b"
    r"|\b(?:do i have|have i got)\b.*\b(meetings?|appointments?)\b|\bmy (?:\w+ )?(meetings?|appointments?)\b", re.I)  # fmt: skip


_DATES = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|january|february|march|april|may|june|july|august|september|october|november|december"
_NAMED_MAIL = re.compile(r"\bmy (?:(yahoo|hotmail|outlook|icloud|gmail|google|aol|proton|gmx|zoho) (?:e-?mails?|mails?|inbox|mailbox)|(gmail|outlook))\b(?!\s+(?:address|password))", re.I)
_ELSEWHERE = re.compile(  # it is about the open page or another site, or only speaks of email in general
    rf"\b(?:here|(?:this|these)(?! (?:morning|afternoon|evening|week|weekend|month|year)))\b"
    rf"|\bon (?!(?:{_DATES}|today|tomorrow)\b)(?!my\b|the\b)(?-i:[A-Z])\w+|\be-?mails? (?:scams?|marketing|alerts?|clients?|newsletters?|templates?|providers?|apps?)\b", re.I)  # fmt: skip


def own(request: str, mail: str = "gmail") -> tuple[str, bool] | None:
    """The site that has what the user calls theirs, such as "my email", and whether opening it is all they asked."""
    text = request.strip(" .!?")
    while text != (text := _POLITE.sub("", text).strip()):
        pass
    if re.search(r"\b(?:type|fill|enter|put|change|update|use)\b", text.split(" saying ")[0], re.I):  # "fill in my email" means the address
        return None
    if _ELSEWHERE.search(text):
        return None
    if m := _NAMED_MAIL.search(text):
        name = _MAILERS.get((m[1] or m[2]).lower())
        return (name, bool(re.fullmatch(_OPEN, text[: m.start()].strip(), re.I)) and not text[m.end():].strip()) if name else None
    if len(_SPLIT.split(text)) == 1 and (m := _SEES.fullmatch(text)):
        for site, says in _OWN.items():
            if re.fullmatch(says, m[1], re.I):
                return (mail if site == "mail" else site), True
    if (m := _LOOKS.search(text)) and not re.search(rf"\b(?:{_SITE})\b", text, re.I):
        said = next(filter(None, m.groups()))
        for site, says in _OWN.items():
            if re.fullmatch(says, said, re.I):
                return (mail if site == "mail" else site), False
        return "google calendar", False
    return None


def address(site: str) -> str:
    return SITES[site] if "://" in SITES[site] else "https://" + SITES[site]


def just_open(request: str, mail: str = "gmail") -> str:
    """The site, if all they want is to see something of theirs: "pull up my email", "open my Chase account"."""
    if mine := own(request, mail):
        return mine[0] if mine[1] else ""
    text = request.strip(" .!?")
    while text != (text := _POLITE.sub("", text).strip()):
        pass
    if m := re.fullmatch(rf"{_OPEN} (?:me )?(my )?({_SITE})( account)?", text, re.I):
        site = m[2].lower()
        return site if m[1] or m[3] or site in ACCOUNT else ""
    return ""


_FOLLOWS = re.compile(r"(?:(?:and|now|then|okay|please|can you|could you)\W+)*(?:read|open|reply|answer|summari[sz]e|archive|delete|what does|what did|who|is there|are there|any|how many|do i)\b"
                      r".*\b(?:it|that|them|one|first|second|last|latest|newest|top|unread|new|say|from)\b", re.I)  # fmt: skip


def follows(request: str) -> bool:
    """Whether this can be about what was just opened: "read the first one"."""
    return bool(_FOLLOWS.match(request.strip())) and len(request.split()) <= 14 and not re.search(rf"\b(?:{_SITE})\b", request, re.I)


def named(url: str) -> str:
    """The site of this address, if it is one that is useless without a sign-in."""
    host = re.sub(r"^(?:https?://)?(?:www\.)?", "", url)
    return next((s for s in ACCOUNT if host.startswith(address(s).split("/")[2])), "")


# Things that a site can show only to somebody it knows.
_HELD = re.compile(
    rf"\bmy (?:[\w'’]+ ){{0,3}}(?:carts?|baskets?|orders?|purchases|accounts?|balance|messages?|dms|subscriptions?|playlists?|watch ?list|wish ?list|feed|profile|"
    rf"notifications?|bookings?|reservations?|likes|liked songs|saved \w+|favou?rites|bills?|statements?|transactions|connections|returns|"
    rf"repos(?:itories)?|pull requests|bookmarks|queue|recommendations)\b|\bmy (?:{_SITE}) (?:library|friends)\b|\bplay\b.*\bon (?:spotify|netflix)\b|^(?:please )?(?:sign|log) (?:me )?in ?to\b", re.I)  # fmt: skip


def held(request: str) -> bool:
    return bool(_HELD.search(request))


def holder(request: str) -> str:
    """The site it names as the one that has them: "my Amazon orders"."""
    found = {m.lower() for m in re.findall(rf"\b({_SITE})\b", request, re.I)} - {"google"}
    return found.pop() if held(request) and len(found) == 1 else ""


def title(host: str) -> str:
    """What people call a site: "www.amazon.com" is Amazon."""
    host = host.removeprefix("www.")
    for site in SITES:
        if address(site).split("/")[2].removeprefix("www.") == host:
            return MAIL.get(site) or {"youtube": "YouTube", "github": "GitHub", "linkedin": "LinkedIn", "whatsapp": "WhatsApp", "chatgpt": "ChatGPT",
                                      "ebay": "eBay", "tiktok": "TikTok", "icloud": "iCloud", "imdb": "IMDb"}.get(site, site.title())  # fmt: skip
    return ".".join(host.split(".")[-2:]) if host.endswith((".com", ".org", ".net")) else host


def asks_for_help(request: str) -> bool:
    return bool(re.fullmatch(r"\W*(?:(?:hey|hi|so|homewing)\W+)*(?:what (?:can|do|all can|else can) you do|what are you(?: able to do)?|who are you|how (?:do|can) (?:i use|you help me|you work)(?: you)?|help(?: me)?)\W*", request, re.I))


_BANK = r"my (?:bank|checking|savings|credit card)\b(?! of\b)"


def which_bank(request: str) -> bool:
    """It wants the user's account at "my bank", without saying which one. A guess would open a stranger's bank."""
    wants = re.search(rf"\b(?:open|check|show|show me|see|pull up|go to|log ?in ?to|sign ?in ?to|pay) {_BANK}(?:$|\W*$| (?:balance|bill|statement|account|transactions))"
                      rf"|\b{_BANK}(?: \w+)? (?:balance|bill|statements?|account|transactions)\b|\b(?:how much|balance|transactions)\b.* (?:in|on|of) {_BANK}", request, re.I)  # fmt: skip
    return bool(wants) and not re.search(rf"{_ADDRESS}", request.strip(" .!?")) and not re.search(r"(?<!^)(?<![.!?] )\b(?!I\b|Homewing\b|My\b)[A-Z]\w+", request.strip())


# Where a service sends somebody it does not know. A "sign in to Gmail" on any other address is a trap, or another site's.
DOORS = {"accounts.google.com", "workspace.google.com", "www.google.com", "login.live.com", "login.microsoftonline.com", "www.microsoft.com",
         "login.yahoo.com", "idmsa.apple.com", "www.icloud.com"}  # fmt: skip


def at_door(site: str, url: str) -> bool:
    """Whether this address belongs to the site that the user meant, so that a sign-in there is one to it."""
    host, home = urlsplit(url).hostname or "", urlsplit(address(site)).hostname or ""
    if site in ACCOUNT:
        return host == home or host in DOORS
    base = ".".join(home.split(".")[-2:])
    return host == base or host.endswith("." + base)


_MAILERS = {"yahoo": "yahoo mail", "yahoo mail": "yahoo mail", "icloud": "icloud mail", "icloud mail": "icloud mail", "apple": "icloud mail", "apple mail": "icloud mail",
            "google": "gmail", "google mail": "gmail", "gmail": "gmail", "hotmail": "outlook", "microsoft": "outlook", "outlook.com": "outlook", "outlook": "outlook"}  # fmt: skip


def mailbox(request: str) -> str | None:
    """Where the user says that they have their email, as in "my email is Outlook"."""
    text = request.strip(" .!?")
    m = re.fullmatch(r"(?:no,? |actually,? )?(?:my )?(?:e-?)?mail(?: is|'s)(?: on| with| in| at)? (.+)", text, re.I) or re.fullmatch(
        r"(?:i )?(?:use )?(.+?) (?:for|as) (?:my )?(?:e-?)?mail", text, re.I) or re.fullmatch(r"change my (?:e-?)?mail to (.+)", text, re.I)  # fmt: skip
    return _MAILERS.get(m[1].lower()) if m else None


_PAIR = re.compile(r"^(?:which|what|who)\b[^,]*,(?: according to wikipedia,)? (?:the )?([^,]+?) or (?:the )?([^,?]+?)(?:,? (?:according to|on) wikipedia)?[?.! ]*$", re.I)


def pair(request: str) -> tuple[str, str] | None:
    """The two things that a request wants compared by their Wikipedia pages."""
    m = _PAIR.match(request.strip()) if "wikipedia" in request.lower() else None
    return (m[1].strip(), m[2].strip()) if m else None


_ASKS = re.compile(r"^(?:(?:tell me|find out|check|do you know|i want to know|show me|get me|give me|pull up|bring up|look up)\s+)?(?:(?:what|who|when|where|which|how|is|are|does|did|was|were|will)(?:'s|\b)"
                   r"|(?:the )?(?:weather|forecast|news|score)\b)(?! about\b)", re.I)  # fmt: skip
# Words that point at the open page, at what was said before, or at the user.
_POINTS = re.compile(r"\b(?:this|that|here|there|it|its|these|those|them|they|their|he|she|him|his|her|page|site|website|tab|my|mine|i|me|you|your|we|our|listed|above|below)\b", re.I)
_TOPIC = re.compile(r"\b(?:weather|forecast|temperature|news|score|stock price|exchange rate|population|capital of|president of|time is it in|time in)\b", re.I)
_NAME = re.compile(r"\b[A-Z0-9][\w'’.-]*(?: (?:(?:of|the|de|la|van|von|and) )?[A-Z0-9][\w'’.-]*)*")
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
    rest = re.sub(r"^(?:tell me|show me|get me|give me|pull up|bring up|look up|check)\s+", "", about, flags=re.I)
    if _POINTS.search(rest) and not re.search(r"\btime is it in\b", rest, re.I) or re.search(rf"{_ADDRESS}", rest) or re.search(rf"\b(?:on|in|at) (?:{_SITE})\b", rest, re.I):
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
