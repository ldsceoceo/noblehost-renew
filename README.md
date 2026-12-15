## 环境变量

| 变量 | 位置 | 必填 | 说明 |
|------|------|------|------|
| `EMAIL` | Secret | ✅ | 登录邮箱 |
| `PASSWORD` | Secret | ✅ | 登录密码 |
| `COOKIE` | Secret | ❌ | 登录态 JSON，配了优先复用，运行后自动回写刷新 |
| `NODE_LINK` | Secret | ❌ | 代理链接（vmess/vless/trojan/tuic/hysteria2/anytls/socks5），不配则直连 |
| `TG_BOT_TOKEN` | Secret | ❌ | Telegram Bot Token |
| `TG_CHAT_ID` | Secret | ❌ | Telegram Chat ID |
| `GH_PAT` | Secret | ❌ | 带 `repo` 的 classic PAT：回写 `COOKIE`。默认 `GITHUB_TOKEN` 不能写 Secret |
| `RENEW_THRESHOLD_H` | Variable | ❌ | 剩余小时数 ≤ 该值才续期，默认 `168`。续期重置为 7 天；必须 ≥ 6 天，避免月末 3 天短间隔时跳过后过期 |
