"""Program entry point.

Run from the project root:
    python src/main.py
    python src/main.py --demo
    python src/main.py --debug --no-lcu
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QFont

from src.app import AssistantApp, create_application
from src.core.logging_setup import setup_logging
from src.core.paths import ensure_runtime_dirs
from src.core.settings import SettingsManager

log = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="英雄联盟海克斯大乱斗实时助手")
    parser.add_argument("--demo", action="store_true", help="使用演示数据启动，不连接 LCU")
    parser.add_argument("--no-lcu", action="store_true", help="不连接英雄联盟客户端")
    parser.add_argument("--debug", action="store_true", help="输出调试日志")
    parser.add_argument("--debug-vision", action="store_true", help="启动后导出一次 F9 视觉调试包")
    parser.add_argument("--screenshot", default="", help="启动演示并保存窗口截图后退出")
    parser.add_argument("--quit-after", type=float, default=0.0, help="N 秒后自动退出（调试用）")
    parser.add_argument("--settings", default="", help="使用自定义 settings.json")
    parser.add_argument("--version", action="store_true", help="打印版本后退出")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.version:
        from src import __version__

        print(__version__)
        return 0
    if args.screenshot:
        args.demo = True
    setup_logging(debug=args.debug)
    ensure_runtime_dirs()
    settings_path = Path(args.settings) if args.settings else None
    try:
        settings = SettingsManager(settings_path)
    except Exception:
        log.exception("Could not load settings")
        return 2
    for warning in settings.warnings:
        log.warning("settings: %s", warning)

    app = create_application([sys.argv[0]])
    app.setStyle("Fusion")
    font = QFont(settings.settings.ui.font_family, 9)
    app.setFont(font)
    assistant = AssistantApp(app, settings, args)
    assistant.start()
    try:
        return int(app.exec())
    except KeyboardInterrupt:
        assistant._cleanup()
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
