"""Hands-free listening: the microphone stays on until the user turns it off, and this decides what was meant for Homewing.

That decision is always made on this computer, also when the user connected a model elsewhere: what people say near the
microphone is not a request until it has been judged to be one, and whatever was not meant for Homewing is dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import re
import threading
import urllib.request
from array import array
from collections import deque
from collections.abc import Callable

# The name, as speech recognition writes it: "Hongwing" and "Homwing" are more common than the right spelling.
_NAME = r"(?:(?:home?|hong|hum)[\s-]?wing|homewin)(?![\w'’])"
# "Homewing opened the wrong page" talks about it. "Homewing, opened tabs please" does not.
_ABOUT = (r"(?!\s+(?:is|was|has|had|does|did|can'?t|will|would|just|never|always|keeps?|really|also|seems|looks|says|said|went|got|"
          r"made|needs|works|thinks|for|and|\w{3,}ed|\w+n['’]t)\b)")
_FIRST = re.compile(rf"^\W*(?:(?:hey|hi|hello|ok|okay|so|and|um|uh)\W+)*{_NAME}{_ABOUT}\W*", re.I)
_LAST = re.compile(rf"\s*[,.!?]\s*(?:hey\s+|ok(?:ay)?\s+)?{_NAME}\W*$", re.I)
QUIT = re.compile(r"^(?:(?:please|okay|ok)\W+)*(?:stop listening|don'?t listen(?: any ?more)?|(?:microphone|mic) off|turn (?:off )?(?:the |your )?(?:microphone|mic)(?: off)?|go to sleep)(?:\W+(?:now|please|thanks?|thank you))*\W*$", re.I)
_HALT = re.compile(r"\b(?:stop|cancel|never ?mind|abort|wait|hold on|hang on)\b", re.I)
# The same, with nothing else in it: "find a bus stop" is a request.
STOP = re.compile(r"^\W*(?:(?:please|okay|ok|no|oh|hey)\W+)*(?:stop|cancel|abort|wait|hold on|hang on|never ?mind)"
                  r"(?:\W+(?:it|that|this|everything|an?|second|minute|moment|please|now|stop|cancel|wait|never ?mind))*\W*$", re.I)
# Said while the window for signing in is open.
DONE = re.compile(r"^\W*(?:(?:okay|ok|all|alright|yes|homewing)\W+)*(?:(?:i'?m|i am|we'?re|it'?s)\W+)?(?:all )?(?:done|finished|signed in|logged in)(?:\W+(?:now|signing in|already))*\W*$", re.I)
NO = re.compile(r"^\W*(?:no|nope|don'?t|do not|no thanks?|stop|cancel)\b", re.I)

JUDGE = """Homewing is a voice assistant that uses a web browser: it opens sites, searches, looks things up and answers questions with them. Its microphone is on in a room. For each thing that was said, decide whether the speaker wants Homewing to do something.

yes: a command for a web browser, or a question whose answer can be looked up on the web, or a follow-up to what Homewing just did.
no: people talking to each other or on the phone, anything that takes hands or a person in the room, plans and errands, remarks, telling what someone did or searched before, stories, television, adverts and their offers, reading aloud, dictation, thinking aloud, half sentences, filler.

Said: "look up the opening hours of the Louvre"
yes
Said: "what are you making for dinner tonight"
no
Said: "close the door it's freezing"
no
Said: "who won the match last night"
yes
Said: "I looked it up on their site and it was sold out"
no
Said: "scroll down a bit"
yes
Said: "visit our website today and save twenty percent"
no
Said: "and then she opened the letter and started to cry"
no
Said: "cheap hotels in Rome"
yes
Said: "we saw one on eBay last week"
no
Said: "yeah no that makes sense"
no"""


def named(text: str) -> tuple[bool, str]:
    """Whether Homewing was called by its name, and the request without it. Talking about Homewing does not call it."""
    for where in (_FIRST, _LAST):
        if where.search(text):
            return True, where.sub("", text, count=1).strip()
    return bool(re.fullmatch(rf"\W*{_NAME}\W*", text, re.I)), text.strip()


def nameless(text: str) -> str:
    """For the voice: Homewing must not call itself."""
    return re.sub(rf"\b{_NAME}", "I", text, flags=re.I)


def halts(text: str) -> bool:
    """Something short with a word for stopping in it. Stopping for nothing does little harm, not stopping might."""
    return len(text.split()) <= 5 and bool(_HALT.search(text))


def echoes(text: str, answer: str) -> bool:
    """Whether this is Homewing's own spoken answer coming back through the microphone."""
    words = re.findall(r"[^\W_]+", text.lower())
    return len(words) > 1 and sum(w in set(re.findall(r"[^\W_]+", answer.lower())) for w in words) > 0.8 * len(words)


