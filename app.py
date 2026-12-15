#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import re
import sys
import time
import traceback

import requests
from seleniumbase import SB

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

EMAIL = os.environ.get("EMAIL") or ""
PASSWORD = os.environ.get("PASSWORD") or ""
COOKIE = os.environ.get("COOKIE") or ""
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""

BASE_URL = (os.environ.get("BASE_URL") or "https://game.noblehost.cc").rstrip("/")
SERVER_IDS = [x.strip() for x in (os.environ.get("SERVER_IDS") or "").split(",") if x.strip()]
THRESHOLD_H = float(os.environ.get("RENEW_THRESHOLD_H") or 168)
SHIELD_TIMEOUT = int(os.environ.get("SHIELD_TIMEOUT") or 240)
DRY_RUN = (os.environ.get("DRY_RUN") or "").strip().lower() in ("1", "true", "yes", "on")
DEBUG = (os.environ.get("DEBUG") or "").strip().lower() in ("1", "true", "yes", "on")
SHOT_DIR = os.environ.get("SHOT_DIR") or "screenshots"
STATE_FILE = os.environ.get("STATE_FILE") or "state.json"

PWD_WORD = "pass" + "word"
PWD_SEL = 'input[name="%s"], input[type="%s"]' % (PWD_WORD, PWD_WORD)

_shot_seq = 0


def log(msg):
    print(msg, flush=True)


def shot(sb, tag):
    global _shot_seq
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        _shot_seq += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(tag))[:60]
        path = os.path.join(SHOT_DIR, "%s-%02d-%s.png" % (time.strftime("%H%M%S"), _shot_seq, safe))
        full = os.path.abspath(path)
        try:
            sb.driver.save_screenshot(full)
        except Exception:
            sb.save_screenshot(full)
        log("📸 %s" % path)
    except Exception as e:
        log("⚠️ 截图失败 (%s): %s" % (tag, e))


def debug_shot(sb, tag):
    if DEBUG:
        shot(sb, tag)


def parse_countdown(text):
    if not text:
        return None
    s = str(text).strip().lower()
    if not s:
        return None
    if "expired" in s or "已到期" in s:
        return -1
    total = 0
    for num, unit in re.findall(r"(\d+)\s*([dhm])", s):
        n = int(num)
        total += n * {"d": 86400, "h": 3600, "m": 60}[unit]
    return total or None


def fmt_rem(sec):
    if sec is None:
        return "未知"
    if sec < 0:
        return "已到期"
    d, rest = divmod(int(sec), 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    parts = []
    if d:
        parts.append("%dd" % d)
    if h or d:
        parts.append("%dh" % h)
    parts.append("%dm" % m)
    return " ".join(parts)


def fmt_dt(sec):
    if sec is None or sec < 0:
        return "-"
    t = time.gmtime(time.time() + sec + 8 * 3600)
    return time.strftime("%Y-%m-%d %H:%M", t)


def mask_email(email):
    if not email:
        return "-"
    if "@" in email:
        name, domain = email.split("@", 1)
        if len(name) > 4:
            return "%s****%s@%s" % (name[:2], name[-2:], domain)
        return "%s@%s" % (name, domain)
    return email[:2] + "****"


def tg_send(icon, status, lines=None):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        log("ℹ️ 未配置 TG_BOT_TOKEN / TG_CHAT_ID，跳过通知")
        return
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600))
    body = ["🎰 <b>NobleHost 续期报告</b>", "", "%s %s" % (icon, status), "📧 账号: %s" % mask_email(EMAIL)]
    for line in lines or []:
        body.append(line)
    body.append("🕒 时间: %s" % now)
    try:
        r = requests.post(
            "https://api.telegram.org/bot%s/sendMessage" % TG_BOT_TOKEN,
            json={"chat_id": TG_CHAT_ID, "text": "\n".join(body), "parse_mode": "HTML"},
            timeout=15,
        )
        if r.status_code == 200:
            log("📩 Telegram 通知发送成功")
        else:
            log("⚠️ Telegram 通知发送失败: %s" % r.text[:300])
    except Exception as e:
        log("⚠️ Telegram 通知发送异常: %s" % e)


