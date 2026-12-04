# 海斗助手 · ARAM: Mayhem DSH 插件

[![npm](https://img.shields.io/npm/v/aram-mayhem-dsh.svg)](https://www.npmjs.com/package/aram-mayhem-dsh)
[![GitHub](https://img.shields.io/badge/GitHub-mumu1001ai--jpg%2Faram--mayhem--assistant-181717?logo=github)](https://github.com/mumu1001ai-jpg/aram-mayhem-assistant)
[![License: MIT](https://img.shields.io/badge/code-MIT-2F9E62.svg)](LICENSE)
[![Data: CC BY-NC 4.0](https://img.shields.io/badge/data-CC%20BY--NC%204.0-C8AA6E.svg)](THIRD_PARTY_NOTICES.md)

把《英雄联盟》**海克斯大乱斗**（ARAM: Mayhem）的选人、推荐海克斯和出装数据搬进 DeepSeek Harness。

- **屏幕置顶小图标**：点击页面 **「服务 开」** 启动服务时会一并显示；也可用 **「桌面图标 开/关」** 单独关闭/重开。点击图标展开英雄、推荐海克斯和出装。窗口置顶、可拖动、记住位置。
- **DSH 侧边栏页面**：完整的「海斗助手」页面（选人 / 推荐海克斯 / 出装），右上角有 **「服务 开/关」** 和 **「桌面图标 开/关」** 两个独立开关。
- **九个 `aram_*` 工具**：让模型查询英雄胜率、海克斯推荐分、出装、当前 LCU 状态，并启动/停止服务、打开/关闭桌面图标。
- **本地 Python 服务**：复用统计、LCU、OCR 模块，不依赖 Qt 的页面通过 DSH Host 的 `/aram-api` 同源代理访问；桌面图标直接访问本地服务。**服务不会自动启动**，关闭后释放 Python 进程。LCU 会扫描本机所有盘符（C–Z）的 Riot/WeGame 安装目录，包括 `H:\WeGameApps\英雄联盟`，不写死 C/D 盘。
- **只读**：不读取游戏内存、不自动选人/点海克斯、不修改客户端。

![插件详情插画](docs/preview.svg)

## 安装

这个目录本身就是 DSH bundle（包含 `package.json` / `cordis.patch.yml` / `client.js` / `scripts/desktop_overlay.py`）。

**从 npm 安装：**

```powershell
dsh plugin add aram-mayhem-dsh
```

也可以在 DSH 的 **Plugins → Add plugin** 里填写 npm 包名，或选择本目录安装。

**从源码安装：**

```powershell
cd aram-mayhem-assistant
python -m pip install -r requirements-dsh.txt
```

也可以直接运行 `.\install.ps1`（完整依赖），或 `.\install.ps1 -Minimal`（只装图标/页面/LCU，不装 OCR）；不熟悉 PowerShell 的话双击 `install.bat` 即可。桌面图标需要 **PySide6**（已包含在依赖中）。然后在 DSH 的 **Plugins** 里用 **Add plugin** 安装本目录（或由 Agent 用 `plugin_manager install_bundle` 安装）。安装后：

1. 打开侧边栏「海斗助手」页面，点击右上角 **「服务 开」**；服务不会随插件自动启动；
2. 启动服务后会自动显示桌面图标；不需要时点 **「桌面图标 关」**，点图标展开，点「收起」或按 `Esc` 缩回；
3. 不用时点 **「服务 关」**，Python 服务会立即停止；桌面图标也会一并关闭；
4. 新开会话后，模型即可使用 `aram_*` 工具；工具需要服务处于开启状态，也可以让 Agent 调用 `aram_service start`。

> 修改 `pythonPath` 可编辑 `cordis.patch.yml` 的配置。页面与服务固定使用 `127.0.0.1:8123`。服务未启动时工具会明确报错，不会静默拉起服务。

### 手动启动服务/图标（排查用）

```powershell
python scripts/dsh_service.py --port 8123 --root .
python scripts/desktop_overlay.py --root . --api http://127.0.0.1:8123
# 浏览器/DSH 页面打开 http://127.0.0.1:8123/health
```

## 分享给好友

运行打包脚本，生成可直接转发的 zip：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_share.ps1
# 输出：dist\aram-mayhem-assistant-<version>.zip
```

压缩包内含插件本体、内置数据、`install.ps1` 和中文安装说明 `INSTALL.zh-CN.txt`，不包含本机的缓存、日志和显示偏好。

好友收到后：

1. 解压到一个固定目录（不要直接在压缩包里运行）；
2. 安装 Python 3.11+（勾选 Add python.exe to PATH）；
3. 双击 `install.bat`，或在目录内运行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```
   只想快速试用图标/页面/LCU、不装 OCR，可加 `-Minimal`；
4. DSH → Plugins → Add plugin → 选择解压后的目录（包含 `package.json`）；
5. 启用即可。

不要直接选 zip 文件；DSH 安装的是解压后的目录。游戏内显示图标仍需**无边框/窗口化**。

## 桌面图标

- 默认停靠主屏右边缘并**半隐藏**：只露出约 30% 宽度，透明度约 0.62；鼠标移入平滑滑出完整图标，移出 400ms 后缩回。
- 点击展开：英雄 / 推荐海克斯 / 出装三个页签；功能菜单打开或主面板展开时不会缩回。
- 点标题栏「收起」、按 `Esc`，或点击游戏/其他窗口时自动缩回半隐藏图标，减少对视野的遮挡。
- **游戏必须使用「无边框」或「窗口化」**：独占全屏会盖住所有 Windows 置顶窗口，图标和 OCR 都无法显示/截图。游戏内按 Esc → 视频 → 窗口模式 → 无边框。
- 展开后可以拖动标题栏移动；拖到左/右边缘会吸附，收起后回到右边缘半隐藏。
- **扫描入口只在桌面海斗客户端**：海克斯页点击「扫描当前海克斯」后立即显示「扫描中…」并截图识别；截图前面板切换为带「扫描中…」的小图标，客户端仍显示但不会进入 OCR 区域，识别完自动回到原位置并显示结果。DSH 页面只显示识别结果，不再有 3 秒扫描按钮。
- **Shift+Z 唤醒 / Shift+X 扫描**：默认关闭；页面右上角「快捷键 Shift+Z/Shift+X 开/关」可启用。启用后按 Shift+Z 将面板展开并居中到屏幕中央，按 Shift+X 直接扫描当前海克斯并把面板居中。
  - **冲突提示**：Shift+Z / Shift+X 不与英雄联盟默认技能键（Q/W/E/R）冲突；但联盟默认 `Z` 是聊天记录、`X` 是攻击型移动，且全局监听不会拦截按键。在聊天框输入大写 Z/X、或你自己改过这两个组合键时仍可能触发。需要完全避开时，把 `config/settings.json` 的 `hotkeys.wake_overlay` / `hotkeys.scan_augments_hotkey` 改成例如 `Ctrl+Shift+Z` / `Ctrl+Shift+X`，再重新打开图标。
- 海克斯品质使用官方配色：**棱彩**为青→紫→金的虹彩渐变，**黄金**为金色，**白银**为银灰；页面和桌面图标保持一致。
- 游戏中如果服务是在选人结束后才启动，会通过 **Live Client Data API** 读取当前英雄，不要求重新进选人。
- 关闭图标或页面开关会退出进程并记住「关闭」，下次插件加载不会再自动弹出；点页面开关或调用 `aram_overlay open` 可重新打开。
- 关闭 **「服务」** 会终止 Python 进程，并同时关闭桌面图标；下次使用时需重新点「服务 开」。
- 页面右上角的 **「桌面图标 开/关」** 开关会立即启动/关闭图标；关闭后即使重载插件也不会自动弹出。

## 页面

| 页签 | 内容 |
|---|---|
| 选人 | 我的英雄胜率/T0–T3/排名、推荐取向；备战席胜率对比、首选海克斯；点击备战席预览出装 |
| 推荐海克斯 | 始终显示当前/预览英雄的版本推荐；在桌面海斗客户端扫描后，叠加「本局识别」的卡片评分、置信度、差值、选取率和样本；DSH 页面不再提供扫描按钮 |
| 出装 | 出门装、核心三件套、鞋子、召唤师技能、命运之武器参考、技能加点 |

页面顶部显示数据版本、LCU 连接状态与当前阶段；也可以用搜索框在没有客户端时查询任意英雄。

### 对局内 OCR

- 用 `mss` 截取游戏客户区，按 **16:9 居中安全区**换算坐标，超宽屏不会把卡排拉伸到侧边。
- 只扫描一条 `vision.augment_title_strip` 横向标题带，默认 `[0.08, 0.38, 0.84, 0.055]`，避开图标和技能描述。
- 预处理为 HSV 亮度/饱和度掩码 + 局部自适应阈值（不使用全局 Otsu），2x 双三次放大，白底黑字加 16px 白边。
- 通过 X 轴墨迹投影自动分卡，原生兼容 **3 卡/4 卡**及长名称折行；再用拼音 + 字形闭集纠错（`pypinyin` + `rapidfuzz`）还原同音/误识字。
- 默认轮询约 250ms；连续 2 帧结果一致才刷新，避免画面粒子导致闪烁。
- 游戏建议使用**无边框/窗口化**；独占全屏可能截到黑屏。
- `vision.region` 仍保留作为无标题带配置时的兼容回退区域；`vision.card_merge_gap_ratio` 控制同卡合并间距，`vision.ocr_closed_threshold` 控制纠错阈值。
- OCR 只读屏幕，不注入游戏、不自动点击卡片。

### F9 视觉调试

- 在 DSH 图标上按 **F9**，或调用 `aram_scan` 并传 `debug=true`，会把调试包写到 `debug_output/<时间>/`：
  - `annotated_strip.png`：蓝色标题带、绿色分卡框和序号；
  - `title_strip_raw.png` / `title_strip_processed.png`；
  - `game_fullscreen.png`（如果可用）；
  - `ocr_log.txt`：卡片数量、原始 OCR、匹配置信度、最终海克斯名。
- legacy 入口也支持 `python src/main.py --debug-vision` 和 F9。`vision.debug_vision=true` 可让每次扫描都导出（只建议排查时开启）。

**注意**：桌面图标是真正的 Windows 置顶悬浮窗；DSH 页面位于 Harness 窗口内，适合副屏。原来的 PySide 完整桌面版仍保留在 `src/main.py`，作为可选 legacy 入口。

## Agent 工具

| 工具 | 作用 |
|---|---|
| `aram_status` | 数据版本、样本量、来源、LCU 状态、当前英雄 |
| `aram_champion` | 英雄胜率/评级/排名 + 推荐海克斯 + 出装摘要 |
| `aram_augment_rank` | 指定英雄对一组海克斯（名称或 ID）评分排序 |
| `aram_build` | 出门/核心/鞋子/召唤师技能/加点/命运之武器 |
| `aram_lcu` | 当前客户端阶段、队列、我的英雄和备战席 |
| `aram_scan` | 对局中截图 OCR 当前海克斯卡片并评分 |
| `aram_refresh` | 从授权数据 URL 下载并原子替换本地缓存 |
| `aram_service` | 启动 / 停止 / 查询本地 Python 服务（不会自动启动） |
| `aram_overlay` | 打开 / 关闭 / 查询桌面置顶图标 |

工具与页面复用同一个服务方法；工具不会越过用户执行游戏操作。

## 数据与许可

- **代码**：MIT（见 [LICENSE](LICENSE)）。
- **内置统计**：`data/seed_16.23.json`，来自 [AramHex 数据仓库](https://github.com/czgreat/aramhex-data) 的 16.23 国服常规快照，截止 2026-11-26，8,401,866 场有效对局。
- **统计协议**：**CC BY-NC 4.0**，必须署名、**禁止商业使用**。引用：海克斯大乱斗统计数据（github.com/czgreat/aramhex-data），CC BY-NC 4.0。
- 统计是部分对局样本；海克斯持有与获胜是相关关系，不代表因果；低样本组合波动大。
- 商业使用必须替换数据源并移除内置快照。详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 刷新数据

内置的是打包快照，**不会自动更新**。页面右上角的 **「更新数据」** 会在确认 CC BY-NC 4.0 许可后，从 AramHex 拉取最新快照、重建 `data/seed_16.23.json` 并重新导入本地缓存；需要网络，通常需要几十秒到几分钟。

```powershell
python scripts/sync_data.py --accept-license
```

或让模型调用 `aram_refresh`（需要 `data.stats_url` 或传入 URL）。服务会校验数据格式并原子导入 `data/cache/dsh_stats.sqlite3`，不破坏旧缓存。

上游快照没有固定更新频率，通常随数据采集批次/版本更新；想用新数据时手动点一次即可。

## 页面/服务结构

```text
aram-mayhem-assistant/
├── package.json                 # DSH bundle manifest
├── cordis.patch.yml             # Host 行、pythonPath、overlay
├── index.js                     # Host 插件：按需启停服务、注册 aram_* 工具
├── client.js                    # DSH Web 页面 + 侧边栏入口
├── scripts/desktop_overlay.py   # 屏幕置顶小图标 / 展开悬浮窗
├── scripts/dsh_service.py       # 本地 HTTP 服务
├── icon.svg / locale/ / docs/   # Plugin Manager 展示资源
├── src/                         # 复用统计、LCU、OCR 模块
├── data/seed_16.23.json         # 内置快照（CC BY-NC 4.0）
├── config/settings.json         # OCR 区域、数据源
├── requirements-dsh.txt
└── src/main.py                  # 可选 legacy PySide 桌面版
```

服务端点：

```text
GET  /health  /meta  /snapshot  /champions  /champion  /augments  /build
GET  /overlay/status
POST /scan    /refresh    /overlay/start    /overlay/stop
```

## 常见问题

### 桌面「海」图标没有出现
1. 如果正在游戏，先把游戏切到**无边框**（独占全屏会盖住置顶图标）；
2. 让 Agent 调用 `aram_overlay open`；
3. 确认 `python -m pip install -r requirements-dsh.txt`（需要 PySide6）；
4. 手动运行 `python scripts/desktop_overlay.py --root .` 看报错；
5. 查看 `logs/overlay.log`；如果提示已有实例，先运行 `aram_overlay close`。

### 图标在游戏里看不到
- 九成是游戏用了**独占全屏**（`game.cfg` 的 `WindowMode=0`）。按 Esc → 视频 → 窗口模式改成**无边框**。
- Windows 的普通置顶窗口不能覆盖独占全屏；这不是识别失败。
- 切到无边框后图标仍在原位置，点击即可展开。

### 安装失败：没有写入权限 / EPERM
如果日志里出现：

```text
ERR_PNPM_EPERM ... rename '...\node_modules\aram-mayhem-dsh_tmp_...'
  -> '...\node_modules\aram-mayhem-dsh'
```

这通常不是磁盘 ACL，而是**卸载本地目录版后残留的 junction（目录链接）**，或旧插件进程仍占用目录。按下面清理：

1. 先关闭桌面「海」图标，并退出 DSH；
2. 确认 profile 目录（DSH 里运行 PowerShell 时可直接用 `$env:DSH_PROFILE_DIR`）；
3. 删除残留链接（只删链接，不删源码目录）：

   ```powershell
   $profile = "$env:USERPROFILE\.dsh\profiles\desktop"  # 按实际 profile 修改
   cmd /c rmdir "$profile\node_modules\aram-mayhem-dsh"
   ```

4. 重新打开 DSH，在 **Plugins → Add plugin** 选择 npm 包 `aram-mayhem-dsh`，或选择解压后的目录。

> 不要在同一次运行中把「本地目录版」直接覆盖安装成 npm 版；先卸载、关闭 DSH、清掉 `node_modules\aram-mayhem-dsh` 残留，再安装。正常卸载 npm 版不会留下这个目录。

### 侧边栏没有「海斗助手」
- 确认 bundle 已安装并启用；
- 新开一个会话/刷新 DSH 页面；
- 查看 Plugin Manager 的 bundle 详情与错误。

### 页面显示「本地服务未启动」
页面现在会把 `logs/dsh-service.log` 的最后几行直接显示出来，先按报错逐项排查：

1. **Python 不存在或不是同一个 Python**：`where python`、`python --version`；Microsoft Store 的 `python.exe` 别名、或 `pip` 装到另一个 Python，都会导致服务启动后立即退出。建议用 python.org 的 64 位 Python 3.11/3.12，并用同一个 `python -m pip` 安装。
2. **依赖缺失**：在插件目录执行 `python -m pip install -r requirements-dsh.txt`；日志里通常是 `ModuleNotFoundError`、`No module named 'requests'/'PySide6'/'rapidocr_onnxruntime'`。
3. **端口 8123 被旧服务占用**：`netstat -ano | findstr :8123`，结束对应 PID；卸载旧版本后旧 Python 服务可能还在后台。
4. **服务进程启动后立即退出**：看页面错误里的日志尾部；常见是 Python 版本过旧、32 位 Python 没有 onnxruntime/PySide6 轮子、配置文件损坏或无写权限。
5. **手动验证**：在插件目录运行 `python scripts/dsh_service.py --port 8123 --root .`，再打开 `http://127.0.0.1:8123/health`；前台运行能看到完整 traceback。
6. 服务固定使用 8123；确认杀毒软件没有拦截 Python/`dsh_service.py`。

### 扫描不到海克斯
- 游戏用无边框/窗口化；
- 在 `config/settings.json` 扩大 `vision.region`，或降低 `vision.match_threshold`；
- 首次 OCR 加载模型需要时间，稍等再点「扫描当前海克斯」；
- 检查服务日志 `logs/dsh-service.log`。

### LCU 显示「未连接」

客户端已经打开但仍显示未连接时，页面会显示 **手动配置客户端路径**：

1. 点「浏览…」选择英雄联盟安装目录，或直接粘贴路径；
2. 选择后自动保存并重连；
3. 常见 WeGame 路径：`H:\WeGameApps\英雄联盟`；
4. 路径会写入 `config/settings.json` 的 `lcu.install_dir`，下次启动继续使用。

也支持直接选择安装目录里的 `lockfile` 文件。

### 数据太旧
页面显示的是内置 16.23 快照，不是实时全服数据。运行 `scripts/sync_data.py` 或配置 `data.stats_url` 后使用 `aram_refresh`。

## 发布流程

GitHub Release → npm → awesome-dsh-plugin，三个平台的命令、版本同步和本地认证位置见 [docs/PUBLISHING.zh.md](docs/PUBLISHING.zh.md)。

## 已知限制

- 桌面图标是独立的置顶窗口；DSH 页面属于 Harness UI，不跟随游戏窗口移动。
- 桌面图标需要 PySide6 与可用的桌面会话；无头/远程环境只能使用页面或工具。
- OCR 对分辨率、UI 缩放、字体渲染敏感；可能误识别，推荐分已做样本平滑和阈值控制。
- 技能加点默认为通用模板，可用 `config/skill_orders.json` 覆盖后重建数据；出门装/鞋子是按定位推荐，不是严格胜率统计。
- LCU 是非公开接口，客户端更新可能导致字段变化；游戏内当前英雄会尝试用 Live Client Data API 兜底。
- 内置统计禁止商业使用。
