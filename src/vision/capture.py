"""High-speed game-window capture (Windows + mss).

Exclusive fullscreen can prevent desktop duplication; borderless/windowed mode
is recommended.  The overlay itself is never selected because we look for the
Riot game window class/title explicitly.
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from PIL import Image

log = logging.getLogger(__name__)


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class WindowRect:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def crop_box(self, region: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        x, y, width, height = region
        left = self.left + round(max(0.0, min(1.0, x)) * self.width)
        top = self.top + round(max(0.0, min(1.0, y)) * self.height)
        right = left + max(1, round(max(0.0, min(1.0, width)) * self.width))
        bottom = top + max(1, round(max(0.0, min(1.0, height)) * self.height))
        return (left, top, min(right, self.right), min(bottom, self.bottom))

    def safe_crop_box(self, region: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        """Crop relative to a centered 16:9 safe area.

        On a 21:9 monitor, the card row remains centered in the 16:9 region
        rather than stretching into the ultrawide side bars.
        """

        safe_width = min(self.width, round(self.height * 16 / 9))
        safe_left = self.left + (self.width - safe_width) // 2
        x, y, width, height = region
        left = safe_left + round(max(0.0, min(1.0, x)) * safe_width)
        top = self.top + round(max(0.0, min(1.0, y)) * self.height)
        right = left + max(1, round(max(0.0, min(1.0, width)) * safe_width))
        bottom = top + max(1, round(max(0.0, min(1.0, height)) * self.height))
        return (left, top, min(right, self.right), min(bottom, self.bottom))


@dataclass(frozen=True)
class GameWindow:
    hwnd: int
    title: str
    class_name: str
    rect: WindowRect

    @property
    def size(self) -> tuple[int, int]:
        return (self.rect.width, self.rect.height)


def enable_dpi_awareness() -> None:
    """Make Win32 client coordinates match physical pixels."""

    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        # PER_MONITOR_AWARE_V2, available on Windows 10 1703+.
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        else:  # pragma: no cover - legacy systems
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            log.debug("Could not set DPI awareness", exc_info=True)


if os.name == "nt":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    try:
        _user32.IsWindowVisible.argtypes = [wintypes.HWND]
        _user32.IsWindowVisible.restype = wintypes.BOOL
        _user32.IsIconic.argtypes = [wintypes.HWND]
        _user32.IsIconic.restype = wintypes.BOOL
        _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        _user32.GetClassNameW.restype = ctypes.c_int
        _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        _user32.GetWindowTextLengthW.restype = ctypes.c_int
        _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        _user32.GetWindowTextW.restype = ctypes.c_int
        _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        _user32.GetClientRect.restype = wintypes.BOOL
        _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        _user32.ClientToScreen.restype = wintypes.BOOL
        _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _kernel32.OpenProcess.restype = wintypes.HANDLE
        _kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL
    except AttributeError:
        pass
else:  # pragma: no cover - importable on non-Windows for tests
    _user32 = None
    _kernel32 = None
    _WNDENUMPROC = None


def _process_image_name(hwnd: int) -> str:
    if os.name != "nt" or _user32 is None or _kernel32 is None or not hwnd:
        return ""
    try:
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = _kernel32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(size.value)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value.casefold()
        finally:
            _kernel32.CloseHandle(handle)
    except OSError:
        return ""
    return ""


def _window_text(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def _client_rect(hwnd: int) -> WindowRect | None:
    rect = wintypes.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    if rect.right - rect.left < 640 or rect.bottom - rect.top < 480:
        return None
    point = wintypes.POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    return WindowRect(
        left=int(point.x),
        top=int(point.y),
        width=int(rect.right - rect.left),
        height=int(rect.bottom - rect.top),
    )


def find_game_window() -> GameWindow | None:
    """Return the largest visible Riot game window, if any."""

    if os.name != "nt" or _user32 is None:
        return None
    candidates: list[tuple[int, GameWindow]] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                return True
            class_name = _class_name(hwnd)
            if class_name == "RCLIENT":
                return True
            title = _window_text(hwnd)
            lowered = title.casefold().strip()
            if "leagueclient" in lowered:
                return True
            proc_image = _process_image_name(int(hwnd))
            if "leagueclient" in proc_image:
                return True
            is_game_class = class_name in {"RiotWindowClass", "RiotWindowClassGame"}
            is_game_exe = proc_image.endswith("\\league of legends.exe")
            # Do not accept LCU lobby client or browser tabs that merely share
            # the game's title; only the actual game window is safe.
            is_game_title = (
                lowered
                in {
                    "league of legends",
                    "league of legends (tm) client",
                    "英雄联盟",
                    "英雄联盟客户端",
                }
                and class_name not in {"Chrome_WidgetWin_1", "MozillaWindowClass"}
            )
            if not (is_game_class or is_game_exe or is_game_title):
                return True
            rect = _client_rect(hwnd)
            if rect is None:
                return True
            priority = 2 if (is_game_class or is_game_exe) else 1
            candidates.append(
                (priority, GameWindow(hwnd=int(hwnd), title=title, class_name=class_name, rect=rect))
            )
        except Exception:
            log.debug("Window enumeration failed for hwnd=%s", hwnd, exc_info=True)
        return True

    try:
        _user32.EnumWindows(_WNDENUMPROC(callback), 0)
    except Exception as exc:
        raise CaptureError(f"枚举游戏窗口失败: {exc}") from exc
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1].rect.width * item[1].rect.height))[1]


class ScreenCapture:
    def __init__(self) -> None:
        self._sct: Any = None
        self._lock = None
        try:
            import threading

            self._lock = threading.RLock()
        except Exception:
            pass

    def _ensure(self) -> Any:
        if self._sct is None:
            try:
                import mss

                self._sct = mss.mss()
            except Exception as exc:
                raise CaptureError(f"无法初始化屏幕捕获（mss）: {exc}") from exc
        return self._sct

    def grab(self, rect: WindowRect | tuple[int, int, int, int]) -> Image.Image:
        if isinstance(rect, WindowRect):
            bbox = (rect.left, rect.top, rect.width, rect.height)
        else:
            bbox = tuple(rect)
        left, top, width, height = (int(v) for v in bbox)
        if width <= 0 or height <= 0:
            raise CaptureError("截屏区域为空")
        try:
            sct = self._ensure()
            with self._lock if self._lock else _nullcontext():
                shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
                return Image.frombytes("RGB", shot.size, shot.rgb)
        except CaptureError:
            raise
        except Exception as exc:
            raise CaptureError(f"截屏失败: {exc}") from exc

    def grab_game(self, region: tuple[float, float, float, float]) -> tuple[Image.Image, GameWindow]:
        window = find_game_window()
        if window is None:
            raise CaptureError("未找到英雄联盟游戏窗口（请先进入对局）")
        left, top, right, bottom = window.rect.crop_box(region)
        if right <= left or bottom <= top:
            raise CaptureError("裁剪区域超出游戏窗口")
        image = self.grab((left, top, right - left, bottom - top))
        return image, window

    def grab_game_safe(self, region: tuple[float, float, float, float]) -> tuple[Image.Image, GameWindow]:
        """Capture inside a centered 16:9 safe area (ultrawide friendly)."""

        window = find_game_window()
        if window is None:
            raise CaptureError("未找到英雄联盟游戏窗口（请先进入对局）")
        left, top, right, bottom = window.rect.safe_crop_box(region)
        if right <= left or bottom <= top:
            raise CaptureError("裁剪区域超出游戏窗口")
        image = self.grab((left, top, right - left, bottom - top))
        return image, window

    def grab_fullscreen(self) -> Image.Image:
        try:
            sct = self._ensure()
            monitor = sct.monitors[0]
            with self._lock if self._lock else _nullcontext():
                shot = sct.grab(monitor)
                return Image.frombytes("RGB", shot.size, shot.rgb)
        except Exception as exc:
            raise CaptureError(f"全屏截取失败: {exc}") from exc

    def close(self) -> None:
        sct = self._sct
        self._sct = None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass


class _nullcontext:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc_info: object) -> None:
        return None


def wait_for_game_window(timeout: float = 15.0, interval: float = 0.5) -> GameWindow | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window = find_game_window()
        if window is not None:
            return window
        time.sleep(interval)
    return None
