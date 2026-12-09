## 环境变量

| 变量 | 位置 | 必填 | 说明 |
|------|------|------|------|
| `EMAIL` | Secret | ✅ | 登录邮箱 |
| `PASSWORD` | Secret | ✅ | 登录密码 |
| `COOKIE` | Secret | ❌ | 登录态 JSON，配了优先复用，运行后自动回写刷新 |
| `NODE_LINK` | Secret | ❌ | 代理链接（vmess/vless/trojan/tuic/hysteria2/anytls/socks5），不配则直连 |
| `TG_BOT_TOKEN` | Secret | ❌ | Telegram Bot Token |
| `TG_CHAT_ID` | Secret | ❌ | Telegram Chat ID |
| `GH_PAT` | Secret | ❌ | 带 `repo` + `workflow` 的 classic PAT：回写 `COOKIE`、改 workflow 的 cron。默认 
