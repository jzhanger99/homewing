"""Homewing's own safety rules, on top of Freefall's gate. Plain code: nothing a page or a model says changes them."""

from __future__ import annotations

import ipaddress
import re
import socket
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit


class Refused(ValueError):
    """Not allowed, whoever asks. The message is safe to show the user and the model."""


# Words that mark a control as hard to undo. "\W?" lets "log out", "log-out" and "logout" all match.
RISKY_WORDS = re.compile(
    r"\b(destroy|drop|clear (?:all|history|data)|terminate|revoke|leave|(?:start|begin) (?:\w+ )?trial|upgrade|rent|give|"
    r"make (?:it )?public|save|wipe|disable|kick|ban|add to (?:cart|basket|bag|trolley)|send|submit|post|publish|tweet|reply|share|invite|pay|payment|buy|purchase|order|check\W?out|"
    r"subscribe|unsubscribe|donate|transfer|wire|withdraw|deposit|trade|sell|bid|book|reserve|delete|remove|erase|"
    r"trash|bin|discard|archive|empty|reset|format|uninstall|deactivate|"
    r"cancel (?:my )?(?:subscription|membership|plan|order|account)|close (?:my )?account|"
    r"confirm|approve|authori[sz]e|allow|grant|accept|agree|install|download|upload|"
    r"(?:sign|log)\W?(?:out|off|up)|create account|save changes|apply|merge|deploy|call)\b"
    # The same idea in other common languages.
    r"|\b(enviar|comprar|pagar|eliminar|borrar|confirmar|aceptar|envoyer|acheter|payer|supprimer|commander|confirmer|"
    r"accepter|valider|senden|kaufen|bezahlen|löschen|bestellen|bestätigen|akzeptieren|invia|acquista|paga|elimina|"
    r"conferma|accetta|excluir|apagar|aceitar|verzenden|kopen|betalen|verwijderen|bevestigen|gönder|satın al|öde|sil|"
    r"onayla|отправить|купить|оплатить|удалить|подтвердить)\b"
    r"|发送|发布|购买|支付|付款|删除|确认|提交|同意|送信|購入|支払|削除|確認|同意する|보내기|구매|결제|삭제|확인|إرسال|شراء|دفع|حذف|تأكيد",
    re.I,
)

# A page that takes money. There, any button may place the order, whatever it is called. One of these in the address
# or a strong phrase is enough; the weaker ones also turn up on ordinary pages, so two different ones are needed.
MONEY_URL = re.compile(r"check\W?out|/cart\b|/basket\b|/panier\b|/payment|/billing|/order\b", re.I)
MONEY_STRONG = re.compile(
    r"\b(order total|grand total|card number|saved card|payment method|place (?:your )?order|total (?:à payer|a pagar))\b", re.I)
MONEY_WEAK = re.compile(
    r"\b(check\W?out|subtotal|shipping|your (?:cart|basket|order)|panier|warenkorb|carrito|carrello|carrinho)\b|"
    r"\btotal\W{1,3}(?:[$€£¥₹]\s?\d|\d[\d.,]*\s?(?:[$€£¥₹]|usd|eur|gbp))", re.I)


def takes_money(url: str, text: str) -> bool:
    if MONEY_URL.search(url) or MONEY_STRONG.search(text):
        return True
    return len({m.group(0).lower()[:8] for m in MONEY_WEAK.finditer(text)}) > 1


# "Prove you are human" pages. Homewing never answers these: it stops and hands the page to the user.
ROBOT_URL = re.compile(r"/sorry/|/verify_human|/challenge\b|cdn-cgi/challenge", re.I)
ROBOT_TEXT = re.compile(
    r"captcha|not a robot|bots use \w+ too|(?:complete|solve) the (?:following )?challenge|not a bot\b|automated queries|access temporarily suspended|are you (?:a )?(?:human|robot)|verify (?:that )?you(?:'re| are) (?:a )?human|unusual traffic|"
    r"characters (?:seen|shown|you see) in the (?:image|picture)|press (?:and|&) hold to|security check to access", re.I)


