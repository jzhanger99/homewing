"""Whether a program on this Mac is making sound, as macOS itself sees it. A web page can hide that from a question in the page."""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys

_AUDIO = "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
_lib = None


class _Address(ctypes.Structure):
    _fields_ = [("what", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _get(thing: int, what: str, room: int = 1) -> list[int]:
    where = _Address(*(struct.unpack(">I", s)[0] for s in (what.encode(), b"glob")), 0)
    out, size = (ctypes.c_uint32 * room)(), ctypes.c_uint32(4 * room)
    if _lib.AudioObjectGetPropertyData(ctypes.c_uint32(thing), ctypes.byref(where), 0, None, ctypes.byref(size), out):
        raise OSError(what)
    return list(out[: size.value // 4])


def playing() -> set[int] | None:
    """The process ids of the programs that send sound out. None where macOS cannot tell (before 14.2, or not a Mac)."""
    global _lib
    if sys.platform != "darwin":
        return None
    try:
        _lib = _lib or ctypes.CDLL(_AUDIO)
        out = set()
        for thing in _get(1, "prs#", 2048):
            try:
                if _get(thing, "piro")[0]:
                    out.add(_get(thing, "ppid")[0])
            except OSError:  # it ended just now
                continue
        return out
    except OSError:
        return None


def ours(pids: set[int]) -> set[int]:
    """Those that this program started, directly or not."""
    if not pids:
        return set()
    rows = subprocess.run(["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=5).stdout.split()
    parent = dict(zip(map(int, rows[::2]), map(int, rows[1::2])))
    out = set()
    for pid in pids:
        up, seen = pid, set()
        while up > 1 and up not in seen:
            if up == os.getpid():
                out.add(pid)
                break
            seen.add(up)
            up = parent.get(up, 0)
    return out
