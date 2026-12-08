# 仓库发布流程（GitHub / npm / awesome-dsh-plugin）

本文件只记录流程与本地认证位置，**不要写入 token 或密码**。

## 0. 本地认证

### GitHub

- 账号：`mumu1001ai-jpg`
- 凭据：Git Credential Manager（GCM），已存入 Windows 凭据管理器
- 稳定的 Git/GCM 安装：`C:\Users\mumu\AppData\Local\Programs\mingit-gcm`
  - `cmd\git.exe`
  - `ucrt64\bin\git-credential-manager.exe`
- 用户 PATH 已包含：
  - `C:\Users\mumu\AppData\Local\Programs\mingit-gcm\cmd`
  - `C:\Users\mumu\AppData\Local\Programs\mingit-gcm\ucrt64\bin`
- Git 全局配置：
  - `credential.helper=manager`
  - `credential.https://github.com.helper=manager`
  - `credential.useHttpPath=true`
- 需要脚本读取 token 时，通过 Git 凭据接口读取，不要打印到日志：

```powershell
git credential fill
# 输入 protocol=https / host=github.com，读取 password= 字段
```

### npm

- 账号：`mumu1001ai`
- token 来源：`C:\Users\mumu\Desktop\npm.txt`（以 `npm_` 开头的那一行）
- 已写入：`C:\Users\mumu\.npmrc`

```ini
registry=https://registry.npmjs.org/
//registry.npmjs.org/:_authToken=<token>
```

验证：

```powershell
npm whoami
```

`npm.txt` 和 `.npmrc` 都不要提交到 Git。

## 1. GitHub 发布

在项目目录：

```powershell
pytest -q
ruff check src scripts tests
node --check index.js
node --check client.js
```

更新版本（三处保持一致）：

- `package.json`
- `scripts/dsh_service.py` 的 `VERSION`
- `src/__init__.py` 的 `__version__`

提交并推送：

```powershell
git add -A
git commit -m "feat: ..."
git push origin main
```

打标签和 Release：

```powershell
git tag -a vX.Y.Z -m "aram-mayhem-dsh X.Y.Z"
git push origin vX.Y.Z
```

构建分享包：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\package_share.ps1
```

Release 附件使用 `dist/aram-mayhem-assistant-X.Y.Z.zip`。
仓库：https://github.com/mumu1001ai-jpg/aram-mayhem-assistant

## 2. npm 发布

确认 `.npmrc` 已配置，且 `package.json` 版本已更新：

```powershell
npm publish --access public
```

发布后等待 registry 处理，再验证：

```powershell
npm view aram-mayhem-dsh dist-tags --json
npm view aram-mayhem-dsh@X.Y.Z dist.tarball
```

把本地 DSH 插件切换到新版本后，验证：

- `aram_service start`
- 页面和图标正常
- `python scripts/dsh_service.py --port 8123 --root .` 可启动

npm：https://www.npmjs.com/package/aram-mayhem-dsh

## 3. awesome-dsh-plugin

上游：https://github.com/awesome-dsh-plugin/awesome-dsh-plugin

Fork：`mumu1001ai-jpg/awesome-dsh-plugin`  
分支：`add-aram-mayhem`  
条目：`data/plugins/mumu1001ai-jpg__aram-mayhem-assistant.yml`

条目格式：

```yaml
url: https://github.com/mumu1001ai-jpg/aram-mayhem-assistant
name: mumu1001ai-jpg/aram-mayhem-assistant
category: tools
description:
  en: "ARAM: Mayhem companion for DSH: champion, augment and build overlay, LCU detection, and 3/4-card OCR."
  zh: "《英雄联盟》海克斯大乱斗 DSH 助手：英雄/海克斯/出装、LCU 识别与 3/4 卡 OCR 标题识别。"
icon: https://raw.githubusercontent.com/mumu1001ai-jpg/aram-mayhem-assistant/main/assets/icon-180.png
```

要求：
- 文件名必须是 `owner__repo.yml`
- 仓库必须声明 `dsh.bundle`
- 仓库创建超过 24 小时
- 一个 PR 只加/改一个条目
- 不要手改生成的 README

开 PR：

```text
https://github.com/awesome-dsh-plugin/awesome-dsh-plugin/compare/main...mumu1001ai-jpg:add-aram-mayhem?expand=1
```

等待 `PR check` 和 `Submission gate` 全绿，再由维护者合并。

当前 PR：https://github.com/awesome-dsh-plugin/awesome-dsh-plugin/pull/20750

## 4. 三个平台的顺序

1. **GitHub**：先打 tag、建 Release、上传 zip，保证源码和版本可追溯。
2. **npm**：用同一个版本号发布，安装并验证。
3. **awesome-dsh-plugin**：更新条目并开 PR，等自动检查和人工合并。

不要先发 npm 再改 GitHub 版本号，否则用户看到的源码、Release 和 npm 会不一致。
