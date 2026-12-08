"""Poll/subscribe the LCU and turn it into application events.

Polling is the reliable baseline: one small request per second.  When the
``websockets`` package is available we also subscribe to the LCU WAMP event
stream; events simply wake the poller early, so a broken WebSocket can never
stop updates.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from dataclasses import dataclass
from typing import Any

from ..core.event_bus import EventBus
from ..core.events import Topics
from ..core.settings import SettingsManager
from ..data.models import ChampSelectState
from .connector import LCUAuthError, LCUClient, LCUConnector, LCUCredentials, LCUError, QueueInfo

log = logging.getLogger(__name__)

IN_GAME_PHASES = {"InProgress", "Reconnect"}


@dataclass(frozen=True)
class LCUStatus:
    connected: bool
    phase: str = "Disconnected"
    summoner_name: str = ""
    message: str = ""
    source: str = ""
    updated_at: float = 0.0


@dataclass(frozen=True)
class PhaseEvent:
    phase: str
    queue: QueueInfo
    previous: str = ""


def parse_queue_info(session: dict[str, Any] | None) -> QueueInfo:
    if not isinstance(session, dict):
        return QueueInfo()
    game_data = session.get("gameData") or {}
    if not isinstance(game_data, dict):
        game_data = {}
    queue = game_data.get("queue") or {}
    if not isinstance(queue, dict):
        queue = {}
    queue_id = queue.get("id") or session.get("queueId") or game_data.get("queueId")
    try:
        queue_id_int = int(queue_id) if queue_id is not None else None
    except (TypeError, ValueError):
        queue_id_int = None
    return QueueInfo(
        queue_id=queue_id_int,
        queue_name=str(queue.get("name") or queue.get("shortName") or ""),
        game_mode=str(game_data.get("gameMode") or session.get("gameMode") or ""),
    )


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def parse_champ_select(
    session: dict[str, Any] | None,
    *,
    phase: str = "ChampSelect",
    queue: QueueInfo | None = None,
) -> ChampSelectState:
    if not isinstance(session, dict):
        return ChampSelectState(phase=phase, updated_at=time.time())
    queue = queue or QueueInfo()
    local_cell_id = _as_int(session.get("localPlayerCellId", -1))
    my_team = session.get("myTeam") or []
    if not isinstance(my_team, list):
        my_team = []
    my_champion_id = 0
    ally_ids: list[int] = []
    for member in my_team:
        if not isinstance(member, dict):
            continue
        member_cid = 0
        for key in ("championId", "championPickIntent"):
            value = _as_int(member.get(key))
            if value > 0:
                member_cid = value
                break
        if member_cid > 0 and member_cid not in ally_ids:
            ally_ids.append(member_cid)
        if _as_int(member.get("cellId", -1)) == local_cell_id and member_cid > 0:
            my_champion_id = member_cid

    # Strictly read only publicly revealed enemy champions (championId > 0).
    # In ARAM champ select Riot hides enemies as 0; never fabricate them.
    their_team = session.get("theirTeam") or []
    if not isinstance(their_team, list):
        their_team = []
    enemy_ids: list[int] = []
    for member in their_team:
        if not isinstance(member, dict):
            continue
        cid = _as_int(member.get("championId"))
        if cid > 0 and cid not in enemy_ids:
            enemy_ids.append(cid)

    actions = session.get("actions") or []
    if isinstance(actions, list):
        for group in actions:
            if not isinstance(group, list):
                continue
            for action in group:
                if not isinstance(action, dict):
                    continue
                if _as_int(action.get("actorCellId", -1)) != local_cell_id:
                    continue
                if not action.get("completed", False) and not action.get("isInProgress", False):
                    continue
                value = _as_int(action.get("championId"))
                if value > 0:
                    my_champion_id = value
                    if value not in ally_ids:
                        ally_ids.append(value)
                    break
            if my_champion_id:
                break

    bench_ids: list[int] = []
    bench = session.get("benchChampions") or []
    if not isinstance(bench, list):
        bench = []
    priority: list[int] = []
    for row in bench:
        if isinstance(row, dict):
            cid = _as_int(row.get("championId"))
            is_priority = bool(row.get("isPriority"))
        else:
            cid = _as_int(row)
            is_priority = False
        if cid > 0 and cid != my_champion_id and cid not in bench_ids:
            bench_ids.append(cid)
            if is_priority:
                priority.append(cid)
    if priority:
        bench_ids = [cid for cid in bench_ids if cid in priority] + [
            cid for cid in bench_ids if cid not in priority
        ]

    is_aram = queue.is_aram
    is_mayhem = queue.is_mayhem
    queue_known = bool(queue.queue_id or queue.queue_name or queue.game_mode)
    if not queue_known:
        # During the first frames of champ select the gameflow session may not
        # contain queue data yet.  Keep the panel useful but do not claim that
        # this is definitely Mayhem.
        is_aram = True
        is_mayhem = False
    if not queue.queue_name and queue.queue_id in (450, 920):
        is_aram = True
    if queue.queue_id == 2400 or queue.game_mode.upper() == "KIWI":
        is_mayhem = True
        is_aram = True

    if not queue_known:
        mode_label = "模式识别中"
    else:
        mode_label = "海克斯大乱斗" if is_mayhem else ("极地大乱斗" if is_aram else (queue.queue_name or "未知模式"))
    return ChampSelectState(
        my_champion_id=my_champion_id,
        bench_champion_ids=tuple(bench_ids),
        ally_champion_ids=tuple(ally_ids),
        enemy_champion_ids=tuple(enemy_ids),
        local_cell_id=local_cell_id,
        phase=phase,
        queue_id=queue.queue_id,
        queue_name=queue.queue_name,
        game_mode=queue.game_mode,
        is_aram=is_aram,
        is_mayhem=is_mayhem,
        mode_label=mode_label,
        updated_at=time.time(),
    )


class _LCUWebSocketWatcher(threading.Thread):
    """Minimal WAMP subscriber used only to wake the polling loop."""

    def __init__(
        self,
        credentials: LCUCredentials,
        *,
        on_event: Any,
        on_error: Any,
        stop_event: threading.Event,
    ) -> None:
        super().__init__(name="lcu-websocket", daemon=True)
        self.credentials = credentials
        self._on_event = on_event
        self._on_error = on_error
        self._stop_event = stop_event
        self._socket: Any = None
        self._closed = False

    def stop(self) -> None:
        self._closed = True
        sock = self._socket
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def run(self) -> None:
        try:
            from websockets.sync.client import connect
        except ImportError:
            self._on_error("websockets 未安装，改用轮询")
            return
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        url = f"wss://127.0.0.1:{self.credentials.port}/"
        try:
            with connect(
                url,
                ssl=context,
                subprotocols=["wamp"],
                additional_headers={"Authorization": self.credentials.authorization},
                open_timeout=5,
                ping_interval=None,
                close_timeout=2,
            ) as socket:
                self._socket = socket
                socket.send(json.dumps([5, "OnJsonApiEvent"]))
                while not self._stop_event.is_set() and not self._closed:
                    try:
                        message = socket.recv(timeout=60)
                    except TimeoutError:
                        continue
                    except Exception:
                        break
                    self._handle(message)
        except Exception as exc:
            if not self._stop_event.is_set() and not self._closed:
                self._on_error(f"WebSocket 断开: {exc}")
        finally:
            self._socket = None

    def _handle(self, message: Any) -> None:
        if isinstance(message, bytes):
            message = message.decode("utf-8", "replace")
        try:
            payload = json.loads(message)
        except (TypeError, ValueError):
            return
        if not isinstance(payload, list) or len(payload) < 3:
            return
        if payload[0] != 8:
            return
        event = payload[2] if isinstance(payload[2], dict) else {}
        uri = str(event.get("uri", ""))
        if "/lol-gameflow/" in uri or "/lol-champ-select/" in uri:
            self._on_event(uri)


class LCUListener:
    def __init__(
        self,
        settings: SettingsManager,
        bus: EventBus,
        *,
        connector: LCUConnector | None = None,
        client: LCUClient | None = None,
    ) -> None:
        self.settings = settings
        self.bus = bus
        self.connector = connector or LCUConnector()
        self._client = client
        self._provided_client = client is not None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.RLock()
        self._phase = "Disconnected"
        self._previous_phase = ""
        self._in_game = False
        self._queue = QueueInfo()
        self._last_status_key: tuple[Any, ...] | None = None
        self._last_snapshot_key: tuple[Any, ...] | None = None
        self._last_queue_fetch = 0.0
        self._ws: _LCUWebSocketWatcher | None = None
        self._ws_enabled = True
        self._ws_failed = False
        self._summoner_name = ""

    # ------------------------------------------------------------------ public
    @property
    def phase(self) -> str:
        with self._lock:
            return self._phase

    @property
    def in_game(self) -> bool:
        with self._lock:
            return self._in_game

    @property
    def queue(self) -> QueueInfo:
        with self._lock:
            return self._queue

    @property
    def client(self) -> LCUClient | None:
        return self._client

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="lcu-listener", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            watcher = self._ws
            self._ws = None
        if watcher:
            watcher.stop()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.5)
        client = self._client
        if client is not None and not self._provided_client:
            client.close()
        self._client = None
        self._thread = None

    def force_poll(self) -> None:
        self._wake_event.set()

    # ------------------------------------------------------------------- loop
    def _run(self) -> None:
        cfg = self.settings.settings.lcu
        while not self._stop_event.is_set():
            if not cfg.enabled:
                self._publish_status(False, message="LCU 已禁用")
                self._stop_event.wait(2.0)
                continue
            if self._client is None:
                try:
                    credentials = self.connector.find()
                except Exception as exc:
                    log.debug("LCU discovery failed: %s", exc)
                    credentials = None
                if credentials is None:
                    self._publish_status(
                        False,
                        message="等待英雄联盟客户端…",
                    )
                    self._stop_event.wait(max(1.0, cfg.reconnect_interval))
                    continue
                self._client = LCUClient(credentials, timeout=cfg.request_timeout)
                self._summoner_name = ""
                self._ws_failed = False
                try:
                    summoner = self._client.current_summoner() or {}
                    self._summoner_name = str(
                        summoner.get("displayName")
                        or summoner.get("gameName")
                        or summoner.get("summonerName")
                        or ""
                    )
                except LCUError:
                    pass
                self._start_websocket(credentials)
            try:
                self._tick()
            except (LCUAuthError, LCUError) as exc:
                log.info("LCU connection lost: %s", exc)
                self._disconnect(str(exc))
            except Exception:
                log.exception("Unexpected LCU listener error")
                self._disconnect("LCU 监听异常")
            self._wake_event.wait(max(0.4, float(cfg.poll_interval)))
            self._wake_event.clear()
        self._disconnect("已停止")
        self._publish_status(False, message="已停止")

    def _tick(self) -> None:
        assert self._client is not None
        phase = self._client.phase()
        now = time.monotonic()
        if phase == "ChampSelect" and (not self._queue.queue_id or now - self._last_queue_fetch > 5.0) or phase in IN_GAME_PHASES and not self._queue.queue_id:
            self._refresh_queue()

        with self._lock:
            previous = self._phase
            changed = phase != previous
            self._phase = phase
            self._previous_phase = previous
            queue = self._queue
        if changed:
            self._publish_status(True, phase=phase)
            self.bus.publish(
                Topics.LCU_PHASE,
                PhaseEvent(phase=phase, queue=queue, previous=previous),
            )

        in_game = phase in IN_GAME_PHASES
        if in_game and not self._in_game:
            self._in_game = True
            self.bus.publish(
                Topics.GAME_STARTED,
                {"phase": phase, "queue_id": queue.queue_id, "is_mayhem": queue.is_mayhem},
            )
        elif not in_game and self._in_game:
            self._in_game = False
            self.bus.publish(Topics.GAME_ENDED, {"phase": phase})

        if phase == "ChampSelect":
            session = self._client.champ_select_session()
            state = parse_champ_select(session, phase=phase, queue=queue)
            key = (
                state.my_champion_id,
                state.bench_champion_ids,
                state.ally_champion_ids,
                state.enemy_champion_ids,
                state.local_cell_id,
                state.queue_id,
                state.is_mayhem,
                state.mode_label,
            )
            with self._lock:
                last = self._last_snapshot_key
                self._last_snapshot_key = key
            if key != last:
                self.bus.publish(Topics.CHAMP_SELECT, state)
        else:
            with self._lock:
                self._last_snapshot_key = None

    def _refresh_queue(self) -> None:
        assert self._client is not None
        try:
            session = self._client.gameflow_session()
        except LCUError:
            return
        parsed = parse_queue_info(session)
        with self._lock:
            if parsed.queue_id or parsed.queue_name or parsed.game_mode:
                self._queue = parsed
            self._last_queue_fetch = time.monotonic()

    # -------------------------------------------------------------- websockets
    def _start_websocket(self, credentials: LCUCredentials) -> None:
        cfg = self.settings.settings.lcu
        if not cfg.use_websocket or self._ws_failed or self._stop_event.is_set():
            return
        watcher = _LCUWebSocketWatcher(
            credentials,
            on_event=lambda _uri: self._wake_event.set(),
            on_error=self._on_websocket_error,
            stop_event=self._stop_event,
        )
        with self._lock:
            old = self._ws
            self._ws = watcher
        if old:
            old.stop()
        watcher.start()
        log.debug("LCU WebSocket subscription started")

    def _on_websocket_error(self, message: str) -> None:
        self._ws_failed = True
        log.info("LCU WebSocket unavailable, continuing with polling: %s", message)
        self._wake_event.set()

    def _disconnect(self, message: str) -> None:
        with self._lock:
            watcher = self._ws
            self._ws = None
            client = self._client
            self._client = None
            self._phase = "Disconnected"
            self._in_game = False
            self._last_snapshot_key = None
            self._queue = QueueInfo()
        if watcher:
            watcher.stop()
        if client is not None and not self._provided_client:
            client.close()
        self.connector.invalidate()
        self._publish_status(False, message=message)
        self.bus.publish(Topics.LCU_PHASE, PhaseEvent(phase="Disconnected", queue=QueueInfo()))

    # ------------------------------------------------------------------ status
    def _publish_status(
        self,
        connected: bool,
        *,
        phase: str | None = None,
        message: str = "",
    ) -> None:
        with self._lock:
            current_phase = phase or self._phase
            status = LCUStatus(
                connected=connected,
                phase=current_phase,
                summoner_name=self._summoner_name,
                message=message,
                source="lcu",
                updated_at=time.time(),
            )
            key = (status.connected, status.phase, status.summoner_name, status.message)
            if key == self._last_status_key:
                return
            self._last_status_key = key
        self.bus.publish(Topics.LCU_STATUS, status)
