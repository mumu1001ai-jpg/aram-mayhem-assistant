"""League Client API discovery and a small authenticated HTTP client.

The LCU exposes a local HTTPS API.  Credentials live in the
``LeagueClientUx.exe`` command line (or in ``lockfile``); they rotate every
time the client restarts, so the connector can be re-run cheaply.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psutil
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

log = logging.getLogger(__name__)

LCU_PROCESS_NAMES = {
    "leagueclientux.exe",
    "leagueclient.exe",
    "leagueclientux render.exe",
}
_PORT_RE = re.compile(r"--app-port=(\d{2,5})")
_TOKEN_RE = re.compile(r"--remoting-auth-token=([^\s\"']+)")
_INSTALL_RE = re.compile(r"--install-directory=(?:\"([^\"]+)\"|(\S+))")


class LCUError(RuntimeError):
    pass


class LCUAuthError(LCUError):
    pass


@dataclass(frozen=True)
class LCUCredentials:
    port: int
    token: str
    protocol: str = "https"
    source: str = "process"

    @property
    def base_url(self) -> str:
        return f"{self.protocol}://127.0.0.1:{self.port}"

    @property
    def authorization(self) -> str:
        raw = f"riot:{self.token}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    def safe_repr(self) -> str:
        return f"LCUCredentials(port={self.port}, source={self.source})"


@dataclass(frozen=True)
class QueueInfo:
    queue_id: int | None = None
    queue_name: str = ""
    game_mode: str = ""

    @property
    def is_aram(self) -> bool:
        return (
            self.queue_id in (450, 920, 2400)
            or self.game_mode.upper() in ("ARAM", "KIWI")
            or any(keyword in self.queue_name for keyword in ("极地", "大乱斗", "ARAM", "Mayhem", "海克斯"))
        )

    @property
    def is_mayhem(self) -> bool:
        return (
            self.queue_id == 2400
            or self.game_mode.upper() == "KIWI"
            or "海克斯" in self.queue_name
            or "mayhem" in self.queue_name.casefold()
        )


class LCUClient:
    def __init__(self, credentials: LCUCredentials, *, timeout: float = 3.0) -> None:
        self.credentials = credentials
        self.timeout = max(0.5, float(timeout))
        self._lock = threading.RLock()
        self._session = requests.Session()
        self._session.verify = False
        self._session.auth = ("riot", credentials.token)
        self._session.headers.update(
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "ARAM-Mayhem-Assistant/0.1",
            }
        )

    def close(self) -> None:
        with self._lock:
            try:
                self._session.close()
            except Exception:
                pass

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        if not path.startswith("/"):
            path = "/" + path
        url = self.credentials.base_url + path
        timeout = kwargs.pop("timeout", self.timeout)
        with self._lock:
            try:
                response = self._session.request(method, url, timeout=timeout, **kwargs)
            except requests.RequestException as exc:
                raise LCUError(f"LCU 请求失败: {method} {path}: {exc}") from exc
        if response.status_code in (401, 403):
            raise LCUAuthError(f"LCU 认证失败（HTTP {response.status_code}）")
        return response

    def get(self, path: str, *, default: Any = None) -> Any:
        response = self.request("GET", path)
        if response.status_code == 404:
            return default
        if not response.ok:
            raise LCUError(f"LCU GET {path} 返回 HTTP {response.status_code}")
        if not response.content:
            return default
        try:
            return response.json()
        except ValueError:
            return response.text

    def phase(self) -> str:
        value = self.get("/lol-gameflow/v1/gameflow-phase", default="None")
        return str(value or "None")

    def gameflow_session(self) -> dict[str, Any] | None:
        value = self.get("/lol-gameflow/v1/session")
        return value if isinstance(value, dict) else None

    def champ_select_session(self) -> dict[str, Any] | None:
        value = self.get("/lol-champ-select/v1/session")
        return value if isinstance(value, dict) else None

    def current_summoner(self) -> dict[str, Any] | None:
        value = self.get("/lol-summoner/v1/current-summoner")
        return value if isinstance(value, dict) else None

    def summoner_by_puuid(self, puuid: str) -> dict[str, Any] | None:
        pid = str(puuid or "").strip()
        if not pid:
            return None
        safe_pid = quote(pid, safe="")
        try:
            value = self.get(f"/lol-summoner/v2/summoners/puuid/{safe_pid}")
            if isinstance(value, dict):
                return value
        except LCUAuthError:
            raise
        except LCUError:
            pass
        value = self.get(f"/lol-summoner/v1/summoners?puuid={safe_pid}")
        return value if isinstance(value, dict) else None

    def summoner_by_id(self, summoner_id: int) -> dict[str, Any] | None:
        sid = int(summoner_id or 0)
        if sid <= 0:
            return None
        value = self.get(f"/lol-summoner/v1/summoners/{sid}")
        return value if isinstance(value, dict) else None

    def get_raw(self, path: str) -> tuple[int, Any]:
        """GET an LCU path and return ``(status_code, parsed_json_or_none)``.

        Only HTTP 401 raises ``LCUAuthError`` (expired lockfile token); HTTP 403
        is returned as ``(403, None)`` so per-player privacy-restricted endpoints
        (such as hidden match history) do not tear down the whole LCU session.
        """

        if not path.startswith("/"):
            path = "/" + path
        url = self.credentials.base_url + path
        with self._lock:
            try:
                response = self._session.request("GET", url, timeout=self.timeout)
            except requests.RequestException as exc:
                raise LCUError(f"LCU 请求失败: GET {path}: {exc}") from exc
        if response.status_code == 401:
            raise LCUAuthError("LCU 认证失败（HTTP 401）")
        if response.status_code in (403, 404) or not response.content:
            return response.status_code, None
        if not response.ok:
            return response.status_code, None
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, None

    def ranked_stats(self, puuid: str) -> dict[str, Any] | None:
        pid = str(puuid or "").strip()
        if not pid:
            return None
        code, value = self.get_raw(f"/lol-ranked/v1/ranked-stats/{quote(pid, safe='')}")
        return value if (code == 200 and isinstance(value, dict)) else None

    def match_history_raw(
        self,
        puuid: str,
        *,
        beg_index: int = 0,
        end_index: int = 49,
    ) -> tuple[int, dict[str, Any] | list[Any] | None]:
        pid = str(puuid or "").strip()
        if not pid:
            return 400, None
        beg = max(0, int(beg_index))
        end = max(beg + 1, int(end_index))
        path = f"/lol-match-history/v1/products/lol/{quote(pid, safe='')}/matches?begIndex={beg}&endIndex={end}"
        code, value = self.get_raw(path)
        if code != 200 or not isinstance(value, (dict, list)):
            return code, None
        return code, value

    def match_history(self, puuid: str, *, beg_index: int = 0, end_index: int = 40) -> dict[str, Any] | list[Any] | None:
        code, value = self.match_history_raw(puuid, beg_index=beg_index, end_index=end_index)
        return value if code == 200 else None

    def champion_summary(self) -> list[dict[str, Any]]:
        value = self.get("/lol-game-data/assets/v1/champion-summary.json", default=[])
        return value if isinstance(value, list) else []

    def cherry_augments(self) -> list[dict[str, Any]]:
        value = self.get("/lol-game-data/assets/v1/cherry-augments.json", default=[])
        return value if isinstance(value, list) else []

    def ping(self) -> bool:
        try:
            self.request("GET", "/lol-gameflow/v1/gameflow-phase", timeout=min(2.0, self.timeout))
            return True
        except LCUError:
            return False


class LCUConnector:
    def __init__(self, *, timeout: float = 3.0, install_dir: str | Path | None = None) -> None:
        self.timeout = timeout
        self.install_dir = Path(install_dir).expanduser() if install_dir else None
        self._cached: LCUCredentials | None = None
        self._cached_at = 0.0
        self._lock = threading.RLock()

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None
            self._cached_at = 0.0

    def find(self, *, force: bool = False) -> LCUCredentials | None:
        with self._lock:
            if not force and self._cached and time.time() - self._cached_at < 30:
                return self._cached
        candidates: list[LCUCredentials] = []
        env = self._from_env()
        if env:
            candidates.append(env)
        candidates.extend(self._from_manual_path())
        candidates.extend(self._from_processes())
        candidates.extend(self._from_common_lockfiles())
        seen: set[tuple[int, str]] = set()
        for credentials in candidates:
            key = (credentials.port, credentials.token)
            if key in seen:
                continue
            seen.add(key)
            if self._validate(credentials):
                with self._lock:
                    self._cached = credentials
                    self._cached_at = time.time()
                log.info("LCU connected via %s", credentials.safe_repr())
                return credentials
        log.debug("No valid LCU instance found (%d candidate(s))", len(candidates))
        return None

    def _validate(self, credentials: LCUCredentials) -> bool:
        client = LCUClient(credentials, timeout=min(2.0, self.timeout))
        try:
            response = client.request("GET", "/lol-gameflow/v1/gameflow-phase")
            return response.status_code == 200
        except LCUError:
            return False
        finally:
            client.close()

    @staticmethod
    def _from_env() -> LCUCredentials | None:
        port = os.environ.get("LCU_PORT") or os.environ.get("RIOT_CLIENT_PORT")
        token = os.environ.get("LCU_TOKEN") or os.environ.get("RIOT_CLIENT_TOKEN")
        if not port or not token:
            return None
        try:
            return LCUCredentials(port=int(port), token=token, source="env")
        except ValueError:
            return None

    def _from_manual_path(self) -> list[LCUCredentials]:
        root = self.install_dir
        if root is None:
            return []
        result: list[LCUCredentials] = []
        try:
            if not root.exists():
                return result
            candidates = [root] if root.is_file() else LCUConnector._lockfile_paths(root)
            seen: set[Path] = set()
            for path in candidates:
                try:
                    path = path.resolve()
                    if path in seen or not path.is_file():
                        continue
                    seen.add(path)
                    parsed = LCUConnector._parse_lockfile(path)
                    if parsed:
                        result.append(parsed)
                except (OSError, PermissionError):
                    continue
        except OSError:
            return result
        return result

    @staticmethod
    def _from_processes() -> list[LCUCredentials]:
        result: list[LCUCredentials] = []
        try:
            iterator = psutil.process_iter(["pid", "name", "cmdline"])
        except Exception as exc:  # psutil can fail on hardened systems
            log.debug("psutil process scan failed: %s", exc)
            return result
        for process in iterator:
            try:
                info = process.info
                name = str(info.get("name") or "").casefold()
                if name not in LCU_PROCESS_NAMES:
                    continue
                cmdline = " ".join(info.get("cmdline") or [])
                port_match = _PORT_RE.search(cmdline)
                token_match = _TOKEN_RE.search(cmdline)
                if not port_match or not token_match:
                    continue
                result.append(
                    LCUCredentials(
                        port=int(port_match.group(1)),
                        token=token_match.group(1),
                        source=f"process:{info.get('pid')}",
                    )
                )
                install_match = _INSTALL_RE.search(cmdline)
                if install_match:
                    install_dir = install_match.group(1) or install_match.group(2)
                    if install_dir:
                        lockfile = Path(install_dir) / "lockfile"
                        if lockfile.exists():
                            parsed = LCUConnector._parse_lockfile(lockfile)
                            if parsed:
                                result.append(parsed)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception:
                log.debug("Failed to inspect process", exc_info=True)
        return result

    @staticmethod
    def _parse_lockfile(path: Path) -> LCUCredentials | None:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace").strip()
            parts = raw.split(":")
            if len(parts) < 5:
                return None
            port = int(parts[2])
            token = parts[3]
            protocol = parts[4] or "https"
            if port <= 0 or not token:
                return None
            return LCUCredentials(port=port, token=token, protocol=protocol, source=f"lockfile:{path}")
        except (OSError, ValueError):
            return None

    @staticmethod
    def _from_common_lockfiles() -> list[LCUCredentials]:
        result: list[LCUCredentials] = []
        seen_paths: set[Path] = set()
        for root in LCUConnector._lockfile_roots():
            if not root.exists():
                continue
            candidates = LCUConnector._lockfile_paths(root)
            for lockfile in candidates:
                try:
                    lockfile = lockfile.resolve()
                    if lockfile in seen_paths:
                        continue
                    seen_paths.add(lockfile)
                    if not lockfile.is_file():
                        continue
                    parsed = LCUConnector._parse_lockfile(lockfile)
                    if parsed:
                        result.append(parsed)
                    if len(result) >= 8:
                        return result
                except (OSError, PermissionError):
                    continue
        return result

    @staticmethod
    def _available_drive_roots() -> list[Path]:
        """Return every local fixed/removable drive, not just C: and D:."""

        if os.name != "nt":
            return [Path("/")]
        roots: list[Path] = []
        try:
            import ctypes

            mask = int(ctypes.windll.kernel32.GetLogicalDrives())
            # GetDriveTypeW: 2=removable, 3=fixed, 4=remote, 5=cdrom, 6=ramdisk.
            for index, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
                if not (mask & (1 << index)):
                    continue
                root = Path(f"{letter}:\\")
                try:
                    drive_type = int(ctypes.windll.kernel32.GetDriveTypeW(str(root)))
                except Exception:
                    drive_type = 3
                # Network drives can block for seconds; Riot/WeGame installs
                # are local.  Include fixed/removable/ramdisk only.
                if drive_type in (2, 3, 6):
                    roots.append(root)
        except Exception:
            for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
                root = Path(f"{letter}:\\")
                try:
                    if root.exists():
                        roots.append(root)
                except OSError:
                    continue
        return roots

    @staticmethod
    def _lockfile_roots() -> list[Path]:
        roots: list[Path] = []

        def add(path: Path | str | None) -> None:
            if not path:
                return
            root = Path(path)
            if root not in roots:
                roots.append(root)

        program_files = os.environ.get("ProgramFiles")
        program_files_x86 = os.environ.get("ProgramFiles(x86)")
        if program_files:
            add(Path(program_files) / "Riot Games")
        if program_files_x86:
            add(Path(program_files_x86) / "Riot Games")
        add(Path.home() / "Riot Games")

        for drive in LCUConnector._available_drive_roots():
            add(drive / "Riot Games")
            add(drive / "Program Files" / "Riot Games")
            add(drive / "Program Files (x86)" / "Riot Games")
            # Tencent WeGame installs the Chinese client here, e.g.
            # H:\WeGameApps\英雄联盟\...
            add(drive / "WeGameApps")
            add(drive / "WeGameApps" / "英雄联盟")
            add(drive / "腾讯游戏")
            add(drive / "腾讯游戏" / "英雄联盟")
            add(drive / "英雄联盟")
            add(drive / "League of Legends")
            add(drive / "Games" / "League of Legends")

        for key in ("LEAGUE_INSTALL_DIR", "LCU_INSTALL_DIR", "WEGAME_LEAGUE_DIR"):
            value = os.environ.get(key)
            if value:
                add(value)
        return roots

    @staticmethod
    def _lockfile_paths(root: Path) -> list[Path]:
        """Known layout variants for Riot and WeGame clients."""

        paths = [
            root / "lockfile",
            root / "League of Legends" / "lockfile",
            root / "英雄联盟" / "lockfile",
            root / "Game" / "lockfile",
            root / "LeagueClient" / "lockfile",
            root / "Game" / "LeagueClient" / "lockfile",
            root / "英雄联盟" / "Game" / "lockfile",
            root / "英雄联盟" / "LeagueClient" / "lockfile",
            root / "英雄联盟" / "Game" / "LeagueClient" / "lockfile",
        ]
        try:
            paths.extend(root.glob("*/lockfile"))
            paths.extend(root.glob("*/*/lockfile"))
            paths.extend(root.glob("*/Game/lockfile"))
            paths.extend(root.glob("*/*/Game/lockfile"))
        except OSError:
            pass
        return paths
