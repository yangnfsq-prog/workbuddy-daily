# WorkBuddy 每日值守

用 **GitHub Actions** 定时完成 WorkBuddy 的：

- ✅ 每日签到（领取每日积分）
- 🐱 猫猫旅行（自动领养 / 出发 / 旅行中等待 / 到达后领奖）
- 🌐 把脱敏后的状态写入 `docs/status.json`，由 **GitHub Pages** 展示为看板网站

实现已从 PyPI 的 Python 版 `workbuddy2api` 切换为维护版 **[WorkBuddy2API Panel](https://github.com/misakano7545/workbuddy2api-panel)**（Go，单二进制，使用官方 WorkBuddy 身份与设备令牌机制，解决了国内版第三方反代频繁 401/12153 的问题）。

## 它是怎么工作的

```
GitHub Actions（每 30 分钟 / workflow_dispatch）
   │  1. 从 Secret WORKBUDDY_AUTH_B64 还原账号凭证到 panel/auths/
   │  2. 下载维护版面板 wb2api（linux-amd64 发布包）到 panel/
   │  3. scripts/run_daily.py：
   │       - 生成 config.json（仅监听 127.0.0.1，关闭面板自带定时器）
   │       - 启动 wb2api，等待 /healthz healthy >= 1
   │       - GET /panel/api/overview 取账号列表与积分余额
   │       - 对每个账号 POST /panel/api/accounts/{uid}/checkin
   │       - POST /panel/api/travel_all 触发一次猫猫旅行巡检
   │       - 从面板日志解析旅行结果（领养 / 出发 / 待出发 / 已达上限等）
   │       - 写 docs/status.json（签到、猫猫旅行、积分余额）
   │       - 停止面板进程
   │  4. scripts/privacy_guard.py 隐私扫描
   │  5. 提交 docs/status.json 回仓库 → Pages 自动更新
   ▼
看板网站：https://yangnfsq-prog.github.io/workbuddy-daily/
```

账号凭证、UID、昵称、令牌不会进入 `status.json`；看板展示积分余额，因此该数值在公开仓库与网站可见。

## 看板网站

- 地址：https://yangnfsq-prog.github.io/workbuddy-daily/
- 数据：`docs/status.json`，页面每 5 分钟自动刷新
- 展示：积分余额（当前 / 总额）、签到状态（已签到 / 未签到 / 异常）、猫猫旅行状态（未达领养条件 / 已领养 / 已出发 / 旅行中 / 已领奖 / 今日已达上限）、最近更新时间

## 仓库 Secret 配置

仓库 **Settings → Secrets and variables → Actions** 需要两个 Secret：

| Secret | 内容 |
|---|---|
| `WORKBUDDY_AUTH_B64` | 维护版账号凭证文件的 base64(zip)。zip 内是 `workbuddy-<uid>.json`（来自面板 `auths/` 目录） |
| `WORKBUDDY_API_KEY` | 任意随机字符串，用作云端面板的本地 API Key（只在本机回环使用） |

旧 Python 版的 `WORKBUDDY_ACCOUNTS_B64` 已删除。

### 如何得到新的账号凭证文件

1. 本机运行维护版面板（或使用现有 `D:\workbuddy2api-panel\app\wb2api.exe`）
2. 打开面板 `/panel/` → 添加账号 → OAuth 登录 WorkBuddy；成功后凭证保存为 `auths/workbuddy-<uid>.json`
3. 只把这个文件打成 zip 再 base64，写入 `WORKBUDDY_AUTH_B64`

PowerShell 示例：

```powershell
Add-Type -AssemblyName System.IO.Compression.FileSystem
$auth = 'D:\workbuddy2api-panel\auths\workbuddy-<uid>.json'
$zip = "$env:TEMP\auth.zip"
$za = [System.IO.Compression.ZipFile]::Open($zip, 'Create')
[void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($za, $auth, (Split-Path $auth -Leaf))
$za.Dispose()
[Convert]::ToBase64String([IO.File]::ReadAllBytes($zip))
```

## 工作流文件

`.github/workflows/daily.yml`：

- 触发：`schedule` 每 30 分钟（UTC cron `*/30 * * * *`）+ `workflow_dispatch`
- 权限：`contents: write`（仅用于提交 `docs/status.json`）
- 步骤：检出 → Python 3.12 → 还原账号 → 下载维护版面板 → 运行 `scripts/run_daily.py` → 隐私扫描 → 提交状态
- 不监听 `pull_request` / `pull_request_target`，fork 无法读取 Secret

## 本地备用

本机曾用 `D:\workbuddy2api\run-daily-and-publish.ps1` + 计划任务 `WorkBuddy Daily` 做本地定时；切换到维护版与云端 Actions 后已停用，避免与云端同时使用同一账号导致令牌冲突。维护版本机面板位于：

- 程序：`D:\workbuddy2api-panel\app\wb2api.exe`
- 配置：`D:\workbuddy2api-panel\app\config.json`（`127.0.0.1:8787`，API Key 供 DSH 的 `workbuddy` provider 使用）
- 启动脚本：`D:\workbuddy2api\start-proxy.ps1`（开机启动快捷方式指向它）

## 注意事项

- **同一账号不要在多地同时登录/刷新**：本机面板与云端 Actions 共用同一份账号会话，理论上存在同时刷新令牌互相失效的风险；如出现异常登录提示，优先保留一处使用。
- 新账号的猫猫旅行目前返回 `adopt skipped (conversation threshold not reached)`：表示尚未达到领养猫猫的活跃度门槛，面板每日巡检会自动重试，达标后自动领养并开始旅行。
- 第三方客户端存在账号风控风险，如上游提示 `11140 request illegal`（账号存在异常行为被限制），需走官方申诉或等自动解除。
- DeepSeek 账号余额不足是独立问题，与 WorkBuddy Credits 无关。
- `status.json` 中不含任何密钥或账号标识；`scripts/privacy_guard.py` 会在提交前扫描并拦截敏感内容（JWT、账号 ID、令牌、本机用户路径等）。积分余额（`points`）为看板展示项，仓库公开，此数值对所有人可见。

## 目录

```
.github/workflows/daily.yml   GitHub Actions 定时任务
scripts/run_daily.py          每日任务编排（维护版面板：签到 → 猫猫旅行 → 写状态）
scripts/privacy_guard.py      提交前隐私扫描
docs/index.html               GitHub Pages 看板
docs/status.json              定时任务产出的脱敏状态
requirements.txt              （已不需要，Python 版不再使用）
```
