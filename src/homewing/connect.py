"""AI models from a company where the user has an account, for those who want more than the model on this computer.

Homewing needs little from them: one prompt in, a few command lines out. So this speaks each service's own format
directly. Keys stay in memory here. The Mac app keeps them in the keychain; the command line reads them from the environment.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from freefall.config import Config, _is_loopback, check_base_url
from freefall.providers.base import ProviderError, StreamTiming
from freefall.redact import redact_provider_text

ROOM = 4000  # tokens for a reply. Some models cannot help thinking first, and that counts too


@dataclass(frozen=True)
class Service:
    name: str
    url: str
    picks: tuple[str, ...] = ()  # offered first; the first one that the account has is the default


SERVICES = {
    "anthropic": Service("Anthropic", "https://api.anthropic.com/v1",
                         ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2")),
    "openai": Service("OpenAI", "https://api.openai.com/v1", ("gpt-6.1-terra", "gpt-6-luna", "gpt-6.2-sol")),
    "gemini": Service("Google", "https://generativelanguage.googleapis.com/v1beta",
                      ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite")),
    "openrouter": Service("OpenRouter", "https://openrouter.ai/api/v1",
                          ("anthropic/claude-opus-5.5", "openai/gpt-6.1-terra", "anthropic/claude-haiku-5.5", "openai/gpt-6-luna")),
    "deepseek": Service("DeepSeek", "https://api.deepseek.com", ("deepseek-flash", "deepseek-v4-pro")),
    "openai-compatible": Service("The service", ""),
}  # fmt: skip
KEYS: dict[str, str] = {}  # given by the app; never written to a file, a log or the environment


class ModelError(ProviderError):
    """In words for the user. `kind` is key, credit, model, busy, cut or other."""

    def __init__(self, kind: str, text: str, wait: float = 0):
        super().__init__(text)
        self.kind, self.wait = kind, wait


def key_for(service: str) -> str:
    return KEYS.get(service) or Config().api_key(service) or ""


def address(service: str, url: str = "") -> str:
    """Where requests go. Refuses addresses that would send the key over the network unencrypted."""
    url = (url if service == "openai-compatible" else "") or Config().base_url_unchecked(service) or SERVICES[service].url
    url = url.strip().rstrip("/").removesuffix("/chat/completions")
    try:
        check_base_url(service, url)
    except ValueError as exc:
        why = "That address has to start with https://" if url.startswith("http://") else "That is not the address of an AI service"
        raise ModelError("other", why) from exc
    return url


def is_here(url: str) -> bool:
    return bool(url) and _is_loopback(urlsplit(url).hostname)


def _headers(service: str, key: str) -> dict[str, str]:
    if service == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if service == "gemini":
        return {"x-goog-api-key": key}
    return {"authorization": f"Bearer {key}"} if key else {}


def _client(url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10), trust_env=not is_here(url))


def _problem(service: str, model: str, status: int, body: str, key: str, wait: str = "") -> ModelError:
    """What an error reply means for the user. The services use different codes for the same thing."""
    name, low = SERVICES[service].name, body.lower()
    try:
        said = json.loads(body)
        said = said[0] if isinstance(said, list) else said
        err = said.get("error", said)
        body = str(err.get("message") or err) if isinstance(err, dict) else str(err)
    except (ValueError, AttributeError, IndexError):
        body = re.sub(r"<[^>]+>", " ", body)
    said = redact_provider_text(" ".join((body.replace(key, "…") if key else body).split()))[:200]
    limit = r"credit.?balance|insufficient.?(quota|balance|credit|fund)|spend_limit|billing_error|usage limits"
    if status == 402 or re.search(limit + (r"|limit_source|key limit|budget" if status == 403 else ""), low):
        return ModelError("credit", f"Your {name} account has no credit left, or has reached its limit. You can add credit on their website.")
    if status == 401 or re.search(r"api_key_invalid|api key not valid|invalid.{0,9}api.?key", low):
        return ModelError("key", f"{name} did not accept this key. Check that you copied all of it.")
    if status == 403:
        return ModelError("key", f"{name} does not allow this: {said or 'check what the key may do on their website'}")
    if status == 404 and re.search(r"no endpoints|data policy", low):
        return ModelError("model", f"{name} cannot use {model} with your account's settings: {said}")
    if status == 404:
        return ModelError("model", f"{name} has no model called {model} for this key." if model else f"{name} was not found at that address.")
    if status in (408, 429) or status >= 500:
        seconds = min(float(wait), 8) if re.fullmatch(r"\d+(\.\d+)?", wait) else 1.5
        what = "is getting too many requests from you" if status == 429 else "has a problem right now"
        return ModelError("busy", f"{name} {what}. Try again in a minute.", seconds)
    return ModelError("other", f"{name} did not accept the request: {said or status}")


def _unreachable(service: str, url: str) -> ModelError:
    why = "Is it running?" if is_here(url) else "Check your internet connection."
    return ModelError("busy", f"{SERVICES[service].name} could not be reached. {why}", 1)


# ------------------------------------------------------------- what an account has
async def models(service: str, key: str, url: str = "") -> list[str]:
    """The models this key can use, the suggested ones first. It costs nothing, and fails if the key is wrong."""
    base = address(service, url)
    path = {"anthropic": "/models?limit=1000", "gemini": "/models?pageSize=1000"}.get(service, "/models")
    async with _client(base) as c:
        try:
            if service == "openrouter":  # its list is public, so it says nothing about the key
                r = await c.get(base + "/key", headers=_headers(service, key))
                if r.status_code >= 400:
                    raise _problem(service, "", r.status_code, r.text, key)
            r = await c.get(base + path, headers=_headers(service, key))
        except httpx.HTTPError as exc:
            raise _unreachable(service, base) from exc
    if r.status_code in (404, 405) and service == "openai-compatible":
        return []  # not every server has a list
    if r.status_code >= 400:
        raise _problem(service, "", r.status_code, r.text, key)
    try:
        data = r.json()
        rows = [m for m in data.get("models" if service == "gemini" else "data") or [] if isinstance(m, dict)]
    except (ValueError, AttributeError):
        raise ModelError("other", f"{SERVICES[service].name} gave no list of models. Check the address.") from None
    if service == "gemini":
        rows = [m for m in rows if "generateContent" in (m.get("supportedGenerationMethods") or [])]
    ids = [str(m.get("name" if service == "gemini" else "id") or "").removeprefix("models/") for m in rows]
    if service == "openai":
        ids = [i for i in ids if re.match(r"gpt-|o\d|chatgpt-", i)]
    if service != "openai-compatible":
        other = r":batch|banana|lyria|voxtral|embed|image|audio|tts|realtime|transcri|live|moderation|instruct|whisper|robotics|-search|computer-use|guard"
        ids = [i for i in ids if i and not re.search(other, i, re.I)]
    first = [p for p in SERVICES[service].picks if p in ids]
    rest = [i for i in ids if i not in first]
    if service == "openrouter":  # hundreds, so the newest of the best-known companies
        made = {m.get("id"): m.get("created") or 0 for m in rows}
        rest.sort(key=lambda i: -made[i])
        rest = [i for company in ("anthropic", "openai", "google", "deepseek", "qwen", "mistralai", "meta-llama")
                for i in [i for i in rest if i.startswith(company + "/")][:10]]  # fmt: skip
    return first + sorted(rest)[:80]


# ------------------------------------------------------------------- the model
class Connected:
    """A Freefall provider: `stream` gives the reply as it is written."""

    supports_images, supports_audio_in = True, False

    def __init__(self, service: str, model: str, key: str, url: str = ""):
        if not key and service != "openai-compatible":
            raise PermissionError(f"Homewing has no key for {SERVICES[service].name}. Connect it again in Homewing's window.")
        self.service, self.model, self._key, self.url = service, model, key, address(service, url)
        self.name = f"{service}:{model}"
        self.timing = StreamTiming()
        self._ways = self._settings()

    def _settings(self) -> list[dict[str, Any]]:
        """Ways to ask for little or no thinking, likeliest first. Each model takes some and refuses the rest
        (which costs nothing), so `stream` goes down the list once and remembers what worked."""
        low = self.model.lower()
        if self.service == "anthropic":
            off, between, effort = ({"thinking": {"type": "disabled"}}, {"thinking": {"type": "between_tools"}},
                                    {"output_config": {"effort": "low"}})  # fmt: skip
            return [*((off, effort) if "haiku" in low else (between, effort, off) if "sonnet" in low else (effort, off)), {}]
        if self.service == "openai":
            return [{"reasoning": {"effort": "none"}}, {"reasoning": {"effort": "low"}}, {}]
        if self.service == "gemini":
            return [{"thinkingLevel": "minimal"}, {"thinkingLevel": "low"}, {"thinkingBudget": 0}, {}]
        if self.service == "openrouter":
            return [{"reasoning": {"enabled": False}}, {"reasoning": {"effort": "low"}}, {}]
        if self.service == "deepseek":
            return [{"thinking": {"type": "disabled"}}, {}]
        return [{"max_tokens": ROOM, "reasoning_effort": "none"}, {"max_tokens": ROOM}, {"max_completion_tokens": ROOM}, {}]

    def _request(self, messages, images, way: dict) -> tuple[str, dict]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns = [(m.role, m.content) for m in messages if m.role != "system"]
        last = len(turns) - 1
        if self.service == "anthropic":
            see = [{"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images]
            talk = [{"role": r, "content": [*(see if n == last else []), {"type": "text", "text": t}]} for n, (r, t) in enumerate(turns)]
            rules = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]  # the same each time, so cheaper
            return "/messages", {"model": self.model, "max_tokens": ROOM, "stream": True, "messages": talk,
                                 **({"system": rules} if system else {}), **way}  # fmt: skip
        if self.service == "openai":
            see = [{"type": "input_image", "image_url": f.data_url()} for f in images]
            talk = [{"role": r, "content": [{"type": "output_text" if r == "assistant" else "input_text", "text": t},
                                            *(see if n == last else [])]} for n, (r, t) in enumerate(turns)]  # fmt: skip
            return "/responses", {"model": self.model, "max_output_tokens": ROOM, "stream": True, "store": False, "input": talk,
                                  **({"instructions": system} if system else {}), **way}  # fmt: skip
        if self.service == "gemini":
            see = [{"inline_data": {"mime_type": f.mime, "data": f.b64()}} for f in images]
            talk = [{"role": "model" if r == "assistant" else "user", "parts": [*(see if n == last else []), {"text": t}]}
                    for n, (r, t) in enumerate(turns)]  # fmt: skip
            how = {"maxOutputTokens": ROOM, **({"thinkingConfig": way} if way else {})}
            return f"/models/{quote(self.model, safe='')}:streamGenerateContent?alt=sse", {
                "contents": talk, "generationConfig": how, "store": False, **({"systemInstruction": {"parts": [{"text": system}]}} if system else {})}  # fmt: skip
        see = [{"type": "image_url", "image_url": {"url": f.data_url()}} for f in images]
        talk = [{"role": r, "content": [*see, {"type": "text", "text": t}] if see and n == last else t} for n, (r, t) in enumerate(turns)]
        talk = [{"role": "system", "content": system}, *talk] if system else talk
        cap = {} if self.service == "openai-compatible" else {"max_tokens": ROOM}
        return "/chat/completions", {"model": self.model, "messages": talk, "stream": True, **cap, **way}

    def _read(self, ev: dict) -> tuple[str, str]:
        """The text in one event, and "end" or why the reply ended early."""
        kind = ev.get("type")
        if self.service == "anthropic":
            if kind == "content_block_delta":
                return (ev.get("delta") or {}).get("text") or "", ""
            why = (ev.get("delta") or {}).get("stop_reason") if kind == "message_delta" else None
            return "", "cut" if why == "max_tokens" else "declined" if why == "refusal" else "end" if kind == "message_stop" else ""
        if self.service == "openai":
            if kind == "response.output_text.delta":
                return ev.get("delta") or "", ""
            if kind == "response.incomplete":
                why = ((ev.get("response") or {}).get("incomplete_details") or {}).get("reason")
                return "", "cut" if why == "max_output_tokens" else "declined"
            return "", {"response.completed": "end", "response.refusal.done": "declined"}.get(kind, "")
        if self.service == "gemini":
            if (ev.get("promptFeedback") or {}).get("blockReason"):
                return "", "declined"
            one = (ev.get("candidates") or [{}])[0]
            text = "".join(p.get("text") or "" for p in (one.get("content") or {}).get("parts") or [] if not p.get("thought"))
            why = one.get("finishReason")
            return text, "" if not why else {"STOP": "end", "MAX_TOKENS": "cut"}.get(why, "declined")
        one = (ev.get("choices") or [{}])[0]
        why = one.get("finish_reason")
        text = (one.get("delta") or {}).get("content") or ""
        if isinstance(text, list):  # Mistral, while it thinks and for the first words after that
            text = "".join(c.get("text") or "" for c in text if c.get("type") == "text")
        ends = {"length": "cut", "model_length": "cut", "content_filter": "declined",
                "insufficient_system_resource": "lost", "aborted": "lost", "error": "lost"}  # fmt: skip
        return text, ends.get(why, "end") if why else ""

    async def stream(self, messages, *, images=(), tools=(), max_tokens=0):
        self.timing, again, way = StreamTiming(), True, 0
        while True:
            begun = False
            try:
                async for text in self._once(messages, images, self._ways[way]):
                    begun = True
                    self.timing.mark_token()
                    yield text
                self.timing.mark_done()
                self._ways = self._ways[way:]  # only what worked is remembered: the refusal may have been about the page
                return
            except ModelError as exc:
                if begun:  # lines are acted on as they come
                    raise ModelError("cut", f"The answer from {SERVICES[self.service].name} broke off. "
                                     "Some steps may already be done, so check the page before you try again.") from exc  # fmt: skip
                if exc.kind == "other" and way + 1 < len(self._ways):
                    way += 1
                elif exc.kind == "busy" and again:
                    again = False
                    await asyncio.sleep(exc.wait)
                else:
                    raise

    async def _once(self, messages, images, way: dict):
        path, body = self._request(messages, images, way)
        name, end = SERVICES[self.service].name, ""
        try:
            async with _client(self.url) as c, c.stream("POST", self.url + path, headers=_headers(self.service, self._key), json=body) as r:
                self.timing.mark_headers()
                if r.status_code != 200:
                    raise _problem(self.service, self.model, r.status_code, (await r.aread()).decode("utf-8", "replace"), self._key,
                                   r.headers.get("retry-after", ""))  # fmt: skip
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    if (data := line[5:].strip()) == "[DONE]":
                        end = end or "end"
                        break
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    wrong = ev.get("error") or (ev.get("response") or {}).get("error") or (ev if ev.get("type") == "error" else None)
                    if wrong:
                        code = wrong.get("code") if isinstance(wrong, dict) else 0
                        busy = re.search(r"overloaded|server_error|api_error|rate_limit|unavailable", json.dumps(wrong))
                        raise _problem(self.service, self.model, code if isinstance(code, int) else 503 if busy else 400,
                                       json.dumps({"error": wrong}), self._key)  # fmt: skip
                    text, why = self._read(ev)
                    end = why or end
                    if text:
                        yield text
                    if why in ("cut", "declined", "lost"):
                        break
        except httpx.ReadTimeout as exc:  # not asked again, because it may charge for both
            raise ModelError("cut", f"{name} took too long to answer.") from exc
        except httpx.HTTPError as exc:
            raise _unreachable(self.service, self.url) from exc
        if end == "cut":
            raise ModelError("cut", f"{name}'s answer was too long, so Homewing did not use it.")
        if end == "declined":
            raise ModelError("cut", f"{name}'s model declined to do this.")
        if end in ("", "lost"):
            raise ModelError("busy", f"The connection to {name} was lost. Try again.", 1)

    async def check(self) -> None:
        """One tiny request: only this shows that the account has credit and the model works."""
        from freefall.providers.base import Message

        if not "".join([t async for t in self.stream([Message("user", "Reply with the word ok.")])]).strip():
            raise ModelError("other", f"The model {self.model} gave no answer. Choose another one.")