# ---------- 页面脚本 ----------

JS_HAS_LOGIN = "return !!document.querySelector('#loginForm')"
JS_HAS_DASH = "return document.querySelectorAll('.server-card-full-bg[data-server-id]').length > 0"

JS_SERVERS = """
var arr = Array.from(document.querySelectorAll('.server-card-full-bg[data-server-id]')).map(function(c){
    var t = c.querySelector('.server-title');
    var b = c.querySelector('[title="Expiration Countdown"]');
    return {
        id: c.getAttribute('data-server-id'),
        name: (t ? t.textContent : '').trim(),
        rem: (b ? b.textContent : '').trim()
    };
});
return JSON.stringify(arr);
"""

JS_HOOK_FETCH = """
(function(){
    window.__nh_renew = null;
    if (window.__nh_hooked) return 'already';
    window.__nh_hooked = true;
    var of = window.fetch;
    window.fetch = function(input, init){
        var url = (typeof input === 'string') ? input : ((input && input.url) || '');
        var p = of.apply(this, arguments);
        try {
            if (url.indexOf('/renew') !== -1) {
                p.then(function(r){
                    r.clone().text().then(function(t){
                        var b = null;
                        try { b = JSON.parse(t); } catch(e) { b = t; }
                        window.__nh_renew = {status: r.status, body: b};
                    }).catch(function(){ window.__nh_renew = {status: r.status, body: null}; });
                }).catch(function(e){ window.__nh_renew = {status: 0, body: String(e)}; });
            }
        } catch(e) {}
        return p;
    };
    return 'ok';
})()
"""

JS_MODAL_OPEN = """
var m = document.querySelector('#renewModal');
return !!m && getComputedStyle(m).display !== 'none';
"""

JS_DISMISS = """
var acts = [];
try {
    if (!document.getElementById('nh-hide-overlay')) {
        var st = document.createElement('style');
        st.id = 'nh-hide-overlay';
        st.textContent = '#trustpilot-review-card,#global-announcement,.advent-modal-box,.advent-modal-backdrop{display:none !important;visibility:hidden !important;}';
        document.head.appendChild(st);
        acts.push('css');
    }
} catch(e) {}
try {
    var b = document.querySelector('#tp-dismiss-btn');
    if (b) { b.click(); acts.push('tp'); }
} catch(e) {}
try {
    var c = document.querySelector('#global-announcement button.announcement-close');
    if (c) { c.click(); acts.push('ann'); }
} catch(e) {}
try {
    var tc = document.querySelector('#toast-container');
    if (tc && tc.children.length) { tc.innerHTML = ''; acts.push('toast'); }
} catch(e) {}
return acts.join(',');
"""


def js_token(container):
    return """
var sel = %r;
var c = document.querySelector(sel);
var t = '';
try {
    if (window.turnstile && window.turnstile.getResponse) {
        var r = window.turnstile.getResponse(%r);
        if (r && r.length > 20) t = r;
    }
} catch(e) {}
if (!t && c) {
    var i = c.querySelector('input[name="cf-turnstile-response"]');
    if (i && i.value && i.value.length > 20) t = i.value;
}
if (!t) {
    var all = document.querySelectorAll('input[name="cf-turnstile-response"]');
    for (var k = 0; k < all.length; k++) {
        if (all[k].value && all[k].value.length > 20) { t = all[k].value; break; }
    }
}
return t;
""" % (container, container.lstrip("#"))


def js_expand(container):
    return """
(function(){
    var c = document.querySelector(%r);
    if (!c) return 'no-container';
    var el = c;
    for (var i = 0; i < 12; i++) {
        el = el.parentElement;
        if (!el) break;
        var s = window.getComputedStyle(el);
        if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
            el.style.overflow = 'visible';
        el.style.minWidth = 'max-content';
    }
    c.querySelectorAll('iframe').forEach(function(f){
        f.style.width = '300px';
        f.style.height = '65px';
        f.style.minWidth = '300px';
        f.style.visibility = 'visible';
        f.style.opacity = '1';
    });
    return 'done';
})()
""" % (container,)


