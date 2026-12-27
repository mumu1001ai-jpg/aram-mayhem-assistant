"""Global hotkeys without a keyboard hook.

On Windows we poll ``GetAsyncKeyState`` in a daemon thread.  That is less
invasive than a low-level hook and does not require administrator rights.  The
callbacks run on the polling thread, so the UI controller wraps them in a Qt
signal before touching widgets.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

_VK_MODIFIERS = {
    "CTRL": 0x11,
    "CONTROL": 0x11,
    "SHIFT": 0x10,
    "ALT": 0x12,
    "WIN": 0x5B,
    "META": 0x5B,
    "CMD": 0x5B,
}
_VK_KEYS = {
    **{chr(code): code for code in range(ord("A"), ord("Z") + 1)},
    **{str(code): 0x30 + code for code in range(10)},
    **{f"F{index}": 0x6F + index for index in range(1, 13)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "BACKSPACE": 0x08,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}


@dataclass(frozen=True)
class HotkeySpec:
    name: str
    combo: str
    modifiers: frozenset[int]
    vk: int
    callback: Callable[[], None]


def parse_combo(combo: str) -> tuple[frozenset[int], int]:
    parts = [part.strip().upper() for part in str(combo).replace(" ", "").split("+") if part.strip()]
    if not parts:
        raise ValueError("空热键")
    key = parts[-1]
    modifiers = parts[:-1]
    vk = _VK_KEYS.get(key)
    if vk is None:
        raise ValueError(f"不支持的热键主键: {key}")
    modifier_vks: set[int] = set()
    for modifier in modifiers:
        value = _VK_MODIFIERS.get(modifier)
        if value is None:
            raise ValueError(f"不支持的修饰键: {modifier}")
        modifier_vks.add(value)
    return frozenset(modifier_vks), vk


class GlobalHotkeys:
    def __init__(self) -> None:
        self._specs: dict[str, HotkeySpec] = {}
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._down: set[str] = set()
        self._available = os.name == "nt"
        self._user32 = ctypes.windll.user32 if self._available else None

    @property
    def available(self) -> bool:
        return self._available

    @property
    def names(self) -> list[str]:
        with self._lock:
            return list(self._specs)

    def register(self, name: str, combo: str, callback: Callable[[], None]) -> bool:
        try:
            modifiers, vk = parse_combo(combo)
        except ValueError as exc:
            log.warning("Invalid hotkey %s=%r: %s", name, combo, exc)
            return False
        with self._lock:
            self._specs[name] = HotkeySpec(
                name=name, combo=combo, modifiers=modifiers, vk=vk, callback=callback
            )
        return True

    def start(self) -> None:
        if not self._available:
            log.info("Global hotkeys are only available on Windows")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll, name="global-hotkeys", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _is_down(self, vk: int) -> bool:
        if self._user32 is None:
            return False
        return bool(self._user32.GetAsyncKeyState(vk) & 0x8000)

    def _poll(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                specs = list(self._specs.values())
            for spec in specs:
                active = self._is_down(spec.vk)
                modifiers_ok = all(self._is_down(mod) for mod in spec.modifiers)
                # Reject extra modifiers so Ctrl+Shift+H does not fire for
                # Ctrl+Alt+Shift+H.
                extra = [
                    mod
                    for mod in (0x11, 0x10, 0x12, 0x5B)
                    if mod not in spec.modifiers and self._is_down(mod)
                ]
                triggered = active and modifiers_ok and not extra
                if triggered and spec.name not in self._down:
                    self._down.add(spec.name)
                    try:
                        spec.callback()
                    except Exception:
                        log.exception("Hotkey callback failed: %s", spec.name)
                elif not active:
                    self._down.discard(spec.name)
            time.sleep(0.035)
