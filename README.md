# 🚀 NobleHost 自动续期（GitHub Actions）

基于 [SeleniumBase UC 模式](https://github.com/seleniumbase/SeleniumBase) 的 GitHub Actions 自动续期脚本，
用于定时登录 <https://game.noblehost.cc> 并调用站内续期接口，每台服务器 +7 天。

底座来自 `续期脚本参考示例/eooce/katabump-renew`（SB UC + xvfb + sing-box + time.txt 保活 + 清理旧运行记录）。

⚠️ 站点登录前有 Cloudflare 整页挑战盾，登录表单和续期弹窗各有一道 Turnstile。
机房节点太脏可能过不了，建议配一个干净节点（`NODE_LINK`）。

━━━━━━━━━━━━━━━━━━━━━━

## 站点机制（来自录制包 `as/`）

| 环节 | 说明 |
|------|------|
| 整页盾 | 打开任意页面先过 Cloudflare Security Verification，约 10–20s 自动放行，页面标题从「请稍候…」变为站点标题 |
| 登录 | `POST /login`，表单 `#loginForm`：`#username` + 密码框 + `#remember_me`，提交前必须拿到表单内 Turnstile（`#turnstile-login`）的 token |
| 登录态 | Flask session-cookie：`session` / `remember_token`（30 天）/ `__nh_did`；无 CSRF token |
| 仪表盘 | 服务器卡片 `.server-card-full-bg[data-server-id]`，到期倒计时在 `[title="Expiration Countdown"]`（如 `6d 15h 20m`，页面无绝对到期时间） |
| 续期 | 点卡片 Renew → `renewServer(id)` 打开 `#renewModal` 并渲染第三道 Turnstile（`#turnstile-renew-server`）→ token 回调里 `POST /api/server/{id}/renew`，body `{"cf-turnstile-response": token}`，成功 +7 天 |

## 脚本流程

1. `SB(uc=True, headless=False)` 启动真 Chrome，先访问 `https://api.ip.sb/ip` 打印出口 IP
2. 打开首页过整页盾
3. 有 `COOKIE` → 注入 cookie 复用登录态；失效则回退 `EMAIL` + `PASSWORD` 登录（登录成功后回写 `state.json`）
4. 解析仪表盘所有服务器卡片与倒计时
5. 只对剩余时间 ≤ `RENEW_THRESHOLD_H`（默认 72h）的服务器续期；倒计时解析失败按可续期处理
6. 逐台：`renewServer(id)` → 过 Turnstile（先等静默通过，不行再 `uc_gui_click_captcha`）→ 捕获 `POST /api/server/{id}/renew` 的返回
7. 重新加载仪表盘，按倒计时差值验收（≥ 6 天才算成功）
8. 有实际续期结果才发 TG；未到时间/`DRY_RUN` 只打日志不发通知
9. 退出码：`0` 成功或无需续期，`1` 失败

出错位置自动截图到 `screenshots/`（整页盾/登录页超时、登录 Turnstile 无 token、登录失败、续期弹窗未开、续期 Turnstile 超时、接口拒绝、续期未生效、未捕获异常等）；
`DEBUG=1` 时额外在登录页、登录后、仪表盘、续期弹窗、续期后各截一张。Actions 会把 `screenshots/` 作为 artifact 上传。

━━━━━━━━━━━━━━━━━━━━━━

## 🔐 Secrets 配置

| Secret 名称 | 是否必填 | 说明 |
|-------------|----------|------|
| `EMAIL` | ✅ 必填 | NobleHost 登录邮箱 |
| `PASSWORD` | ✅ 必填 | NobleHost 登录密码 |
| `COOKIE` | ❌ 可选 | storageState / `{"cookies":[...]}` JSON，配了优先复用，成功后自动回写 |
| `NODE_LINK` | ❌ 可选 | 代理链接（vmess/vless/trojan/tuic/hysteria2/anytls/socks5），不配则直连 |
| `TG_BOT_TOKEN` | ❌ 可选 | Telegram Bot Token |
| `TG_CHAT_ID` | ❌ 可选 | Telegram Chat ID |
| `GH_PAT` | ❌ 可选 | 带 `repo` + `workflow` 的 classic PAT，用于回写 `COOKIE`（默认 `GITHUB_TOKEN` 不能写 secret） |

Variables（可选）：`RENEW_THRESHOLD_H`，默认 `72`。

## 使用

1. 在仓库 Settings → Secrets 里填好 `EMAIL` / `PASSWORD`（其余可选）
2. Actions → `NobleHost Auto Renew` → Run workflow，勾 `dry_run` 先看日志和截图
3. 确认能过盾、能登录、能读到倒计时后，再正常跑（cron 默认每月 1/6/11/16/21/26/31 日 UTC 22:30，约每 5 天一次）

## 环境变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `BASE_URL` | `https://game.noblehost.cc` | 站点地址 |
| `EMAIL` / `PASSWORD` | - | 登录凭据 |
| `COOKIE` | - | 登录态 JSON，优先使用 |
| `STATE_FILE` | `state.json` | 登录态落盘路径（用于回写 secret） |
| `SERVER_IDS` | 全部 | 逗号分隔，只处理指定服务器 |
| `RENEW_THRESHOLD_H` | `72` | 剩余小时数 ≤ 该值才续期（5 天跑一次、7 天周期，留 2 天缓冲） |
| `SHIELD_TIMEOUT` | `240` | 整页盾/页面加载等待秒数 |
| `DRY_RUN` | - | `1` 只检查不续期 |
| `DEBUG` | - | `1` 额外截调试图 |
| `SHOT_DIR` | `screenshots` | 截图目录 |
| `IS_PROXY` / `PROXY_SERVER` | - | 由 `setup_proxy.sh` 写入，无需手填 |

## 注意事项

- 必须真 Chrome + headful（xvfb），headless 过不了 Cloudflare
- 整页盾在机房 IP 上可能超时：先看截图判断是盾没过还是表单没渲染；ubuntu 实在过不了可换 `macos-latest` 并去掉 `xvfb-run`
- 站点是否限制续期窗口未验证；若日志出现「续期被拒绝」，把原文发出来再调 `RENEW_THRESHOLD_H`
- `as/`、`state.json`、`screenshots/` 已在 `.gitignore`，不会入库