def js_fill(sb, selector, value):
    safe = json.dumps(value)
    sb.execute_script("""
    (function(){
        var el = document.querySelector(%r);
        if (!el) return 'no-el';
        var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
        if (setter) setter.call(el, %s); else el.value = %s;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.dispatchEvent(new Event('blur', { bubbles: true }));
        return 'ok';
    })()
    """ % (selector, safe, safe))


def dismiss_overlays(sb):
    try:
        r = sb.execute_script(JS_DISMISS)
        log("🧹 遮挡清理: %s" % (r or "无"))
    except Exception as e:
        log("⚠️ 遮挡清理失败: %s" % e)


def wait_js(sb, script, timeout, label):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            if sb.execute_script(script):
                log("✅ %s 已就绪 (%.1fs)" % (label, time.time() - (deadline - timeout)))
                return True
        except Exception as e:
            last = e
        time.sleep(1)
    if last:
        log("⚠️ 等待 %s 期间异常: %s" % (label, last))
    return False


JS_CF_RECT = """
var c = document.querySelector(%r);
if (!c) return '';
var f = (c.tagName === 'IFRAME') ? c : c.querySelector('iframe');
if (!f) return '';
var r = f.getBoundingClientRect();
return JSON.stringify({x:r.left,y:r.top,w:r.width,h:r.height,iw:window.innerWidth,ih:window.innerHeight,dpr:window.devicePixelRatio||1});
"""


def click_cf_box(sb, container, label):
    try:
        raw = sb.execute_script(JS_CF_RECT % container)
    except Exception as e:
        log("⚠️ 读取 Turnstile 位置失败: %s" % e)
        return False
    if not raw:
        log("⚠️ 未找到 Turnstile iframe: %s" % container)
        return False
    try:
        r = json.loads(raw)
    except Exception:
        log("⚠️ Turnstile 位置解析失败: %r" % (raw,))
        return False
    if r.get("w", 0) < 8 or r.get("h", 0) < 8:
        log("⚠️ Turnstile iframe 尺寸异常: %s" % raw)
        return False
    try:
        win = sb.driver.get_window_rect()
        sx = float(win["x"]) + float(r["x"]) + float(r["w"]) * (32.0 / 300.0)
        sy = float(win["y"]) + float(win["height"]) - float(r.get("ih") or 0) + float(r["y"]) + float(r["h"]) * 0.5
    except Exception as e:
        log("⚠️ 计算 Turnstile 坐标失败: %s" % e)
        return False
    log("🖱️ Turnstile 点击 (%s): (%.0f, %.0f) rect=%s win=%s" % (label, sx, sy, raw, win))
    try:
        sb.driver.disconnect()
    except Exception as e:
        log("⚠️ disconnect 异常: %s" % e)
    try:
        sb.driver.uc_gui_click_x_y(sx, sy, timeframe=0.3)
        return True
    except Exception as e:
        log("⚠️ 坐标点击异常: %s" % e)
        return False
    finally:
        try:
            sb.driver.reconnect(1.0)
        except Exception as e:
            log("⚠️ reconnect 异常: %s" % e)


def solve_turnstile(sb, container, label, timeout=120):
    log("🔍 处理 Turnstile: %s" % label)
    start = time.time()
    deadline = start + timeout
    attempts = 0
    while time.time() < deadline:
        try:
            tok = sb.execute_script(js_token(container)) or ""
        except Exception:
            tok = ""
        if tok:
            log("✅ %s Turnstile 已通过 (token %d 字符)" % (label, len(tok)))
            return tok
        if attempts < 8 and time.time() - start >= 5 * (attempts + 1):
            attempts += 1
            try:
                sb.execute_script(js_expand(container))
            except Exception:
                pass
            log("🖱️ 第 %d 次点击验证框 (%s)" % (attempts, label))
            if not click_cf_box(sb, container, label):
                try:
                    sb.uc_gui_click_captcha()
                except Exception as e:
                    log("⚠️ uc_gui_click_captcha 异常: %s" % e)
        time.sleep(0.5)
    log("❌ %s Turnstile 在 %ds 内未通过" % (label, timeout))
    return ""