def judge(text: str, model: str, before: str = "") -> bool | None:
    """Whether this was meant for Homewing, as the small model on this computer sees it. None without an answer."""
    said = (f"Homewing was just asked: {json.dumps(before[:200])}\n" if before else "") + f"Said: {json.dumps(text[:400])}"
    body = {"model": model, "stream": False, "think": False, "keep_alive": "30m", "options": {"temperature": 0, "num_predict": 3},
            "messages": [{"role": "system", "content": JUDGE}, {"role": "user", "content": said + "\nAnswer yes or no."}]}  # fmt: skip
    ask = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(), {"content-type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ask, timeout=20) as r:
            word = json.load(r)["message"]["content"].strip().lower()
    except (OSError, ValueError, KeyError):
        return None
    return True if word.startswith("yes") else False if word.startswith("no") else None


def wake(model: str, rules: str = "") -> None:
    """Load the model on this computer and keep it for half an hour, instead of Ollama's five minutes."""
    body = {"model": model, "stream": False, "think": False, "keep_alive": "30m", "options": {"num_predict": 1},
            "messages": [{"role": "system", "content": rules}, {"role": "user", "content": "Page: (none)"}] if rules else []}  # fmt: skip
    ask = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(ask, timeout=60) as r:
        r.read()


async def microphone(rate: int = 16000):
    """Sound from the microphone, for hours. Empty sound marks a gap: headphones that went away, or the Mac that slept."""
    import sounddevice as sd

    loop, failed = asyncio.get_running_loop(), 0
    while True:
        heard: deque[bytes] = deque(maxlen=300)  # about ten seconds. Older sound is dropped, not acted on late
        more = asyncio.Event()

        def put(pcm: bytes, heard=heard, more=more) -> None:
            heard.append(pcm)
            more.set()

        def take(data, frames, t, status, put=put) -> None:
            with contextlib.suppress(RuntimeError):  # the program is ending
                loop.call_soon_threadsafe(put, bytes(data))

        stream, turns = None, threading.Lock()  # so that it is never closed while it is still starting

        def start(stream=None, turns=turns) -> None:
            with turns:
                stream.start()

        def close(stream=None, turns=turns) -> None:
            with turns:
                stream.close()

        try:
            stream = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", blocksize=rate * 30 // 1000, callback=take)
            await asyncio.to_thread(start, stream)
            while True:
                await asyncio.wait_for(more.wait(), 3)
                more.clear()
                failed = 0
                while heard:
                    yield heard.popleft(), rate
                    await asyncio.sleep(0)
        except (asyncio.TimeoutError, sd.PortAudioError) as exc:
            failed += 1
            if failed > 4:
                raise RuntimeError("The microphone stopped working. Check it, then turn listening on again.") from exc
        finally:
            if stream is not None:  # first of all the microphone goes off, whatever else is happening
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(asyncio.to_thread(close, stream)), 3)
        yield b"", rate
        await asyncio.sleep(failed)
        with contextlib.suppress(Exception):  # so that it finds the microphones that are there now
            sd._terminate()
            sd._initialize()


async def hear(chunks, said: asyncio.Queue, deaf: Callable[[], bool], level: Callable[[float], None]) -> None:
    """Put each thing that is said in the queue, as sound. Nothing is kept once it has been written out."""
    from freefall.audio import EnergyVAD
    from freefall.audio.vad import rms_dbfs

    vad, n, levels = None, 0, deque(maxlen=166)  # the last five seconds
    began = ended = 0.0
    cut = False  # in the middle of talk that went on too long to be a request
    async with contextlib.aclosing(chunks if chunks is not None else microphone()) as sound:
        async for pcm, rate in sound:
            if not pcm or deaf():
                vad, cut = None, False  # what was half heard goes too
                continue
            vad = vad or EnergyVAD(rate=rate, hangover_ms=900, noise_escape_ms=1500, margin_db=10)
            n += 1
            levels.append(rms_dbfs(pcm))
            if n % 16 == 0 and len(levels) == levels.maxlen:  # a fan or music is the room, not speech
                vad.noise_db = max(-60.0, sorted(levels)[len(levels) // 10])
            if n % 3 == 0:
                a = array("h", pcm)
                level(round(min(1.0, math.sqrt(sum(x * x for x in a) / max(1, len(a))) / 6000), 2))
            for event in vad.feed(pcm, emit_speech=False):
                if event.kind == "start":
                    began = event.t
                elif event.kind == "end":
                    whole = event.t - began < vad.max_utterance_s - 1
                    # The half that comes after a cut starts at once; a new request comes after a pause.
                    if whole and not (cut and began - ended < 0.5):
                        if said.full():
                            said.get_nowait()
                        said.put_nowait((event.pcm, rate))
                        cut = False
                    elif not whole:
                        cut = True
                    ended = event.t
