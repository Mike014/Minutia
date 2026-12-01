"""Copy text to the Windows clipboard, excluded from clipboard history and cloud sync.

Windows keeps every copy in clipboard history (Win+V) and may sync it to other
devices. Meeting notes should not end up there. Windows honours three registered
formats that opt a copy out:
https://learn.microsoft.com/windows/win32/dataxchg/clipboard-formats#cloud-clipboard-and-clipboard-history-formats
Qt does not publish custom formats reliably, so this goes through Win32 directly.
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

PRIVATE_FORMATS = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    return user32, kernel32


def _global(kernel32, payload: bytes):
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    if not handle:
        raise OSError(ctypes.get_last_error(), "GlobalAlloc failed")
    ptr = kernel32.GlobalLock(handle)
    ctypes.memmove(ptr, payload, len(payload))
    kernel32.GlobalUnlock(handle)
    return handle


def copy_private(text: str) -> None:
    if sys.platform != "win32":
        raise OSError("Windows only")
    user32, kernel32 = _api()
    for _ in range(10):  # another app may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError(ctypes.get_last_error(), "OpenClipboard failed")
    try:
        user32.EmptyClipboard()
        items = [(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))]
        items += [(user32.RegisterClipboardFormatW(name), b"\x00\x00\x00\x00") for name in PRIVATE_FORMATS]
        for fmt, payload in items:
            handle = _global(kernel32, payload)
            if not user32.SetClipboardData(fmt, handle):
                kernel32.GlobalFree(handle)  # ownership not transferred
                raise OSError(ctypes.get_last_error(), "SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def has_private_formats() -> dict[str, bool]:
    user32, _ = _api()
    return {n: bool(user32.IsClipboardFormatAvailable(user32.RegisterClipboardFormatW(n))) for n in PRIVATE_FORMATS}
