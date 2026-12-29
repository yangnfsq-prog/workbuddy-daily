# WorkBuddy 每日值守

用 **GitHub Actions** 每天自动完成 WorkBuddy 的：

- ✅ 每日签到（领取每日积分）
- 🐱 猫猫旅行（自动出发 / 旅行中等待 / 到达后领奖）
- 🌐 把脱敏后的状态写入 `docs/status.json`，由 **GitHub Pages** 展示为一个实时看板网站（隐私模式：不显示余额）

## 它是怎么工作的

```
GitHub Actions（每 30 分钟）
   │  1. 从仓库 Secret 还原 WorkBuddy 登录会话
   │  2. 在 runner 上启动 workbuddy2api 本地代理（127.0.0.1:8787）
   │  3. 调用代理的管理 API：
   │       - 查签到状态，未签到则领取
   │       - 调猫猫旅行状态机（出发/等待/领奖）
   │  4. 写 docs/status.json 并提交回仓库
   ▼
GitHub Pages（docs/）──> 打开网站即可看到看板
```

所有账号信息、令牌只存在于 GitHub 仓库的 Secret 里，不会进入代码和状态文件；公开的看板不显示积分余额、账号 ID、昵称或本机路径。

## 网站（GitHub Pages）

仓库的 `docs/` 目录就是网站：

- `docs/index.html`：纯静态看板（无需构建）
- `docs/status.json`：每次定时任务更新
- 页面每 5 分钟自动刷新一次

开启方式：仓库 **Settings → Pages → Build and deployment → Source: Deploy from a branch → Branch: `main` / 目录 `/docs`**，保存后访问
`https://<你的用户名>.github.io/<仓库名>/`。

## 本机计划任务（当前实际运行方式）

不依赖 GitHub Actions 也能持续运行：Windows 计划任务每 30 分钟执行一次，跑完后通过 GitHub API 更新 `docs/status.json`。

- 任务名：`WorkBuddy Daily`（每 30 分钟）
- 包装脚本：`D:\workbuddy2api\run-daily-and-publish.ps1`
- 流程：`run_daily.py`（签到 + 猫猫旅行）→ `privacy_guard.py`（隐私扫描）→ `gh api` 上传 `docs/status.json`
- 日志：`D:\workbuddy2api\daily-task.out.log`

注册命令（Windows PowerShell）：

```powershell
schtasks /Create /TN "WorkBuddy Daily" /TR "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"D:\workbuddy2api\run-daily-and-publish.ps1\"" /SC MINUTE /MO 30 /ST 00:00 /F
```

> GitHub Actions 云端定时也是一条可选路线：本地开发树里有 `.github/workflows/daily.yml`，但上传工作流文件需要 GitHub 令牌具备 `workflow` 权限（在仓库 Settings → Actions 里配置好 Secret 后再授权上传即可）。

## 首次配置（换账号 / Fork 后必做）

1. **准备账号会话包**

   在你本机已经登录过 workbuddy2api 的机器上（Windows 默认目录）：

   ```text
   C:\Users\<用户>\.workbuddy2api\accounts\
     ├─ account-acct_xxxx.json   # 含登录令牌，敏感
     └─ index.json               # 当前活跃账号
   ```

   把这两个文件打成一个 zip，再转成 base64：

   ```powershell
   Add-Type -AssemblyName System.IO.Compression.FileSystem
   $src = "$env:USERPROFILE\.workbuddy2api\accounts"
   $zip = "$env:TEMP\accounts.zip"
   $za = [System.IO.Compression.ZipFile]::Open($zip, 'Create')
   Get-ChildItem $src -File | Where-Object { $_.Name -like 'account-*.json' -or $_.Name -eq 'index.json' } |
     ForEach-Object { [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($za, $_.FullName, $_.Name) }
   $za.Dispose()
   [Convert]::ToBase64String([IO.File]::ReadAllBytes($zip)) | Set-Content "$env:TEMP\accounts.b64" -NoNewline
   ```