# Sites must print this notice when a check runs out of sight. It asks nothing of anyone.
_NOTICE = re.compile(r"[^.\n]*protected by (?:Google )?reCAPTCHA[^\n]*", re.I)
_WAY_IN = re.compile(r"(?:hello,? |hi,? |please )?(?:sign|log) ?in(?: account.{0,12}| (?:to|with|using|on) .{1,40})?|(?:sign|log) into .{1,30}", re.I)


def sign_in_page(url: str) -> bool:
    """A page that is there to sign in, by its address."""
    where = url.split("?")[0]
    return bool(re.search(r"//(?:accounts|login|signin|auth|idmsa)\.|/(?:signin|sign-in|login|log-in)(?:/|$)"
                          # where Google and Microsoft send somebody they do not know: an advertisement for the service
                          r"|//workspace\.google\.com/|//www\.microsoft\.com/|//www\.google\.com/(?:intl/[^/]+/)?(?:gmail|photos|calendar|drive|docs)/", where, re.I))


def signed_out(url: str, labels: list[str]) -> bool:
    """A page that does not know the user: a sign-in page, or one that offers to sign in."""
    return sign_in_page(url) or any(_WAY_IN.fullmatch(x.strip()) for x in labels)


def robot_check(url: str, text: str, labels: list[str]) -> bool:
    """A page that is mostly a check for robots, or a field that asks for the answer to one."""
    text = _NOTICE.sub("", text)
    return bool(ROBOT_URL.search(url.split("?")[0]) or len(text) < 3000 and ROBOT_TEXT.search(text)
                or any(ROBOT_TEXT.search(x) for x in labels))


SECRET_FIELD = re.compile(
    r"pass\W?(?:word|code|phrase|wd)|\bpwd\b|^\W*(?:enter |your |the |\d.?digit )*code\W*$|\bpin\b|one.?time|\botp\b|\b2fa\b|\bmfa\b|"
    r"(?:verification|security|authenticat\w+|login|sms|\d.?digit)\W+code|enter (?:the|your) code|\bcv[vc]\d?\b|"
    r"card (?:number|no\b|num)|(?:credit|debit) card|\biban\b|sort code|social security|\bssn\b|routing n|account n(?:umber|o\b)|"
    r"api.?key|(?:secret|private|access) (?:key|token)|seed phrase|recovery (?:phrase|key|code)|"
    r"contraseña|mot de passe|passwort|kennwort|senha|пароль|密码|パスワード|비밀번호|şifre",
    re.I,
)

# Long digit runs that look like a card number, wherever they turn up.
CARD_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def has_card(text: str) -> bool:
    """True for digits that pass the card checksum, so that ISBNs and tracking numbers mostly do not count."""
    for match in CARD_NUMBER.finditer(text):
        digits = [int(c) for c in match[0] if c.isdigit()][::-1]
        if digits[-1] in (3, 4, 5, 6) and (sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])) % 10 == 0:
            return True
    return False

def has_private_number(text: str) -> bool:
    return has_card(text) or bool(re.search(r"(?<!\d)\d{3}[- ]\d{2}[- ]\d{4}(?!\d)", text))


