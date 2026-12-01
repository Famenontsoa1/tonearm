"""Core Audio calls PortAudio doesn't make: exclusive ("hog") mode and the device's sample rate.

Everything here is best effort. When a call fails, bit-perfect playback still switches the device to the file's
rate through PortAudio; it just can't keep other apps from mixing in, and the player says so.

GUESS: written against Apple's documented C API (AudioHardware.h) through ctypes. Not yet tried on a Mac.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


SYSTEM_OBJECT = 1
DEVICES = _fourcc("dev#")
NAME = _fourcc("lnam")
HOG_MODE = _fourcc("oink")
NOMINAL_RATE = _fourcc("nsrt")
AVAILABLE_RATES = _fourcc("nsr#")
SCOPE_GLOBAL = _fourcc("glob")
ELEMENT_MAIN = 0
UTF8 = 0x08000100


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


class _Range(ctypes.Structure):
    _fields_ = [("minimum", ctypes.c_double), ("maximum", ctypes.c_double)]


_ca = _cf = None


def _libs():
    global _ca, _cf
    if sys.platform != "darwin":
        return None, None
    if _ca is None:
        try:
            _ca = ctypes.CDLL(ctypes.util.find_library("CoreAudio") or
                              "/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
            _cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation") or
                              "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError:
            _ca = _cf = False
            return None, None
        P, U32 = ctypes.c_void_p, ctypes.c_uint32
        _ca.AudioObjectGetPropertyDataSize.argtypes = [U32, ctypes.POINTER(_Address), U32, P, ctypes.POINTER(U32)]
        _ca.AudioObjectGetPropertyData.argtypes = [U32, ctypes.POINTER(_Address), U32, P, ctypes.POINTER(U32), P]
        _ca.AudioObjectSetPropertyData.argtypes = [U32, ctypes.POINTER(_Address), U32, P, U32, P]
        for f in (_ca.AudioObjectGetPropertyDataSize, _ca.AudioObjectGetPropertyData, _ca.AudioObjectSetPropertyData):
            f.restype = ctypes.c_int32
        _cf.CFStringGetLength.argtypes = [P]
        _cf.CFStringGetLength.restype = ctypes.c_long
        _cf.CFStringGetCString.argtypes = [P, ctypes.c_char_p, ctypes.c_long, U32]
        _cf.CFStringGetCString.restype = ctypes.c_bool
        _cf.CFRelease.argtypes = [P]
    return (_ca, _cf) if _ca else (None, None)


def _address(selector: int) -> _Address:
    return _Address(selector, SCOPE_GLOBAL, ELEMENT_MAIN)


def _get(obj: int, selector: int, ctype):
    ca, _ = _libs()
    if ca is None:
        return None
    value = ctype()
    size = ctypes.c_uint32(ctypes.sizeof(value))
    if ca.AudioObjectGetPropertyData(obj, ctypes.byref(_address(selector)), 0, None, ctypes.byref(size),
                                     ctypes.byref(value)) != 0:
        return None
    return value


def _get_array(obj: int, selector: int, ctype) -> list:
    ca, _ = _libs()
    if ca is None:
        return []
    size = ctypes.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(_address(selector)), 0, None, ctypes.byref(size)) != 0:
        return []
    n = size.value // ctypes.sizeof(ctype)
    if n <= 0:
        return []
    arr = (ctype * n)()
    if ca.AudioObjectGetPropertyData(obj, ctypes.byref(_address(selector)), 0, None, ctypes.byref(size), arr) != 0:
        return []
    return list(arr)


def _name(dev: int) -> str | None:
    ca, cf = _libs()
    if ca is None:
        return None
    ref = _get(dev, NAME, ctypes.c_void_p)
    if ref is None or not ref.value:
        return None
    try:
        n = cf.CFStringGetLength(ref.value) * 4 + 1
        buf = ctypes.create_string_buffer(n)
        if not cf.CFStringGetCString(ref.value, buf, n, UTF8):
            return None
        return buf.value.decode("utf-8", "replace")
    finally:
        cf.CFRelease(ref.value)


def find_device(name: str) -> int | None:
    """The Core Audio device ID for a device PortAudio lists under this name."""
    for dev in _get_array(SYSTEM_OBJECT, DEVICES, ctypes.c_uint32):
        if _name(dev) == name:
            return dev
    return None


def nominal_rate(dev: int) -> int | None:
    v = _get(dev, NOMINAL_RATE, ctypes.c_double)
    return int(round(v.value)) if v is not None else None


def set_nominal_rate(dev: int, rate: int) -> bool:
    ca, _ = _libs()
    if ca is None:
        return False
    v = ctypes.c_double(float(rate))
    return ca.AudioObjectSetPropertyData(dev, ctypes.byref(_address(NOMINAL_RATE)), 0, None,
                                         ctypes.sizeof(v), ctypes.byref(v)) == 0


def available_rates(dev: int) -> list[tuple[float, float]]:
    return [(r.minimum, r.maximum) for r in _get_array(dev, AVAILABLE_RATES, _Range)]


def supports_rate(dev: int, rate: int) -> bool | None:
    ranges = available_rates(dev)
    if not ranges:
        return None
    return any(lo - 0.5 <= rate <= hi + 0.5 for lo, hi in ranges)


def hog_owner(dev: int) -> int | None:
    v = _get(dev, HOG_MODE, ctypes.c_int32)
    return v.value if v is not None else None


def _toggle_hog(dev: int) -> int | None:
    """Setting the property toggles it: it takes hog mode when nobody has it and gives it back when this process has
    it. Returns the new owner."""
    ca, _ = _libs()
    if ca is None:
        return None
    pid = ctypes.c_int32(os.getpid())
    if ca.AudioObjectSetPropertyData(dev, ctypes.byref(_address(HOG_MODE)), 0, None, ctypes.sizeof(pid),
                                     ctypes.byref(pid)) != 0:
        return None
    return hog_owner(dev)


def take(dev: int) -> bool:
    """Hog mode: only this process can play on the device until release() (or until it exits)."""
    owner = hog_owner(dev)
    if owner == os.getpid():
        return True
    if owner not in (-1, None):
        return False                      # another app has it
    return _toggle_hog(dev) == os.getpid()


def release(dev: int) -> None:
    if hog_owner(dev) == os.getpid():
        _toggle_hog(dev)