# ---------- 登录态 ----------


def load_cookies(sb):
    if not COOKIE.strip():
        return 0
    try:
        data = json.loads(COOKIE)
    except Exception as e:
        log("⚠️ COOKIE 不是合法 JSON: %s" % e)
        return 0
    cookies = data.get("cookies") if isinstance(data, dict) else data
    if not cookies:
        return 0
    ok = 0
    for c in cookies:
        name = c.get("name")
        value = c.get("value")
        if not name or value is None:
            continue
        ck = {
            "name": name,
            "value": value,
            "path": c.get("path") or "/",
            "domain": c.get("domain") or "game.noblehost.cc",
        }
        same_site = c.get("sameSite")
        if same_site in ("Lax", "Strict", "None"):
            ck["sameSite"] = same_site
        if same_site == "None":
            ck["secure"] = True
        elif c.get("secure"):
            ck["secure"] = True
        if c.get("httpOnly"):
            ck["httpOnly"] = True
        exp = c.get("expires") or c.get("expiry")
        if exp and float(exp) > 0:
            ck["expiry"] = int(float(exp))
        try:
            sb.driver.add_cookie(ck)
            ok += 1
        except Exception as e:
            log("⚠️ 注入 cookie %s 失败: %s" % (name, e))
    log("🍪 注入 cookie %d 个" % ok)
    return ok


def save_state(sb):
    try:
        try:
            cookies = sb.driver.get_cookies()
        except Exception:
            cdp = getattr(sb, "cdp", None) or getattr(sb.driver, "cdp", None)
            cookies = cdp.get_all_cookies() if hasattr(cdp, "get_all_cookies") else []
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"cookies": cookies}, f, ensure_ascii=False)
        log("💾 登录态已写入 %s (%d 个 cookie)" % (STATE_FILE, len(cookies)))
    except Exception as e:
        log("⚠️ 保存登录态失败: %s" % e)


def login(sb):
    log("🌐 打开登录页: %s/login" % BASE_URL)
    sb.uc_open_with_reconnect(BASE_URL + "/login", reconnect_time=6)
    if not wait_js(sb, JS_HAS_LOGIN, SHIELD_TIMEOUT, "登录页（整页盾）"):
        shot(sb, "login-page-not-loaded")
        log("❌ 登录页/整页盾未通过: %s" % sb.get_current_url())
        return False
    debug_shot(sb, "login-page")

    log("📧 填写账号")
    js_fill(sb, "#username", EMAIL)
    time.sleep(0.5)
    log("🔑 填写密码")
    js_fill(sb, PWD_SEL, PASSWORD)
    time.sleep(0.5)
    try:
        sb.click(".auth-remember-box", timeout=3)
        log("☑️ 已勾选记住我")
    except Exception:
        try:
            sb.execute_script("var e=document.querySelector('#remember_me'); if(e) e.click();")
        except Exception:
            pass
    time.sleep(1)

    if not solve_turnstile(sb, "#turnstile-login", "登录", 120):
        shot(sb, "login-turnstile-timeout")
        return False

    log("🖱️ 提交登录")
    try:
        sb.click("#loginBtn", timeout=10)
    except Exception:
        sb.press_keys(PWD_SEL, "\n")

    if wait_js(sb, JS_HAS_DASH, 90, "登录跳转"):
        debug_shot(sb, "after-login")
        return True

    url = sb.get_current_url()
    shot(sb, "login-failed")
    if "suspended" in (sb.get_page_source() or "").lower():
        log("❌ 账号被封禁 (suspended): %s" % url)
    else:
        log("❌ 登录失败: %s" % url)
    return False


# ---------- 续期 ----------


