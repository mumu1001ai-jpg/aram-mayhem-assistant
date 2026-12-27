# 第三方声明 / Third-Party Notices

本项目代码采用 MIT 许可。以下内容有独立来源与许可，**不适用 MIT**。

## 1. 海克斯大乱斗统计数据

- 文件：`data/seed_16.23.json`（以及由 `scripts/sync_data.py` 生成的同类快照）
- 来源：[czgreat/aramhex-data](https://github.com/czgreat/aramhex-data)
- 在线查询：[aramhex.com/data](https://aramhex.com/data)
- 协议：[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)
- 引用要求：海克斯大乱斗统计数据（github.com/czgreat/aramhex-data），CC BY-NC 4.0
- 快照：16.23 国服常规，数据截止 2026-11-26，8,401,866 场有效对局
- 修改说明：本项目将上游 JSON 聚合为英雄胜率、海克斯全局/英雄交叉胜率、核心三件套、命运之武器首件参考；补充按定位推导的出门装/鞋子和通用技能加点模板。统计数值来自上游，推导字段不是上游原始统计。
- **限制**：CC BY-NC 4.0 禁止商业使用。若要商业使用，请删除此快照并替换为你拥有授权的数据源。

上游口径（摘录并翻译）：
- 统计的是部分对局，不是全服数据。
- 海克斯按对局结束时六槽持有统计；同一玩家同 ID 去重，任意槽位持有即计入。
- 持有某海克斯与获胜是相关关系，不代表因果。
- 各区样本直接合并，不加权；少于 3000 人次标记 low_sample。
- 命运之武器使用首件传说装备作参考。

## 2. 游戏名称与元数据

- 英雄名称/称号、海克斯名称/稀有度、装备名称与图标路径来自 Riot Games / 腾讯公开游戏资料（Data Dragon、CommunityDragon、LCU）。
- 英雄联盟（League of Legends）、海克斯大乱斗（ARAM: Mayhem）及相关名称、素材版权归 Riot Games, Inc. 与腾讯所有。
- 本项目是非官方粉丝工具，与 Riot Games、腾讯无关联，未获其背书。
- 本项目不附带英雄/海克斯/装备图标或原画文件；界面头像为自绘占位图与文字。
- 使用本项目时请遵守 Riot Games 第三方应用政策与腾讯客户端用户协议。本项目不提供自动操作、内存读取或任何影响对局公平性的功能。

## 3. Python 依赖

依赖通过 `requirements.txt` 安装，各自遵循其上游许可，主要包括：

- PySide6 / Qt for Python — LGPLv3 / 商业许可（Qt）
- requests — Apache-2.0
- psutil — BSD-3-Clause
- websockets — BSD-3-Clause
- mss — MIT
- rapidocr_onnxruntime — Apache-2.0（RapidOCR）
- onnxruntime — MIT
- Pillow — HPND
- numpy — BSD-3-Clause
- pytest — MIT

请以各依赖包内附带的 LICENSE 为准。

## 4. 测试夹具

- `tests/fixtures/simulated_cards.png` 由 `tests/test_vision_ocr.py` 使用系统字体动态绘制，仅包含通用中文文字与色块，不包含游戏截图、图标或原画。
