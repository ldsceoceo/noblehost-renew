#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import base64
import json
import os
import re
import subprocess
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
RENEW_ROUNDS = 3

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
    window.__nh_renew_q = [];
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
                        window.__nh_renew_q.push({status: r.status, body: b, url: url});
                    }).catch(function(){
                        window.__nh_renew = {status: r.status, body: null};
                        window.__nh_renew_q.push({status: r.status, body: null, url: url});
                    });
                }).catch(function(e){
                    window.__nh_renew = {status: 0, body: String(e)};
                    window.__nh_renew_q.push({status: 0, body: String(e), url: url});
                });
            }
        } catch(e) {}
        return p;
    };
    return 'ok';
})()
"""

JS_GET_RENEWS = "return JSON.stringify(window.__nh_renew_q || []);"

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
var c = null;
try { c = sel ? document.querySelector(sel) : null; } catch(e) {}
var t = '';
try {
    if (window.turnstile && window.turnstile.getResponse) {
        var r = window.turnstile.getResponse();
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
""" % (container,)


def js_expand(container):
    return """
(function(){
    var sel = %r;
    var root = null;
    try { root = sel ? document.querySelector(sel) : null; } catch(e) {}
    if (!root) root = document;
    var fs = [];
    if (root.tagName === 'IFRAME') fs = [root];
    else if (root.querySelectorAll) fs = Array.prototype.slice.call(root.querySelectorAll('iframe'));
    var n = 0;
    fs.forEach(function(f){
        var r = f.getBoundingClientRect();
        if (!r || r.width < 8 || r.height < 8) return;
        var el = f.parentElement;
        for (var i = 0; i < 6 && el && el !== root.parentElement; i++) {
            var s = window.getComputedStyle(el);
            if (s.overflow === 'hidden' || s.overflowX === 'hidden' || s.overflowY === 'hidden')
                el.style.overflow = 'visible';
            el = el.parentElement;
        }
        f.style.width = '300px';
        f.style.height = '65px';
        f.style.minWidth = '300px';
        f.style.visibility = 'visible';
        f.style.opacity = '1';
        n++;
    });
    return 'done:' + n;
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
var sel = %r;
var scope = null;
try { if (sel) scope = document.querySelector(sel); } catch(e) {}
function nhIframes(root) {
    var out = [];
    if (!root) return out;
    var fs = [];
    if (root.tagName === 'IFRAME') fs = [root];
    else if (root.querySelectorAll) fs = Array.prototype.slice.call(root.querySelectorAll('iframe'));
    for (var i = 0; i < fs.length; i++) {
        var f = fs[i];
        var r = f.getBoundingClientRect();
        if (!r || r.width < 8 || r.height < 8) continue;
        var cs = window.getComputedStyle(f);
        if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') === 0) continue;
        out.push({f: f, r: r});
    }
    return out;
}
var list = nhIframes(scope);
if (!list.length) {
    var modal = document.querySelector('#renewModal');
    if (modal && modal !== scope) list = nhIframes(modal);
}
if (!list.length) {
    list = nhIframes(document);
    var cf = list.filter(function(x){
        var s = (x.f.src || '') + ' ' + (x.f.name || '') + ' ' + (x.f.id || '');
        try {
            var p = x.f.closest('[class*="turnstile"],[id*="turnstile"],[data-sitekey]');
            if (p) s += ' ' + (p.className || '') + ' ' + (p.id || '');
        } catch(e) {}
        return /challenge|turnstile|cf-/i.test(s);
    });
    if (cf.length) list = cf;
}
if (!list.length) return '';
var vw = window.innerWidth, vh = window.innerHeight;
list.sort(function(a, b){
    var va = (a.r.top < vh && a.r.bottom > 0 && a.r.left < vw && a.r.right > 0) ? 1 : 0;
    var vb = (b.r.top < vh && b.r.bottom > 0 && b.r.left < vw && b.r.right > 0) ? 1 : 0;
    if (va !== vb) return vb - va;
    return (b.r.width * b.r.height) - (a.r.width * a.r.height);
});
var best = list[0];
var r = best.r;
return JSON.stringify({x:r.left,y:r.top,w:r.width,h:r.height,iw:window.innerWidth,ih:window.innerHeight,dpr:window.devicePixelRatio||1,src:(best.f.src||'').slice(0,120),n:list.length});
"""


