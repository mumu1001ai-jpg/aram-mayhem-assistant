"""Download the latest ARAM: Mayhem statistics snapshot and rebuild the cache.

The upstream data repository (github.com/czgreat/aramhex-data) is licensed
CC BY-NC 4.0: attribution is required and commercial use is not permitted.
This script refuses to run until the license is explicitly accepted.

    python scripts/sync_data.py --accept-license
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_seed import build_dataset, write_dataset
from src.core.paths import PROJECT_ROOT

RAW_BASE = "https://raw.githubusercontent.com/czgreat/aramhex-data/main"
FASTLY_BASE = "https://fastly.jsdelivr.net/gh/czgreat/aramhex-data@main"
LATEST_URL = f"{RAW_BASE}/latest.json"
GITHUB_API = "https://api.github.com/repos/czgreat/aramhex-data"
FILES = (
    "meta.json",
    "heroes.json",
    "augments.json",
    "hero_augments.json",
    "core_builds.json",
    "hero_items.json",
    "hero_spells.json",
    "hero_augment_items.json",
    "item_metadata.json",
)
LICENSE_TEXT = """
数据来源：海克斯大乱斗统计数据（github.com/czgreat/aramhex-data）
协议：CC BY-NC 4.0 — 必须署名，禁止商业使用。
本项目与之无关；若你需要商业使用，请替换为你拥有授权的数据源。
""".strip()


_TOKEN_CACHE: tuple[float, str] = (0.0, "")


def _git_credential_token() -> str:
    """Read the locally configured GitHub token without showing a prompt."""

    global _TOKEN_CACHE
    cached_at, cached = _TOKEN_CACHE
    if cached and time.time() - cached_at < 1800:
        return cached
    candidates = [
        shutil.which("git"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "mingit-gcm" / "cmd" / "git.exe"),
        str(Path(os.environ.get("ProgramFiles", "")) / "Git" / "cmd" / "git.exe"),
    ]
    for git in candidates:
        if not git or not Path(git).is_file():
            continue
        try:
            completed = subprocess.run(
                [git, "credential", "fill"],
                input="protocol=https\nhost=github.com\n\n",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                check=False,
            )
            for line in completed.stdout.splitlines():
                if line.startswith("password="):
                    token = line.split("=", 1)[1].strip()
                    if token:
                        _TOKEN_CACHE = (time.time(), token)
                        return token
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def _github_headers() -> dict[str, str]:
    headers = {
        "User-Agent": "ARAM-Mayhem-Assistant/0.1",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        token = _git_credential_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _github_api_file(path: str, *, timeout: float = 60.0) -> bytes:
    """Fetch a file through GitHub's API when raw.githubusercontent is blocked."""

    metadata_response = requests.get(
        f"{GITHUB_API}/contents/{quote(path, safe='/')}",
        params={"ref": "main"},
        timeout=timeout,
        headers=_github_headers(),
    )
    metadata_response.raise_for_status()
    metadata = metadata_response.json()
    sha = str(metadata.get("sha") or "")
    if not sha:
        raise RuntimeError(f"GitHub API 未返回文件版本：{path}")
    blob_response = requests.get(
        f"{GITHUB_API}/git/blobs/{sha}",
        timeout=timeout,
        headers=_github_headers(),
    )
    blob_response.raise_for_status()
    payload = blob_response.json()
    if payload.get("encoding") != "base64" or not payload.get("content"):
        raise RuntimeError(f"GitHub API 返回了无法解码的文件：{path}")
    return base64.b64decode(payload["content"])


def _download(
    url: str,
    target: Path,
    *,
    timeout: float = 60.0,
    github_path: str = "",
) -> bytes:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw_error: Exception | None = None
    try:
        response = requests.get(
            url,
            timeout=min(timeout, 20.0),
            headers={"User-Agent": "ARAM-Mayhem-Assistant/0.1"},
        )
        response.raise_for_status()
        content = response.content
    except requests.RequestException as exc:
        raw_error = exc
        if not github_path:
            raise
        # jsDelivr's Fastly edge is reachable in some networks where raw
        # GitHub is reset, but its package size limit can reject large repos.
        try:
            cdn_response = requests.get(
                f"{FASTLY_BASE}/{quote(github_path, safe='/')}",
                timeout=min(timeout, 30.0),
                headers={"User-Agent": "ARAM-Mayhem-Assistant/0.1"},
            )
            cdn_response.raise_for_status()
            content = cdn_response.content
        except requests.RequestException as cdn_exc:
            try:
                content = _github_api_file(github_path, timeout=timeout)
            except Exception as api_exc:
                raise RuntimeError(
                    f"下载失败（raw: {type(raw_error).__name__}; "
                    f"CDN: {type(cdn_exc).__name__}; API: {api_exc}）"
                ) from api_exc
    target.write_bytes(content)
    return content


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def sync(
    *,
    out: Path,
    db: Path | None,
    workdir: Path | None = None,
    timeout: float = 90.0,
    accept_license: bool,
) -> dict:
    if not accept_license:
        raise SystemExit("需要先接受 CC BY-NC 4.0（--accept-license）才能下载数据。\n" + LICENSE_TEXT)

    print(LICENSE_TEXT)
    work = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="aramhex-sync-"))
    work.mkdir(parents=True, exist_ok=True)
    print("\n[1/3] 获取最新快照信息…")
    latest_content = _download(
        LATEST_URL,
        work / "latest.json",
        timeout=timeout,
        github_path="latest.json",
    )
    latest = json.loads(latest_content)
    patch = str(latest.get("patch", "?"))
    relative = str(latest.get("path", "")).strip("/")
    if not relative:
        raise SystemExit("latest.json 缺少 path 字段")
    print(f"    版本 {patch}，路径 {relative}")

    (work / "latest.json").write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
    patch_dir = work / relative
    patch_dir.mkdir(parents=True, exist_ok=True)
    expected_hashes = {
        name: value.get("sha256") for name, value in (latest.get("files") or {}).items()
    }

    print("[2/3] 下载统计文件…")
    for name in FILES:
        url = f"{RAW_BASE}/{quote(relative)}/{name}"
        target = patch_dir / name
        content = _download(
            url,
            target,
            timeout=timeout,
            github_path=f"{relative}/{name}",
        )
        expected = expected_hashes.get(name)
        if expected and _sha256(content) != expected:
            raise SystemExit(f"文件校验失败: {name}（上游可能正在更新，请稍后重试）")
        print(f"    {name}: {len(content) / 1024:.0f} KB")

    print("[3/3] 转换并导入…")
    data = build_dataset(
        work,
        metadata_cache=PROJECT_ROOT / "data" / "raw" / "communitydragon",
        use_network=True,
        skill_orders_path=PROJECT_ROOT / "config" / "skill_orders.json",
    )
    data["meta"]["synced_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    write_dataset(data, out, db_path=db)
    if out != PROJECT_ROOT / "data" / "seed_16.23.json":
        print("提示：当前 settings.json 仍指向 data/seed_16.23.json，必要时请修改 seed_file。")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync the latest AramHex statistics")
    parser.add_argument("--accept-license", action="store_true", help="accept CC BY-NC 4.0")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "seed_16.23.json"))
    parser.add_argument("--db", default=str(PROJECT_ROOT / "data" / "cache" / "stats.sqlite3"))
    parser.add_argument("--workdir", default="", help="keep downloaded files in this directory")
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args(argv)
    sync(
        out=Path(args.out),
        db=Path(args.db) if args.db else None,
        workdir=Path(args.workdir) if args.workdir else None,
        timeout=args.timeout,
        accept_license=args.accept_license,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
