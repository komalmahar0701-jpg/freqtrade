"""Microphone and speaker through Windows' own winmm library, so nothing unsigned is needed."""

import ctypes
import time
from ctypes import wintypes


class SoundError(Exception):
    pass


class _Format(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [
        ("tag", wintypes.WORD),
        ("channels", wintypes.WORD),
        ("rate", wintypes.DWORD),
        ("bytes_per_second", wintypes.DWORD),
        ("block", wintypes.WORD),
        ("bits", wintypes.WORD),
        ("extra", wintypes.WORD),
    ]


class _Header(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.c_void_p),
        ("length", wintypes.DWORD),
        ("recorded", wintypes.DWORD),
        ("user", ctypes.c_void_p),
        ("flags", wintypes.DWORD),
        ("loops", wintypes.DWORD),
        ("next", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


DONE = 1
ANY_DEVICE = wintypes.UINT(-1)


def _call(name: str, *arguments) -> None:
    code = getattr(ctypes.WinDLL("winmm"), name)(*arguments)
    if code:
        raise SoundError(f"{name}: {code}")


def _open(name: str, rate: int) -> ctypes.c_void_p:
    handle = ctypes.c_void_p()
    form = _Format(1, 1, rate, rate * 2, 2, 16, 0)
    _call(name, ctypes.byref(handle), ANY_DEVICE, ctypes.byref(form), None, None, 0)
    return handle


def record_blocks(rate: int, samples: int):
    """Yields blocks of 16-bit samples from the default microphone until it is closed."""
    size = ctypes.sizeof(_Header)
    handle = _open("waveInOpen", rate)
    buffers = [ctypes.create_string_buffer(samples * 2) for _ in range(8)]
    headers = [_Header(ctypes.addressof(buffer), samples * 2) for buffer in buffers]
    try:
        for header in headers:
            _call("waveInPrepareHeader", handle, ctypes.byref(header), size)
            _call("waveInAddBuffer", handle, ctypes.byref(header), size)
        _call("waveInStart", handle)
        while True:
            for header, buffer in zip(headers, buffers, strict=True):
                deadline = time.monotonic() + 3
                while not header.flags & DONE:
                    if time.monotonic() > deadline:
                        raise SoundError("no sound arrives")
                    time.sleep(0.01)
                yield buffer.raw[: header.recorded]
                _call("waveInAddBuffer", handle, ctypes.byref(header), size)
    finally:
        winmm = ctypes.WinDLL("winmm")
        winmm.waveInReset(handle)
        for header in headers:
            winmm.waveInUnprepareHeader(handle, ctypes.byref(header), size)
        winmm.waveInClose(handle)


class Player:
    """Keeps the speaker open, because the first moment after opening it is often lost."""

    def __init__(self, rate: int):
        self.rate = rate
        self.handle = None

    def play(self, samples: bytes, cancelled) -> None:
        """Plays 16-bit samples; stops at once when cancelled."""
        if self.handle is None:
            self.handle = _open("waveOutOpen", self.rate)
            samples = bytes(self.rate * 3 // 10 * 2) + samples
        size = ctypes.sizeof(_Header)
        data = ctypes.create_string_buffer(samples, len(samples))
        header = _Header(ctypes.addressof(data), len(data))
        try:
            _call("waveOutPrepareHeader", self.handle, ctypes.byref(header), size)
            _call("waveOutWrite", self.handle, ctypes.byref(header), size)
            deadline = time.monotonic() + len(data) / 2 / self.rate + 5
            while not header.flags & DONE:
                if cancelled() or time.monotonic() > deadline:
                    _call("waveOutReset", self.handle)
                    break
                time.sleep(0.02)
            _call("waveOutUnprepareHeader", self.handle, ctypes.byref(header), size)
        except SoundError:  # for example unplugged headphones: open the new speaker next time
            winmm = ctypes.WinDLL("winmm")
            winmm.waveOutReset(self.handle)
            winmm.waveOutClose(self.handle)
            self.handle = None
            raise
