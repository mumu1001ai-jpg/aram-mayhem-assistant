"""Dataset bootstrap, optional HTTP refresh and the runtime data service."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from ..core.event_bus import EventBus
from ..core.events import Topics
from ..core.paths import DEFAULT_DB_PATH, DEFAULT_SEED_PATH, resolve_path
from ..core.settings import SettingsManager
from .matcher import StatsMatcher
from .models import DatasetMeta
from .schema import DataValidationError, validate_dataset
from .store import RepositoryError, StatsRepository

log = logging.getLogger(__name__)

MAX_DOWNLOAD_BYTES = 60 * 1024 * 1024
USER_AGENT = "ARAM-Mayhem-Assistant/0.1 (+local desktop overlay)"


class DataError(RuntimeError):
    pass


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_dataset_from_url(url: str, *, timeout: float = 30.0) -> tuple[dict[str, Any], str]:
    """Load and validate a portable dataset from http(s) or a local path."""

    if not url:
        raise DataError("未配置数据源 URL")
    parsed = urlparse(url)
    is_windows_path = bool(len(url) >= 3 and url[0].isalpha() and url[1] == ":" and url[2] in "\\/")
    if parsed.scheme in ("", "file") or is_windows_path:
        if parsed.scheme == "file":
            from urllib.request import url2pathname

            raw_path = url2pathname(parsed.path)
        else:
            raw_path = url
        path = Path(raw_path)
        if not path.is_absolute():
            path = resolve_path(path)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise DataError(f"无法读取数据文件: {exc}") from exc
        if len(raw) > MAX_DOWNLOAD_BYTES:
            raise DataError("数据文件超过 60 MB 上限")
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DataError(f"数据文件不是有效 JSON: {exc}") from exc
        validate_dataset(data)
        return data, _sha256(raw)

    if parsed.scheme not in ("http", "https"):
        raise DataError("数据源只支持 http(s) 或本地文件")

    try:
        response = requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            stream=True,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise DataError(f"下载数据失败: {exc}") from exc

    chunks: list[bytes] = []
    total = 0
    try:
        for chunk in response.iter_content(chunk_size=256 * 1024):
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise DataError("下载的数据超过 60 MB 上限")
            chunks.append(chunk)
    finally:
        response.close()
    raw = b"".join(chunks)
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataError(f"数据源返回的不是有效 JSON: {exc}") from exc
    validate_dataset(data)
    return data, _sha256(raw)


class DataService:
    """Owns the repository and exposes a matcher to the UI.

    Bootstrapping is synchronous and fast (a local SQLite import); network
    refreshes always run on a daemon thread so the overlay never freezes.
    """

    def __init__(
        self,
        settings: SettingsManager,
        bus: EventBus | None = None,
        *,
        db_path: str | Path | None = None,
        seed_path: str | Path | None = None,
    ) -> None:
        self.settings = settings
        self.bus = bus or EventBus()
        cfg = settings.settings.data
        self.db_path = Path(db_path) if db_path else resolve_path(cfg.cache_file, default=DEFAULT_DB_PATH)
        self.seed_path = Path(seed_path) if seed_path else resolve_path(cfg.seed_file, default=DEFAULT_SEED_PATH)
        self.repo = StatsRepository(self.db_path)
        self.matcher = StatsMatcher(self.repo)
        self.meta = self.repo.dataset_meta()
        self._refresh_lock = threading.Lock()
        self._refresh_thread: threading.Thread | None = None
        self._closed = False

    # ------------------------------------------------------------------ events
    def _publish(self, topic: str, payload: Any = None) -> None:
        try:
            self.bus.publish(topic, payload)
        except Exception:
            log.exception("Failed to publish %s", topic)

    # --------------------------------------------------------------- bootstrap
    def bootstrap(self) -> DatasetMeta:
        if not self.repo.is_empty():
            if self.seed_path.exists() and self.repo.needs_import(self.seed_path):
                log.info("Seed changed, rebuilding statistics cache")
                try:
                    self.repo.import_json_file(self.seed_path)
                except (RepositoryError, DataValidationError, OSError) as exc:
                    log.warning("Could not refresh seed (%s); keeping existing cache", exc)
            self.meta = self.repo.dataset_meta()
            self.matcher.invalidate()
            self._publish(Topics.DATA_READY, self.meta)
            self._maybe_auto_refresh()
            return self.meta

        if not self.seed_path.exists():
            message = f"找不到种子数据文件: {self.seed_path}"
            log.error(message)
            self._publish(Topics.DATA_ERROR, message)
            raise DataError(message)

        log.info("Importing bundled dataset %s", self.seed_path)
        try:
            self.repo.import_json_file(self.seed_path)
        except (RepositoryError, DataValidationError, OSError) as exc:
            self._publish(Topics.DATA_ERROR, str(exc))
            raise DataError(str(exc)) from exc
        self.meta = self.repo.dataset_meta()
        self.matcher.invalidate()
        self._publish(Topics.DATA_READY, self.meta)
        self._maybe_auto_refresh()
        return self.meta

    def _maybe_auto_refresh(self) -> None:
        cfg = self.settings.settings.data
        if not cfg.auto_refresh or not cfg.stats_url:
            return
        imported = self.repo.get_meta_value("imported_at")
        if imported:
            try:
                from datetime import datetime

                timestamp = datetime.fromisoformat(imported)
                age_hours = (datetime.now(timestamp.tzinfo) - timestamp).total_seconds() / 3600
                if age_hours < cfg.refresh_hours:
                    return
            except (ValueError, TypeError):
                pass
        self.refresh_async()

    # ----------------------------------------------------------------- refresh
    @property
    def is_refreshing(self) -> bool:
        with self._refresh_lock:
            return self._refresh_thread is not None and self._refresh_thread.is_alive()

    def refresh_async(self, url: str | None = None) -> bool:
        with self._refresh_lock:
            if self._refresh_thread is not None and self._refresh_thread.is_alive():
                return False
            target = url or self.settings.settings.data.stats_url
            if not target:
                self._publish(Topics.DATA_ERROR, "未配置数据源 URL，无法在线刷新")
                return False
            thread = threading.Thread(
                target=self._refresh_worker,
                args=(target,),
                name="data-refresh",
                daemon=True,
            )
            self._refresh_thread = thread
            thread.start()
            return True

    def _refresh_worker(self, url: str) -> None:
        try:
            meta = self.refresh(url)
            self._publish(Topics.DATA_REFRESHED, meta)
            self._publish(Topics.UI_TOAST, f"数据已更新至 {meta.patch}")
        except Exception as exc:
            log.exception("Dataset refresh failed")
            self._publish(Topics.DATA_ERROR, str(exc))

    def refresh(self, url: str | None = None) -> DatasetMeta:
        target = url or self.settings.settings.data.stats_url
        started = time.perf_counter()
        data, digest = load_dataset_from_url(target, timeout=30.0)
        meta = self.repo.import_dataset(data, seed_hash=digest)
        self.matcher.invalidate()
        self.meta = meta
        elapsed = time.perf_counter() - started
        log.info("Dataset refreshed from %s in %.2fs", target, elapsed)
        return meta

    def close(self) -> None:
        with self._refresh_lock:
            self._closed = True
            thread = self._refresh_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self.repo.close()

    def counts(self) -> dict[str, int]:
        return self.repo.counts()