def activate_window():
    if not sys.platform.startswith("linux"):
        return False
    try:
        for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
            r = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", cls],
                capture_output=True, text=True, timeout=3,
            )
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(
                    ["xdotool", "windowactivate", "--sync", wids[0]],
                    timeout=3, stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                return True
        subprocess.run(
            ["xdotool", "getactivewindow", "windowactivate"],
            timeout=3, stderr=subprocess.DEVNULL,
        )
        time.sleep(0.2)
        return True
    except Exception as e:
        log("⚠️ 激活窗口失败: %s" % e)
        return False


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
    activate_window()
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
    next_click = start + 12
    while time.time() < deadline:
        try:
            tok = sb.execute_script(js_token(container)) or ""
        except Exception:
            tok = ""
        if tok:
            log("✅ %s Turnstile 已通过 (token %d 字符)" % (label, len(tok)))
            return tok
        if attempts < 12 and time.time() >= next_click:
            attempts += 1
            try:
                sb.execute_script(js_expand(container))
            except Exception:
                pass
            log("🖱️ 第 %d 次点击验证框 (%s)" % (attempts, label))
            clicked = click_cf_box(sb, container, label)
            if not clicked:
                try:
                    sb.uc_gui_click_captcha()
                except Exception as e:
                    log("⚠️ uc_gui_click_captcha 异常: %s" % e)
            next_click = time.time() + (8 if clicked else 3)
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


_OCR_ENGINES = None


def ocr_engines():
    global _OCR_ENGINES
    if _OCR_ENGINES is not None:
        return _OCR_ENGINES
    engines = []
    try:
        import ddddocr
    except Exception as e:
        log("⚠️ 导入 ddddocr 失败: %s" % e)
        _OCR_ENGINES = engines
        return engines
    for name, kw in (("beta", {"beta": True}), ("default", {}), ("old", {"old": True})):
        try:
            engines.append((name, ddddocr.DdddOcr(show_ad=False, **kw)))
        except Exception as e:
            log("⚠️ 初始化 OCR (%s) 失败: %s" % (name, e))
    _OCR_ENGINES = engines
    return engines


def decode_captcha_image(data):
    if not data:
        return b""
    if isinstance(data, bytes):
        return data
    s = str(data).strip()
    if s.lower().startswith("data:") and "," in s:
        s = s.split(",", 1)[1]
    s = re.sub(r"\s+", "", s)
    return base64.b64decode(s)


def recognize_captcha(img_bytes, expected_len=None):
    out = []
    for name, eng in ocr_engines():
        try:
            fn = getattr(eng, "classification", None) or getattr(eng, "ocr", None)
            if not fn:
                continue
            res = fn(img_bytes)
            if isinstance(res, dict):
                res = res.get("text") or ""
            res = str(res).strip()
            log("🔤 OCR %s -> %r" % (name, res))
            if res and res not in out:
                out.append(res)
        except Exception as e:
            log("⚠️ OCR (%s) 识别失败: %s" % (name, e))
    if expected_len:
        try:
            exp = int(expected_len)
            matched = [s for s in out if len(s) == exp]
            if matched:
                out = matched
        except Exception:
            pass
    return out


def renew_body_summary(body):
    if isinstance(body, dict):
        b = dict(body)
        cap = b.get("captcha")
        if isinstance(cap, dict):
            c = dict(cap)
            img = c.get("image")
            if isinstance(img, str):
                c["image"] = "<data:%d chars>" % len(img)
            b["captcha"] = c
        try:
            return json.dumps(b, ensure_ascii=False)[:400]
        except Exception:
            pass
    return str(body)[:300]


def get_renew_events(sb):
    try:
        raw = sb.execute_script(JS_GET_RENEWS)
    except Exception:
        return []
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            return []
    else:
        data = raw
    return data if isinstance(data, list) else []


def wait_renew_event(sb, start_count, timeout, label):
    deadline = time.time() + timeout
    while time.time() < deadline:
        evs = get_renew_events(sb)
        if len(evs) > start_count:
            return evs[start_count]
        time.sleep(0.5)
    return None


def post_renew(sb, sid, payload):
    script = """
(function(){
    try {
        fetch('/api/server/' + %s + '/renew', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(%s)
        }).catch(function(e){ window.__nh_post_err = String(e); });
        return 'sent';
    } catch(e) { window.__nh_post_err = String(e); return 'err'; }
})()
""" % (json.dumps(sid), json.dumps(payload))
    try:
        sb.execute_script(script)
    except Exception as e:
        log("⚠️ 主动提交续期请求异常: %s" % e)


def renew_one(sb, sid):
    log("\n🔄 续期服务器 %s" % sid)
    sb.execute_script(JS_HOOK_FETCH)
    consumed = 0
    last_err = "未知错误"
    for rnd in range(1, RENEW_ROUNDS + 1):
        log("🔁 第 %d/%d 轮续期 (%s)" % (rnd, RENEW_ROUNDS, sid))
        if rnd > 1:
            try:
                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=4)
                wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "重载仪表盘")
                dismiss_overlays(sb)
                sb.execute_script(JS_HOOK_FETCH)
                consumed = 0
            except Exception as e:
                log("⚠️ 重载仪表盘失败: %s" % e)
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
            shot(sb, "renew-modal-%s-r%d" % (sid, rnd))
            last_err = "续期弹窗未打开"
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)
        debug_shot(sb, "renew-modal-%s-r%d" % (sid, rnd))

        tok = solve_turnstile(sb, "#renewModal", "续期 %s" % sid, 150)
        if not tok:
            shot(sb, "renew-turnstile-timeout-%s-r%d" % (sid, rnd))
            last_err = "续期 Turnstile 未取得 token"
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)

        ev = wait_renew_event(sb, consumed, 30, "首阶段续期响应")
        if not ev:
            log("⚠️ 未观察到自动提交的续期请求，主动提交 Turnstile 结果")
            post_renew(sb, sid, {"cf-turnstile-response": tok})
            ev = wait_renew_event(sb, consumed, 30, "首阶段续期响应(主动)")
        if not ev:
            shot(sb, "renew-no-response-%s-r%d" % (sid, rnd))
            last_err = "未观察到首阶段续期请求结果（可能 Turnstile 未生效）"
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)
        consumed += 1
        status = ev.get("status")
        body = ev.get("body")
        log("📡 首阶段续期接口返回: %s %s" % (status, renew_body_summary(body)))
        if isinstance(body, dict) and body.get("success") is True:
            log("✅ 续期成功: %s" % (body.get("message") or "ok"))
            return True

        cap = body.get("captcha") if isinstance(body, dict) else None
        if not isinstance(cap, dict) or not cap.get("id") or not cap.get("image"):
            shot(sb, "renew-rejected-%s-r%d" % (sid, rnd))
            last_err = "首阶段响应异常: HTTP %s %s" % (status, renew_body_summary(body))
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)

        cid = str(cap.get("id"))
        expected = cap.get("length")
        try:
            img_bytes = decode_captcha_image(cap.get("image"))
        except Exception as e:
            log("⚠️ 验证码图片解码失败: %s" % e)
            img_bytes = b""
        if not img_bytes:
            shot(sb, "renew-captcha-decode-%s-r%d" % (sid, rnd))
            last_err = "验证码图片解码失败"
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)

        cands = recognize_captcha(img_bytes, expected)
        if not cands:
            shot(sb, "renew-captcha-ocr-empty-%s-r%d" % (sid, rnd))
            last_err = "验证码 OCR 无结果"
            if rnd < RENEW_ROUNDS:
                continue
            raise RuntimeError(last_err)
        log("🧩 验证码 challenge=%s 长度=%s 候选=%s" % (cid, expected, cands))

        for idx, ans in enumerate(cands[:3], 1):
            try:
                js_fill(sb, "#renewCaptchaAnswer", ans)
            except Exception as e:
                log("⚠️ 填写验证码输入框失败: %s" % e)
            log("🖱️ 提交验证码 %d/%d: %r" % (idx, min(len(cands), 3), ans))
            post_renew(sb, sid, {"captcha_challenge_id": cid, "captcha_answer": ans})
            ev = wait_renew_event(sb, consumed, 30, "验证码响应")
            if not ev:
                shot(sb, "renew-captcha-no-response-%s-r%d" % (sid, rnd))
                last_err = "验证码提交无响应"
                break
            consumed += 1
            status = ev.get("status")
            body = ev.get("body")
            log("📡 验证码接口返回: %s %s" % (status, renew_body_summary(body)))
            if isinstance(body, dict) and body.get("success") is True:
                log("✅ 续期成功: %s" % (body.get("message") or "ok"))
                return True
            if isinstance(body, dict):
                last_err = body.get("error") or body.get("message") or renew_body_summary(body)
                if body.get("challenge_exhausted"):
                    log("⚠️ 验证码尝试次数耗尽")
                    break
                rem = body.get("attempts_remaining")
                if rem is not None:
                    try:
                        if int(rem) <= 0:
                            break
                    except Exception:
                        pass
            else:
                last_err = "HTTP %s %s" % (status, renew_body_summary(body))
                break
        shot(sb, "renew-captcha-failed-%s-r%d" % (sid, rnd))
        log("⚠️ 第 %d 轮未成功: %s" % (rnd, last_err))
    raise RuntimeError("续期失败（%d 轮）: %s" % (RENEW_ROUNDS, last_err))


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