def get_servers(sb):
    try:
        raw = sb.execute_script(JS_SERVERS)
    except Exception as e:
        log("⚠️ 读取服务器列表失败: %s" % e)
        return []
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception as e:
            log("⚠️ 服务器列表 JSON 解析失败: %s | %r" % (e, raw[:200]))
            data = []
    if not data:
        try:
            log("🔎 诊断 url=%s title=%r cards=%r viewport=%r" % (
                sb.get_current_url(), sb.get_title(),
                sb.execute_script("return document.querySelectorAll('.server-card-full-bg[data-server-id]').length"),
                sb.execute_script("return [window.innerWidth, window.innerHeight, window.devicePixelRatio]"),
            ))
        except Exception as e:
            log("🔎 诊断失败: %s" % e)
    out = []
    for s in (data or []):
        s["sec"] = parse_countdown(s.get("rem"))
        out.append(s)
    return out


def find_server(sb, sid):
    for s in get_servers(sb):
        if s.get("id") == sid:
            return s
    return None


def renew_one(sb, sid):
    log("\n🔄 续期服务器 %s" % sid)
    sb.execute_script(JS_HOOK_FETCH)
    try:
        sb.execute_script("try { renewServer(arguments[0]); } catch(e) { window.__nh_err = String(e); }", sid)
    except Exception as e:
        log("⚠️ 调用 renewServer 异常: %s" % e)

    opened = False
    for _ in range(40):
        try:
            if sb.execute_script(JS_MODAL_OPEN):
                opened = True
                break
        except Exception:
            pass
        time.sleep(0.5)
    if not opened:
        shot(sb, "renew-modal-%s" % sid)
        raise RuntimeError("续期弹窗未打开")
    debug_shot(sb, "renew-modal-%s" % sid)

    tok = solve_turnstile(sb, "#turnstile-renew-server", "续期 %s" % sid, 150)
    if not tok:
        shot(sb, "renew-turnstile-timeout-%s" % sid)
        raise RuntimeError("续期 Turnstile 未取得 token")

    res = None
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            res = sb.execute_script("return window.__nh_renew;")
        except Exception:
            res = None
        if res:
            break
        time.sleep(0.5)
    if not res:
        shot(sb, "renew-no-response-%s" % sid)
        raise RuntimeError("未观察到续期请求结果（可能 Turnstile 未生效）")

    status = res.get("status")
    body = res.get("body")
    log("📡 续期接口返回: %s %s" % (status, str(body)[:300]))
    if isinstance(body, dict):
        if body.get("success") is False:
            shot(sb, "renew-rejected-%s" % sid)
            raise RuntimeError("续期被拒绝: %s" % (body.get("error") or body.get("message") or body))
    elif status and int(status) >= 400:
        shot(sb, "renew-http-%s-%s" % (status, sid))
        raise RuntimeError("续期接口 HTTP %s: %s" % (status, str(body)[:300]))
    return True


