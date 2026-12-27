"""Typed application settings with validation and atomic persistence."""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .paths import DEFAULT_SETTINGS_PATH, PROJECT_ROOT, ensure_runtime_dirs

log = logging.getLogger(__name__)


@dataclass
class WindowSettings:
    x: int | None = None
    y: int | None = None
    width: int = 420
    height: int = 680
    min_width: int = 360
    opacity: float = 0.97
    always_on_top: bool = True
    mini: bool = False
    click_through: bool = False
    edge_hide: bool = True
    edge_hide_ratio: float = 0.55
    edge_hover_delay_ms: int = 400


@dataclass
class LCUSettings:
    enabled: bool = True
    poll_interval: float = 1.0
    use_websocket: bool = True
    reconnect_interval: float = 5.0
    request_timeout: float = 3.0
    install_dir: str = ""


@dataclass
class HotkeySettings:
    enabled: bool = True
    toggle_visible: str = "Ctrl+Shift+H"
    toggle_mini: str = "Ctrl+Shift+M"
    rescan_augments: str = "Ctrl+Shift+R"
    toggle_click_through: str = "Ctrl+Shift+L"
    debug_vision: str = "F9"
    wake_overlay: str = "Shift+Z"
    scan_augments_hotkey: str = "Shift+X"
    wake_overlay_enabled: bool = False


@dataclass
class VisionSettings:
    enabled: bool = True
    interval: float = 0.25
    region: list[float] = field(default_factory=lambda: [0.06, 0.12, 0.88, 0.76])
    augment_title_strip: list[float] = field(default_factory=lambda: [0.08, 0.38, 0.84, 0.055])
    card_merge_gap_ratio: float = 0.025
    ocr_closed_threshold: float = 0.65
    debug_vision: bool = False
    ocr_min_confidence: float = 0.45
    match_threshold: float = 0.72
    min_matches: int = 2
    cooldown: float = 8.0


@dataclass
class DataSettings:
    seed_file: str = "data/seed_16.23.json"
    cache_file: str = "data/cache/stats.sqlite3"
    stats_url: str = ""
    auto_refresh: bool = False
    refresh_hours: float = 24.0


@dataclass
class UISettings:
    language: str = "zh_CN"
    font_family: str = "Microsoft YaHei UI"
    exclude_from_capture: bool = True


@dataclass
class DemoSettings:
    enabled: bool = False


@dataclass
class MMRSettings:
    enabled: bool = True
    cache_ttl_minutes: float = 30.0
    sample_matches: int = 30
    base_mmr: int = 1500
    concurrency: int = 2
    request_interval: float = 0.15
    refresh_cooldown_seconds: float = 10.0
    auto_scan_tab: bool = True


