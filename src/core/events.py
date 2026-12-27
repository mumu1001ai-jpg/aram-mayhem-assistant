"""Event topic names shared by backend workers and the UI."""

from __future__ import annotations


class Topics:
    # LCU / game flow
    LCU_STATUS = "lcu.status"
    LCU_PHASE = "lcu.phase"
    CHAMP_SELECT = "lcu.champ_select"
    GAME_STARTED = "game.started"
    GAME_ENDED = "game.ended"

    # Data
    DATA_READY = "data.ready"
    DATA_ERROR = "data.error"
    DATA_REFRESHED = "data.refreshed"

    # Vision
    VISION_STATUS = "vision.status"
    AUGMENTS_DETECTED = "vision.augments"
    VISION_ERROR = "vision.error"

    # UI / app
    UI_TOAST = "ui.toast"
    UI_PHASE_CHANGED = "ui.phase"
    RESCAN_REQUESTED = "app.rescan"
    APP_CLOSING = "app.closing"