def main():
    log("#" * 30)
    log("   noblehost 自动续期")
    log("#" * 30)

    if not EMAIL or not PASSWORD:
        if not COOKIE.strip():
            log("❌ 缺少 EMAIL / PASSWORD（也没有 COOKIE），无法登录")
            return 1

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    proxy_str = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1081"
    sb_kwargs = {"uc": True, "headless": False}

    if IS_PROXY:
        log("🔗 挂载代理: %s" % proxy_str)
        sb_kwargs["proxy"] = proxy_str
    else:
        log("🌐 未使用代理，直连访问")

    ok = True
    lines = []
    with SB(**sb_kwargs) as sb:
        try:
            try:
                sb.driver.set_window_size(1900, 1000)
                log("🪟 窗口尺寸: %s" % sb.driver.get_window_size())
            except Exception as e:
                log("⚠️ 设置窗口尺寸失败: %s" % e)

            try:
                sb.uc_open_with_reconnect("https://api.ip.sb/ip", reconnect_time=3)
                log("📍 出口 IP: %s" % (sb.get_text("body") or "").strip())
            except Exception:
                pass

            sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=6)

            logged_in = False
            if COOKIE.strip() and load_cookies(sb):
                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=4)
                logged_in = wait_js(sb, JS_HAS_DASH, 40, "COOKIE 登录态")
                if not logged_in:
                    log("ℹ️ COOKIE 已失效，回退账号密码登录")

            if not logged_in:
                if not login(sb):
                    shot(sb, "login-failed-final")
                    tg_send("❌", "登录失败", ["🔗 %s" % BASE_URL])
                    return 1
            else:
                log("✅ 复用 COOKIE 登录态")
            save_state(sb)

            if not sb.execute_script(JS_HAS_DASH):
                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=6)
                if not wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "仪表盘"):
                    shot(sb, "no-dashboard")
                    tg_send("❌", "仪表盘加载失败", ["🔗 %s" % BASE_URL])
                    return 1
            dismiss_overlays(sb)
            debug_shot(sb, "dashboard")

            servers = get_servers(sb)
            if not servers:
                shot(sb, "no-server-cards")
                tg_send("❌", "未找到服务器", ["🔗 %s" % BASE_URL])
                return 1
            if SERVER_IDS:
                servers = [s for s in servers if s["id"] in SERVER_IDS]
                if not servers:
                    log("❌ SERVER_IDS 未匹配到任何服务器")
                    return 1

            todo = []
            for s in servers:
                sec = s["sec"]
                log("🖥️ %s %s 剩余 %s" % (s["id"], s.get("name") or "", s.get("rem") or "?"))
                if sec is None:
                    log("   ⚠️ 到期时间无法解析，按可续期处理")
                    todo.append(s)
                elif sec <= THRESHOLD_H * 3600:
                    todo.append(s)
                else:
                    log("   ⏭️ 未到续期阈值 %gh，跳过" % THRESHOLD_H)

            if not todo:
                log("ℹ️ 所有服务器都未到续期时间，本次不续期")
                return 0

            if DRY_RUN:
                for s in todo:
                    log("🧪 DRY_RUN 将续期: %s %s" % (s["id"], s.get("name") or ""))
                return 0

            for s in todo:
                sid = s["id"]
                old_sec = s["sec"]
                try:
                    renew_one(sb, sid)
                except Exception as e:
                    ok = False
                    shot(sb, "renew-fail-%s" % sid)
                    log("❌ %s 续期失败: %s" % (sid, e))
                    lines.append("❌ %s %s\n   %s" % (sid, s.get("name") or "", e))
                    continue

                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=4)
                if not wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "续期后仪表盘"):
                    ok = False
                    shot(sb, "after-renew-no-dashboard-%s" % sid)
                    lines.append("❌ %s %s\n   续期后仪表盘未加载" % (sid, s.get("name") or ""))
                    continue
                dismiss_overlays(sb)
                debug_shot(sb, "after-renew-%s" % sid)

                now = find_server(sb, sid)
                new_sec = now["sec"] if now else None
                delta = None if (old_sec is None or new_sec is None) else new_sec - old_sec
                if delta is not None and delta < 6 * 86400:
                    ok = False
                    shot(sb, "renew-not-effective-%s" % sid)
                    log("❌ %s 续期未生效（%s -> %s）" % (sid, fmt_rem(old_sec), fmt_rem(new_sec)))
                    lines.append("❌ %s %s\n   续期未生效: %s -> %s" % (sid, s.get("name") or "", fmt_rem(old_sec), fmt_rem(new_sec)))
                else:
                    log("✅ %s 续期成功（%s -> %s）" % (sid, fmt_rem(old_sec), fmt_rem(new_sec)))
                    lines.append("✅ %s %s\n   续期前: %s (%s)\n   续期后: %s (%s)" % (
                        sid, s.get("name") or "",
                        fmt_dt(old_sec), fmt_rem(old_sec),
                        fmt_dt(new_sec), fmt_rem(new_sec),
                    ))
        except Exception as e:
            ok = False
            shot(sb, "fatal")
            log("❌ 执行异常: %s" % e)
            traceback.print_exc()
            lines.append("❌ 异常: %s" % str(e)[:300])

    tg_send("✅" if ok else "❌", "续期成功" if ok else "续期失败", lines)
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        traceback.print_exc()
        tg_send("❌", "执行失败", ["<code>%s</code>" % str(e)[:300]])
        sys.exit(1)