@dataclass
class Settings:
    version: int = 1
    window: WindowSettings = field(default_factory=WindowSettings)
    hotkeys: HotkeySettings = field(default_factory=HotkeySettings)
    lcu: LCUSettings = field(default_factory=LCUSettings)
    vision: VisionSettings = field(default_factory=VisionSettings)
    data: DataSettings = field(default_factory=DataSettings)
    ui: UISettings = field(default_factory=UISettings)
    demo: DemoSettings = field(default_factory=DemoSettings)
    mmr: MMRSettings = field(default_factory=MMRSettings)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> Settings:
        defaults = asdict(cls())
        section_types = {
            "window": WindowSettings,
            "hotkeys": HotkeySettings,
            "lcu": LCUSettings,
            "vision": VisionSettings,
            "data": DataSettings,
            "ui": UISettings,
            "demo": DemoSettings,
            "mmr": MMRSettings,
        }

        def merged(section: str) -> dict[str, Any]:
            base = copy.deepcopy(defaults.get(section, {}))
            incoming = raw.get(section, {}) if isinstance(raw, dict) else {}
            if not isinstance(incoming, dict):
                incoming = {}
            allowed = {item.name for item in fields(section_types[section])}
            base.update({key: value for key, value in incoming.items() if key in allowed})
            return base

        return cls(
            version=int((raw or {}).get("version", defaults["version"])),
            window=WindowSettings(**merged("window")),
            hotkeys=HotkeySettings(**merged("hotkeys")),
            lcu=LCUSettings(**merged("lcu")),
            vision=VisionSettings(**merged("vision")),
            data=DataSettings(**merged("data")),
            ui=UISettings(**merged("ui")),
            demo=DemoSettings(**merged("demo")),
            mmr=MMRSettings(**merged("mmr")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def validate(self) -> list[str]:
        warnings: list[str] = []
        w = self.window
        w.width = max(320, min(1000, int(w.width)))
        w.height = max(320, min(1400, int(w.height)))
        w.min_width = max(300, min(w.width, int(w.min_width)))
        w.opacity = max(0.35, min(1.0, float(w.opacity)))
        w.edge_hide_ratio = max(0.25, min(0.8, float(w.edge_hide_ratio)))
        w.edge_hover_delay_ms = max(100, min(1500, int(w.edge_hover_delay_ms)))
        if w.x is not None:
            w.x = int(w.x)
        if w.y is not None:
            w.y = int(w.y)

        self.lcu.poll_interval = max(0.4, min(10.0, float(self.lcu.poll_interval)))
        self.lcu.reconnect_interval = max(1.0, min(60.0, float(self.lcu.reconnect_interval)))
        self.lcu.request_timeout = max(1.0, min(30.0, float(self.lcu.request_timeout)))

        self.vision.interval = max(0.15, min(15.0, float(self.vision.interval)))
        self.vision.ocr_min_confidence = max(0.0, min(0.99, float(self.vision.ocr_min_confidence)))
        self.vision.match_threshold = max(0.4, min(1.0, float(self.vision.match_threshold)))
        self.vision.ocr_closed_threshold = max(0.4, min(1.0, float(self.vision.ocr_closed_threshold)))
        self.vision.card_merge_gap_ratio = max(0.005, min(0.12, float(self.vision.card_merge_gap_ratio)))
        self.vision.min_matches = max(1, min(6, int(self.vision.min_matches)))
        self.vision.cooldown = max(0.0, min(120.0, float(self.vision.cooldown)))

        for attr, default in (
            ("region", [0.06, 0.12, 0.88, 0.76]),
            ("augment_title_strip", [0.08, 0.38, 0.84, 0.055]),
        ):
            region = getattr(self.vision, attr)
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                warnings.append(f"vision.{attr} 无效，已恢复默认区域")
                setattr(self.vision, attr, default)
                continue
            x, y, width, height = (float(v) for v in region)
            x = max(0.0, min(0.99, x))
            y = max(0.0, min(0.99, y))
            width = max(0.05, min(1.0 - x, width))
            height = max(0.005, min(1.0 - y, height))
            setattr(self.vision, attr, [round(x, 4), round(y, 4), round(width, 4), round(height, 4)])

        self.data.refresh_hours = max(0.25, min(24 * 30, float(self.data.refresh_hours)))
        self.mmr.cache_ttl_minutes = max(1.0, min(24 * 60.0, float(self.mmr.cache_ttl_minutes)))
        self.mmr.sample_matches = max(5, min(60, int(self.mmr.sample_matches)))
        self.mmr.base_mmr = max(1000, min(2200, int(self.mmr.base_mmr)))
        self.mmr.concurrency = max(1, min(4, int(self.mmr.concurrency)))
        self.mmr.request_interval = max(0.05, min(2.0, float(self.mmr.request_interval)))
        self.mmr.refresh_cooldown_seconds = max(0.0, min(120.0, float(self.mmr.refresh_cooldown_seconds)))
        return warnings

    def seed_path(self) -> Path:
        path = Path(self.data.seed_file).expanduser()
        return path if path.is_absolute() else (PROJECT_ROOT / path)


class SettingsManager:
    """Thread-safe settings holder.

    The first load deep-merges the JSON file over dataclass defaults, so old
    configuration files keep working after new options are added.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else DEFAULT_SETTINGS_PATH
        self._lock = threading.RLock()
        self._settings = Settings()
        self.warnings: list[str] = []
        self.load()

    @property
    def settings(self) -> Settings:
        with self._lock:
            return self._settings

    def load(self) -> Settings:
        ensure_runtime_dirs()
        raw: dict[str, Any] = {}
        warnings: list[str] = []
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    raw = loaded
                else:
                    warnings.append("settings.json 顶层不是对象，已使用默认配置")
            except (OSError, json.JSONDecodeError) as exc:
                backup = self.path.with_suffix(self.path.suffix + ".broken")
                try:
                    self.path.replace(backup)
                except OSError:
                    pass
                warnings.append(f"settings.json 读取失败（{exc}），已使用默认配置")
                log.warning("Failed to load settings: %s", exc)
        else:
            warnings.append("未找到 settings.json，已使用内置默认配置")

        try:
            settings = Settings.from_dict(raw)
        except (TypeError, ValueError) as exc:
            warnings.append(f"配置结构无效（{exc}），已恢复默认设置")
            settings = Settings()
        try:
            warnings.extend(settings.validate())
        except (TypeError, ValueError) as exc:
            warnings.append(f"配置值无效（{exc}），已恢复默认设置")
            settings = Settings()
            settings.validate()
        with self._lock:
            self._settings = settings
            self.warnings = warnings
        if not self.path.exists():
            self.save()
        return settings

    def save(self) -> None:
        with self._lock:
            payload = self._settings.to_dict()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="settings-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp_name, self.path)
        finally:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass

    def update(self, **changes: Any) -> None:
        """Update top-level sections (or ``version``) and persist."""

        with self._lock:
            for key, value in changes.items():
                if key == "version":
                    self._settings.version = int(value)
                elif hasattr(self._settings, key):
                    current = getattr(self._settings, key)
                    if isinstance(value, dict):
                        for sub_key, sub_value in value.items():
                            setattr(current, sub_key, sub_value)
                    else:
                        setattr(self._settings, key, value)
            self._settings.validate()
        self.save()

    def save_window_geometry(self, x: int, y: int, width: int, height: int) -> None:
        with self._lock:
            self._settings.window.x = int(x)
            self._settings.window.y = int(y)
            self._settings.window.width = int(width)
            self._settings.window.height = int(height)
        self.save()