2. **添加 GitHub Secret**

   仓库 **Settings → Secrets and variables → Actions → New repository secret**：

   - 名称：`WORKBUDDY_ACCOUNTS_B64`
   - 值：上一步 `accounts.b64` 的全部内容（一长串 base64）

3. **开启 Actions 写权限**

   仓库 **Settings → Actions → General → Workflow permissions** 选择
   **Read and write permissions**（工作流也需要能提交 `docs/status.json`）。

4. **手动触发一次**

   仓库 **Actions → WorkBuddy daily → Run workflow**，等 1~2 分钟，看 `docs/status.json` 是否更新、Pages 是否出数据。

## 时间表

- `cron: "*/30 * * * *"`（UTC 时间，每 30 分钟一次，全天 48 次）
- 猫猫旅行的状态机：第一次运行出发 → 之后运行显示旅行中 → 到达后自动领奖 → 次日重复
- 每日签到：当天已签到就跳过，未签到就领取

> GitHub Actions 的 cron 在高峰期可能延迟几分钟到几十分钟，这是平台行为；对签到/旅行影响不大，因为脚本每次都先查状态再决定动作。

## 本地运行（可选）

如果不想依赖 Actions，也可以直接在本机（Windows 已配置好）运行：

```powershell
# 启动本地代理（开机自启已配置好）
D:\workbuddy2api\start-proxy.cmd

# 手动跑一次每日任务
python scripts/run_daily.py
```

本机已有：
- 代理：`D:\workbuddy2api\start-proxy.cmd`（登录 Windows 后自动隐藏启动）
- 自动签到：代理已开启 `auto_checkin_enabled`（每天北京时间 0 点后自动查/领）
- 自动猫猫旅行：代理已开启自动模式（前提：账号已在 WorkBuddy 成长中心领养猫猫，否则上游返回 `no_buddy`）

## 安全与限制

- **绝对不要**把 `account-*.json`、`index.json`、`accounts.b64` 提交到仓库或贴到 Issue；`.gitignore` 已屏蔽常见文件名。
- 公开看板（`docs/status.json`）只包含「签到是否成功」「旅行状态/错误码」两类布尔或枚举信息，**不包含余额、账号 ID、UID、昵称、邮箱、令牌或本机路径**。
- 仓库内置 `scripts/privacy_guard.py`，提交前扫描令牌、JWT、账号 ID、本地用户路径等敏感模式，命中即失败；GitHub 侧同时启用 Secret scanning 与 Push protection（若计划支持）。
- Actions 工作流只在 `schedule` / `workflow_dispatch` 触发，不监听 `pull_request_target`，不向 fork 暴露 Secret；权限仅为 `contents: write`（用于提交状态文件）。
- Secret 一旦泄露，请到 WorkBuddy 退出登录 / 重新登录使旧令牌失效，再重新生成 Secret。
- 本项目依赖第三方包 [`workbuddy2api`](https://pypi.org/project/workbuddy2api/) 的非官方接口；WorkBuddy 改版后可能失效。
- 签到、猫猫旅行、积分规则以上游为准；积分包有有效期。
- GitHub 托管 runner 出口 IP 每次不同，如果上游风控，可能提示登录失效（401），重新登录并更新 Secret 即可。
- `猫猫旅行` 需要账号已拥有/领养猫猫；若状态显示「未领养猫猫（no_buddy）」，请先在 WorkBuddy 的成长中心完成领养。

## 目录

```
.github/workflows/daily.yml   GitHub Actions 定时任务
scripts/run_daily.py         每日任务编排（启动代理 → 签到 → 猫猫旅行 → 写脱敏状态）
scripts/privacy_guard.py      提交前隐私扫描（令牌 / 账号 ID / 本地路径等）
docs/index.html               GitHub Pages 看板
docs/status.json              定时任务产出的脱敏状态
requirements.txt             workbuddy2api==2.0.9
```