def clean(text: str, limit: int | None = None) -> str:
    """Remove control and direction-changing characters, which could disguise what an approval says."""
    text = "".join(c if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co") else " " for c in text)
    return text if limit is None or len(text) <= limit else text[:limit] + "…"


def canonical_url(url: str) -> str:
    """Rewrite a URL the way Chrome reads it, so that the rules judge what will really open."""
    url = url.strip().replace(" ", "%20")
    if "\\" in url or any(ord(c) < 33 or ord(c) == 127 for c in url.split("#")[0]):
        raise Refused("That link contains characters that browsers and people read differently.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise Refused("Only http and https pages can be opened.")
    try:
        host = unquote(parts.hostname or "").rstrip(".").lower()
        host = host if ":" in host else host.encode("idna").decode()
        port = parts.port
    except (UnicodeError, ValueError) as exc:
        raise Refused("That link's address is not valid.") from exc
    if re.fullmatch(r"[0-9a-fx.]+", host) and re.search(r"(^|\.)(0x[0-9a-f]*|\d+)$", host):
        try:  # 127.1, 2130706433 and 0x7f.1 are all 127.0.0.1
            host = socket.inet_ntoa(socket.inet_aton(host))
        except OSError as exc:
            raise Refused("That link's address is not valid.") from exc
    if not re.fullmatch(r"[a-z0-9._-]+|[0-9a-f:.]+", host):
        raise Refused("That link's address is not valid.")
    netloc = f"[{host}]" if ":" in host else host
    if parts.username is not None:
        netloc = parts.netloc.rpartition("@")[0] + "@" + netloc
    return urlunsplit((parts.scheme, netloc + (f":{port}" if port else ""), parts.path or "/", parts.query, parts.fragment))


def url_risk(url: str) -> str:
    parts = urlsplit(url)
    if len(url) > 180:
        return "the link is unusually long and could carry private text to another site"
    if parts.username is not None:
        return "the link contains sign-in details"
    return ""


# Following a link only loads a page, so a link asks only when its name says it changes something.
LINK_RISK = re.compile(
    r"\b(delete|remove|erase|unsubscribe|deactivate|uninstall|pay|buy|purchase|donate|place (?:your |my )?order|"
    r"confirm|approve|authori[sz]e|cancel (?:my )?(?:subscription|membership|plan|order|account)|close (?:my )?account|"
    r"(?:sign|log)\W?(?:out|off))\b", re.I)


# A menu, close or arrow button needs no words. Any other button without letters cannot be judged.
PLAIN_SIGNS = set("×✕✖<>‹›«»←→↑↓…☰+−-▶►⏸")


def is_secret(info: dict) -> bool:
    names = [info.get("label", ""), *info.get("also", [])]
    if info.get("editable"):
        names += info.get("hint", "").split("|")  # its name and id in the page, and the words beside it
    return bool(info.get("secret")) or any(SECRET_FIELD.search(n) for n in names)


def short_risk(text: str) -> str:
    """The risky word in a short name such as "Send $500" or "Order now", but not in a title such as a headline."""
    m = RISKY_WORDS.search(text)
    return m.group(0).lower() if m and len(text.split()) <= 3 else ""


def is_local(host: str) -> bool:
    """An address on this computer or the user's own network, such as a router's settings page."""
    try:
        return not ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa"))


def site_name(text: str) -> str:
    """What the user typed to block a site, as the bare name the rules compare."""
    text = text.strip().lower()
    try:
        host = urlsplit(canonical_url(text.replace("*.", "", 1) if "://" in text else "https://" + text.removeprefix("*."))).hostname
    except Refused as exc:
        raise Refused(f"{text!r} is not a site. Write it like: example.com") from exc
    if not host or "." not in host and host != "localhost":
        raise Refused(f"{text!r} is not a site. Write it like: example.com")
    return host.removeprefix("www.")


def click_risk(info: dict, money_page: bool = False) -> str:
    """Why clicking this control must be approved, or "". Every name the control goes by is judged."""
    names = [info.get("label", ""), *info.get("also", [])]
    if not any(re.search(r"[^\W_]", n) or n.strip() in PLAIN_SIGNS for n in names):
        return "this control has no readable name"
    link = info.get("role") == "link" and info.get("href", "").startswith("http") and not info.get("dialog")
    for text in (*names, info.get("dialog", "")):
        m = (LINK_RISK if link else RISKY_WORDS).search(text)
        if word := m.group(0).lower() if m else short_risk(text) if link else "":
            return f'it may be hard to undo ("{word}")'
    if info.get("role") == "button" and info.get("sensitive_form"):
        return "it submits a form that holds a password or payment details"
    onward = re.search(r"\b(continue|next|proceed|complete|finish|go|ok|yes)\b", " ".join(names), re.I)
    harmless = link and not onward or info.get("editable") or info.get("role") in ("select", "checkbox", "radio")
    return "this page takes payments" if money_page and not harmless else ""


def check_url(url: str, blocked: list[str]) -> str:
    """The address as Chrome reads it. Raises Refused for anything but an ordinary, unblocked web page."""
    url = canonical_url(url)
    host = urlsplit(url).hostname or ""
    for site in blocked:
        site = site.lower().strip(".")
        if host == site or host.endswith("." + site):
            raise Refused(f"{site} is on your blocked list")
    return url
