# 数据目录

- `seed_16.23.json`：内置聚合快照，供首次启动导入 SQLite。
- `cache/`：运行时生成的 `stats.sqlite3`，可安全删除；下次启动会从 seed 重建。
- `raw/`：`scripts/build_seed.py` / `scripts/sync_data.py` 的下载/元数据缓存，可删除。

**许可提醒**：`seed_16.23.json` 来自 AramHex 数据仓库，协议 CC BY-NC 4.0（署名、禁止商业使用）。详见项目根目录 `THIRD_PARTY_NOTICES.md` 与 `LICENSE`。

数据集格式与导入逻辑见 `src/data/schema.py`、`src/data/store.py`；生成脚本见 `scripts/build_seed.py`。
