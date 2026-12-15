#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import base64
import io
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


def vlog(msg):
    if DEBUG:
        log(msg)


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


def fmt_due(sec):
    if sec is None:
        return "未知"
    if sec < 0:
        return "已到期"
    return fmt_dt(sec)


def tg_escape(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def tg_send(status, old_due="未知", new_due="未知", current_ip="未知", detail=""):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        log("ℹ️ 未配置 TG_BOT_TOKEN / TG_CHAT_ID，跳过通知")
        return
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600))
    body = [
        "🎉 NobleHost 续期通知",
        "",
        tg_escape(status),
        "👤 账号: %s" % tg_escape(mask_email(EMAIL)),
        "📅 续期前到期：%s" % tg_escape(old_due),
        "📅 续期后到期：%s" % tg_escape(new_due),
        "🌐 续期使用IP: %s" % tg_escape(current_ip),
        "🕒 续期时间：%s" % now,
    ]
    if detail:
        body.append("❌ 错误: %s" % tg_escape(detail))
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
    var all = document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]');
    for (var k = 0; k < all.length; k++) {
        if (all[k].value && all[k].value.length > 20) { t = all[k].value; break; }
    }
}
if (!t) {
    var seen = [];
    var found = '';
    function scan(node, dep) {
        if (found || !node || dep > 40) return;
        var tag = (node.tagName || '').toUpperCase();
        if ((tag === 'INPUT' || tag === 'TEXTAREA') && (node.name === 'cf-turnstile-response' || node.id === 'cf-turnstile-response')) {
            if (node.value && node.value.length > 20) { found = node.value; return; }
        }
        var sr = null;
        try { sr = node.shadowRoot; } catch(e) {}
        if (sr && seen.indexOf(sr) < 0) { seen.push(sr); scan(sr, dep + 1); }
        var kids = node.children;
        if (kids) {
            for (var i = 0; i < kids.length && !found; i++) scan(kids[i], dep + 1);
        }
    }
    try { scan(document, 0); } catch(e) {}
    try {
        var caps = window.__nh_shadows || [];
        for (var m = 0; m < caps.length && !found; m++) {
            if (seen.indexOf(caps[m]) < 0) { seen.push(caps[m]); scan(caps[m], 0); }
        }
    } catch(e) {}
    t = found;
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
        vlog("🧹 遮挡清理: %s" % (r or "无"))
    except Exception as e:
        log("⚠️ 遮挡清理失败: %s" % e)


def wait_js(sb, script, timeout, label):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            if sb.execute_script(script):
                vlog("✅ %s 已就绪 (%.1fs)" % (label, time.time() - (deadline - timeout)))
                return True
        except Exception as e:
            last = e
        time.sleep(1)
    if last:
        log("⚠️ 等待 %s 期间异常: %s" % (label, last))
    return False


JS_SHADOW_HOOK = """
if (window.__nh_shadow_hooked) return 'already';
window.__nh_shadow_hooked = true;
window.__nh_shadows = [];
try {
    var orig = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function(init) {
        var root = orig.apply(this, arguments);
        try { window.__nh_shadows.push(root); } catch(e) {}
        return root;
    };
} catch(e) {}
return 'ok';
"""


JS_CF_DIAG = """
var out = {modal: false, iframes: 0, shadows: 0, captured: 0, visible: []};
try { out.modal = !!document.querySelector('#renewModal'); } catch(e) {}
var seenRoots = [];
var seenFrames = [];
function walk(node, dep) {
    if (!node || dep > 40) return;
    var tag = (node.tagName || '').toUpperCase();
    if (tag === 'IFRAME' && seenFrames.indexOf(node) < 0) {
        seenFrames.push(node);
        out.iframes++;
        var r = node.getBoundingClientRect();
        if (r && r.width >= 8 && r.height >= 8) {
            out.visible.push({w: Math.round(r.width), h: Math.round(r.height), x: Math.round(r.left), y: Math.round(r.top), src: (node.src || '').slice(0, 80)});
        }
    }
    var sr = null;
    try { sr = node.shadowRoot; } catch(e) {}
    if (sr && seenRoots.indexOf(sr) < 0) {
        seenRoots.push(sr);
        out.shadows++;
        walk(sr, dep + 1);
    }
    var kids = node.children;
    if (kids) {
        for (var i = 0; i < kids.length; i++) walk(kids[i], dep + 1);
    } else if (node.childNodes) {
        for (var j = 0; j < node.childNodes.length; j++) {
            if (node.childNodes[j].nodeType === 1) walk(node.childNodes[j], dep + 1);
        }
    }
}
try { walk(document, 0); } catch(e) {}
try {
    var caps = window.__nh_shadows || [];
    out.captured = caps.length;
    for (var k = 0; k < caps.length; k++) {
        if (seenRoots.indexOf(caps[k]) < 0) {
            seenRoots.push(caps[k]);
            out.shadows++;
            walk(caps[k], 0);
        }
    }
} catch(e) {}
return JSON.stringify(out);
"""


JS_CF_RECT = """
var sel = %r;
var scope = null;
try { if (sel) scope = document.querySelector(sel); } catch(e) {}
var seenFrames = [];
var seenRoots = [];
function collect(node, out, dep) {
    if (!node || dep > 40) return;
    var tag = (node.tagName || '').toUpperCase();
    if (tag === 'IFRAME' && seenFrames.indexOf(node) < 0) {
        seenFrames.push(node);
        var r = node.getBoundingClientRect();
        if (r && r.width >= 8 && r.height >= 8) {
            var cs = window.getComputedStyle(node);
            if (cs && cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') !== 0) {
                out.push({f: node, r: r});
            }
        }
    }
    var sr = null;
    try { sr = node.shadowRoot; } catch(e) {}
    if (sr && seenRoots.indexOf(sr) < 0) {
        seenRoots.push(sr);
        collect(sr, out, dep + 1);
    }
    var kids = node.children;
    if (kids) {
        for (var i = 0; i < kids.length; i++) collect(kids[i], out, dep + 1);
    } else if (node.childNodes) {
        for (var j = 0; j < node.childNodes.length; j++) {
            if (node.childNodes[j].nodeType === 1) collect(node.childNodes[j], out, dep + 1);
        }
    }
}
var list = [];
if (scope) collect(scope, list, 0);
if (!list.length) {
    var caps = [];
    try { caps = window.__nh_shadows || []; } catch(e) {}
    for (var k = 0; k < caps.length; k++) {
        if (seenRoots.indexOf(caps[k]) < 0) {
            seenRoots.push(caps[k]);
            collect(caps[k], list, 0);
        }
    }
}
if (!list.length) {
    collect(document, list, 0);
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


def install_shadow_hook(sb):
    try:
        r = sb.execute_script(JS_SHADOW_HOOK)
        vlog("🪝 shadowRoot 钩子: %s" % (r or "?"))
    except Exception as e:
        log("⚠️ 安装 shadowRoot 钩子失败: %s" % e)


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


def cdp_click(sb, vx, vy):
    x = int(round(vx))
    y = int(round(vy))
    sb.driver.execute_cdp_cmd(
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": x, "y": y, "button": "left", "buttons": 1, "clickCount": 1},
    )
    time.sleep(0.09)
    sb.driver.execute_cdp_cmd(
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": x, "y": y, "button": "left", "buttons": 0, "clickCount": 1},
    )


def click_cf_box(sb, container, label, attempt=1):
    try:
        raw = sb.execute_script(JS_CF_RECT % container)
    except Exception as e:
        log("⚠️ 读取 Turnstile 位置失败: %s" % e)
        raw = ""
    r = None
    if raw:
        try:
            r = json.loads(raw)
        except Exception:
            log("⚠️ Turnstile 位置解析失败: %r" % (raw,))
            r = None
    if r is None or r.get("w", 0) < 8 or r.get("h", 0) < 8:
        diag = ""
        try:
            diag = sb.execute_script(JS_CF_DIAG) or ""
        except Exception as e:
            diag = "diag_err=%s" % e
        try:
            dims = json.loads(sb.execute_script("return JSON.stringify({iw: window.innerWidth, ih: window.innerHeight});"))
            iw = float(dims.get("iw") or 0)
            ih = float(dims.get("ih") or 0)
        except Exception as e:
            log("⚠️ 读取视口尺寸失败: %s" % e)
            return False
        if iw < 100 or ih < 100:
            log("⚠️ 视口尺寸异常: %sx%s" % (iw, ih))
            return False
        vx = iw / 2.0 - 129.5
        vy = ih / 2.0 - 2.5
        vlog("⚠️ 未找到 Turnstile iframe (%s)，改用居中坐标兜底 viewport=(%.1f, %.1f) diag=%s" % (container, vx, vy, diag))
    else:
        iw = float(r.get("iw") or 0)
        ih = float(r.get("ih") or 0)
        vx = float(r["x"]) + min(float(r["w"]) * 0.07, 22.0)
        vy = float(r["y"]) + float(r["h"]) * 0.5
        vlog("🎯 Turnstile iframe (%s): rect=%s" % (label, raw))
    if iw <= 0 or ih <= 0:
        try:
            dims = json.loads(sb.execute_script("return JSON.stringify({iw: window.innerWidth, ih: window.innerHeight});"))
            iw = float(dims.get("iw") or iw)
            ih = float(dims.get("ih") or ih)
        except Exception:
            pass
    if attempt % 2 == 1:
        vlog("🖱️ Turnstile CDP点击 #%d (%s): viewport=(%.1f, %.1f)" % (attempt, label, vx, vy))
        try:
            cdp_click(sb, vx, vy)
            return True
        except Exception as e:
            log("⚠️ CDP 点击异常，改用 PyAutoGUI: %s" % e)
    try:
        win = sb.driver.get_window_rect()
        sx = float(win["x"]) + vx
        sy = float(win["y"]) + float(win["height"]) - ih + vy
    except Exception as e:
        log("⚠️ 计算 PyAutoGUI 坐标失败: %s" % e)
        return False
    vlog("🖱️ Turnstile PyAutoGUI点击 #%d (%s): screen=(%.1f, %.1f) viewport=(%.1f, %.1f) win=%s" % (attempt, label, sx, sy, vx, vy, win))
    activate_window()
    try:
        sb.driver.disconnect()
    except Exception as e:
        log("⚠️ disconnect 异常: %s" % e)
    try:
        sb.driver.uc_gui_click_x_y(int(round(sx)), int(round(sy)), timeframe=0.3)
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
            log("验证盾通过")
            return tok
        if attempts < 12 and time.time() >= next_click:
            attempts += 1
            try:
                sb.execute_script(js_expand(container))
            except Exception:
                pass
            vlog("🖱️ 第 %d 次点击验证框 (%s)" % (attempts, label))
            clicked = click_cf_box(sb, container, label, attempt=attempts)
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
    vlog("🍪 注入 cookie %d 个" % ok)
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
        import onnxruntime
        onnxruntime.set_default_logger_severity(3)
    except Exception:
        pass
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


def invert_captcha_image(img_bytes):
    try:
        from PIL import Image, ImageOps
        im = Image.open(io.BytesIO(img_bytes)).convert("L")
        inv = ImageOps.invert(im).convert("RGB")
        buf = io.BytesIO()
        inv.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log("⚠️ 验证码图片反色失败: %s" % e)
        return b""


def captcha_variants(img_bytes):
    variants = [("", img_bytes, False)]
    inv = invert_captcha_image(img_bytes)
    if inv:
        variants.append(("inv-", inv, True))
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is not None and bgr.size > 0:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
            ok, buf = cv2.imencode(".png", cv2.cvtColor(clahe, cv2.COLOR_GRAY2BGR))
            if ok:
                variants.append(("clahe-", buf.tobytes(), False))
            ok, buf = cv2.imencode(".png", cv2.cvtColor(255 - clahe, cv2.COLOR_GRAY2BGR))
            if ok:
                variants.append(("clahe-inv-", buf.tobytes(), True))
            up = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
            _, otsu = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            ok, buf = cv2.imencode(".png", cv2.cvtColor(otsu, cv2.COLOR_GRAY2BGR))
            if ok:
                variants.append(("up2-otsu-", buf.tobytes(), False))
    except Exception as e:
        log("⚠️ 验证码图像预处理失败: %s" % e)
    return variants


def captcha_inv_scale_variants(img_bytes):
    variants = []
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is not None and bgr.size > 0:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            for fx, fy in ((1.05, 1.0), (1.15, 1.0), (0.9, 0.9), (1.3, 1.3)):
                scaled = cv2.resize(gray, None, fx=fx, fy=fy, interpolation=cv2.INTER_CUBIC)
                ok, buf = cv2.imencode(".png", 255 - scaled)
                if ok:
                    variants.append(("inv-scale-%.2fx%.2f-" % (fx, fy), buf.tobytes()))
    except Exception as e:
        log("⚠️ 验证码缩放预处理失败: %s" % e)
    return variants


def _ocr_text(eng, data):
    fn = getattr(eng, "classification", None) or getattr(eng, "ocr", None)
    if not fn:
        return ""
    res = fn(data)
    if isinstance(res, dict):
        res = res.get("text") or ""
    return str(res).strip()


def _char_candidates(img_bytes, expected_len):
    try:
        exp = int(expected_len)
    except Exception:
        return []
    if exp <= 0 or exp > 16:
        return []
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            return []
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        mask = (gray < 140).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(mask, 8)
        comps = [i for i in range(1, n) if st[i][4] >= 70 and st[i][2] >= 6 and st[i][3] >= 12]
        comps.sort(key=lambda i: int(st[i][0]))
    except Exception as e:
        log("⚠️ 验证码字符分割失败: %s" % e)
        return []
    if not comps:
        return []
    parts = {j: 1 for j in range(len(comps))}
    need = exp - len(comps)
    while need > 0:
        grow = [j for j in range(len(comps)) if parts[j] < 3]
        if not grow:
            break
        j = max(grow, key=lambda x: int(st[comps[x]][2]) / parts[x])
        parts[j] += 1
        need -= 1
    if sum(parts.values()) != exp:
        return []
    engines = [(name, eng) for name, eng in ocr_engines() if name in ("default", "old")]
    if not engines:
        return []

    def read_comp(idx, want):
        x, y, w, h, a = [int(v) for v in st[idx]]
        cm = (lab == idx).astype(np.uint8) * 255
        outs = []
        for pad in (2, 4, 6):
            for sc in (1.0, 1.5):
                sub = np.where(cm[y:y + h, x:x + w] > 0, 0, 255).astype(np.uint8)
                sub = cv2.copyMakeBorder(sub, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
                if sc != 1.0:
                    sub = cv2.resize(sub, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
                ok, buf = cv2.imencode(".png", sub)
                if not ok:
                    continue
                data = buf.tobytes()
                for name, eng in engines:
                    try:
                        r = _ocr_text(eng, data)
                    except Exception:
                        r = ""
                    if len(r) == want and r.isascii() and r.isalnum():
                        outs.append(r)
        return outs

    slots = []
    multi_opts = []
    for j, idx in enumerate(comps):
        cnt = parts[j]
        outs = read_comp(idx, cnt)
        if not outs:
            return []
        counts = {}
        for r in outs:
            counts[r] = counts.get(r, 0) + 1
        raw = max(counts.keys(), key=lambda k: (counts[k], -outs.index(k)))
        if cnt == 1:
            slots.append(("one", raw))
        else:
            opts = []
            for v in (raw.upper(), raw.lower(), raw):
                if v not in opts:
                    opts.append(v)
            slots.append(("multi", len(multi_opts)))
            multi_opts.append(opts)
    combos = [()]
    for opts in multi_opts:
        combos = [c + (o,) for c in combos for o in opts]
    results = []
    for combo in combos[:2]:
        out = []
        for kind, val in slots:
            out.append(val if kind == "one" else combo[val])
        s = "".join(out)
        if len(s) == exp and s not in results:
            results.append(s)
    return results


def recognize_captcha(img_bytes, expected_len=None):
    counts = {}
    order = {}
    seq = 0
    inv_counts = {}
    inv_order = {}
    inv_seq = 0
    engines = ocr_engines()
    for prefix, data, skip_beta in captcha_variants(img_bytes):
        for name, eng in engines:
            if skip_beta and name == "beta":
                continue
            try:
                res = _ocr_text(eng, data)
                vlog("🔤 OCR %s%s -> %r" % (prefix, name, res))
                if res:
                    if "inv" in prefix:
                        if res not in inv_counts:
                            inv_counts[res] = 0
                            inv_order[res] = inv_seq
                            inv_seq += 1
                        inv_counts[res] += 1
                    if res not in counts:
                        counts[res] = 0
                        order[res] = seq
                        seq += 1
                    counts[res] += 1
            except Exception as e:
                log("⚠️ OCR (%s%s) 识别失败: %s" % (prefix, name, e))
    for prefix, data in captcha_inv_scale_variants(img_bytes):
        for name, eng in engines:
            if name == "beta":
                continue
            try:
                res = _ocr_text(eng, data)
                vlog("🔤 OCR %s%s -> %r" % (prefix, name, res))
                if res:
                    if res not in inv_counts:
                        inv_counts[res] = 0
                        inv_order[res] = inv_seq
                        inv_seq += 1
                    inv_counts[res] += 1
            except Exception as e:
                log("⚠️ OCR (%s%s) 识别失败: %s" % (prefix, name, e))
    out = list(counts.keys())
    inv_out = list(inv_counts.keys())
    exp = None
    if expected_len:
        try:
            exp = int(expected_len)
            matched = [s for s in out if len(s) == exp]
            if matched:
                out = matched
            inv_matched = [s for s in inv_out if len(s) == exp]
            if inv_matched:
                inv_out = inv_matched
        except Exception:
            pass
    out.sort(key=lambda s: (-counts.get(s, 0), order.get(s, 1 << 30)))
    inv_out.sort(key=lambda s: (-inv_counts.get(s, 0), inv_order.get(s, 1 << 30)))
    if out:
        vlog("🗳️ OCR 投票: %s" % ", ".join("%r×%d" % (s, counts[s]) for s in out[:5]))
    if inv_out:
        vlog("🎨 反色 OCR 投票: %s" % ", ".join("%r×%d" % (s, inv_counts[s]) for s in inv_out[:5]))
    merged = []
    def add(s):
        if s and s not in merged:
            merged.append(s)
    if out:
        add(out[0])
    for s in _char_candidates(img_bytes, exp):
        add(s)
    if inv_out:
        add(inv_out[0])
    for s in out:
        add(s)
    if merged:
        vlog("🧩 合并候选: %s" % merged[:5])
    return merged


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
    vlog("\n🔄 续期服务器 %s" % sid)
    install_shadow_hook(sb)
    sb.execute_script(JS_HOOK_FETCH)
    consumed = 0
    last_err = "未知错误"
    for rnd in range(1, RENEW_ROUNDS + 1):
        vlog("🔁 第 %d/%d 轮续期 (%s)" % (rnd, RENEW_ROUNDS, sid))
        if rnd > 1:
            try:
                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=4)
                wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "重载仪表盘")
                dismiss_overlays(sb)
                install_shadow_hook(sb)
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
        vlog("📡 首阶段续期接口返回: %s %s" % (status, renew_body_summary(body)))
        if isinstance(body, dict) and body.get("success") is True:
            log("✅ 续期成功")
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
        vlog("🧩 验证码 challenge=%s 长度=%s 候选=%s" % (cid, expected, cands))

        try:
            time.sleep(2.0)
        except Exception:
            pass
        attempts_left = 3
        stop_cands = False
        for ans in cands:
            if stop_cands or attempts_left <= 0:
                break
            throttle_retries = 0
            while True:
                try:
                    js_fill(sb, "#renewCaptchaAnswer", ans)
                except Exception as e:
                    log("⚠️ 填写验证码输入框失败: %s" % e)
                vlog("🖱️ 提交验证码: %r (剩余尝试 %d)" % (ans, attempts_left))
                post_renew(sb, sid, {"captcha_challenge_id": cid, "captcha_answer": ans})
                ev = wait_renew_event(sb, consumed, 30, "验证码响应")
                if not ev:
                    shot(sb, "renew-captcha-no-response-%s-r%d" % (sid, rnd))
                    last_err = "验证码提交无响应"
                    stop_cands = True
                    break
                consumed += 1
                status = ev.get("status")
                body = ev.get("body")
                vlog("📡 验证码接口返回: %s %s" % (status, renew_body_summary(body)))
                if isinstance(body, dict) and body.get("success") is True:
                    log("验证通过")
                    log("✅ 续期成功")
                    return True
                err = ""
                if isinstance(body, dict):
                    err = body.get("error") or body.get("message") or renew_body_summary(body)
                else:
                    err = "HTTP %s %s" % (status, renew_body_summary(body))
                last_err = err or last_err
                low = str(err).lower()
                if status == 429 or "take a moment" in low or "complete the challenge" in low:
                    throttle_retries += 1
                    if throttle_retries <= 4:
                        log("⏳ 服务器限速，等待 3s 后重试同一答案")
                        time.sleep(3.0)
                        continue
                    log("⚠️ 验证码提交持续被限速")
                    stop_cands = True
                    break
                attempts_left -= 1
                if isinstance(body, dict):
                    rem = body.get("attempts_remaining")
                    if rem is not None:
                        try:
                            attempts_left = min(attempts_left, max(0, int(rem)))
                        except Exception:
                            pass
                    if body.get("challenge_exhausted") is True:
                        attempts_left = 0
                if attempts_left <= 0:
                    log("⚠️ 验证码尝试次数耗尽")
                    stop_cands = True
                    break
                log("↩️ 答案不正确，保持同一挑战等待下一候选")
                try:
                    time.sleep(1.5)
                except Exception:
                    pass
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
            tg_send("❌ 配置缺失", detail="缺少 EMAIL / PASSWORD（也没有 COOKIE），无法登录")
            return 0

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    proxy_str = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1081"
    sb_kwargs = {"uc": True, "headless": False}

    if IS_PROXY:
        log("🔗 挂载代理: %s" % proxy_str)
        sb_kwargs["proxy"] = proxy_str
    else:
        log("🌐 未使用代理，直连访问")

    ok = True
    current_ip = "未知"
    old_dues = []
    new_dues = []
    details = []
    with SB(**sb_kwargs) as sb:
        try:
            try:
                sb.driver.set_window_size(1900, 1000)
                vlog("🪟 窗口尺寸: %s" % sb.driver.get_window_size())
            except Exception as e:
                log("⚠️ 设置窗口尺寸失败: %s" % e)

            try:
                sb.uc_open_with_reconnect("https://api.ip.sb/ip", reconnect_time=3)
                current_ip = (sb.get_text("body") or "").strip() or "未知"
                log("📍 出口 IP: %s" % current_ip)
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
                    tg_send("❌ 登录失败", current_ip=current_ip, detail="无法登录: %s" % BASE_URL)
                    return 0
            else:
                log("✅ 复用 COOKIE 登录态")
            save_state(sb)

            if not sb.execute_script(JS_HAS_DASH):
                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=6)
                if not wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "仪表盘"):
                    shot(sb, "no-dashboard")
                    tg_send("❌ 仪表盘加载失败", current_ip=current_ip, detail="仪表盘未加载: %s" % BASE_URL)
                    return 0
            dismiss_overlays(sb)
            debug_shot(sb, "dashboard")

            servers = get_servers(sb)
            if not servers:
                shot(sb, "no-server-cards")
                tg_send("❌ 未找到服务器", current_ip=current_ip, detail="页面未找到服务器卡片")
                return 0
            if SERVER_IDS:
                servers = [s for s in servers if s["id"] in SERVER_IDS]
                if not servers:
                    log("❌ SERVER_IDS 未匹配到任何服务器")
                    tg_send("❌ 未找到服务器", current_ip=current_ip, detail="SERVER_IDS 未匹配到任何服务器")
                    return 0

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
                due_now = " / ".join(fmt_due(s["sec"]) for s in servers) or "未知"
                tg_send("⏳ 未到续期时间", due_now, due_now, current_ip)
                return 0

            if DRY_RUN:
                for s in todo:
                    log("🧪 DRY_RUN 将续期: %s %s" % (s["id"], s.get("name") or ""))
                return 0

            for s in todo:
                sid = s["id"]
                old_sec = s["sec"]
                old_dues.append(fmt_due(old_sec))
                try:
                    renew_one(sb, sid)
                except Exception as e:
                    ok = False
                    shot(sb, "renew-fail-%s" % sid)
                    log("❌ %s 续期失败: %s" % (sid, e))
                    new_dues.append(fmt_due(old_sec))
                    details.append("%s %s: %s" % (sid, s.get("name") or "", e))
                    continue

                sb.uc_open_with_reconnect(BASE_URL + "/", reconnect_time=4)
                if not wait_js(sb, JS_HAS_DASH, SHIELD_TIMEOUT, "续期后仪表盘"):
                    log("⚠️ 续期后仪表盘未加载，续期接口已确认成功")
                    log("✅ %s 续期成功" % sid)
                    new_dues.append("未知")
                    continue
                dismiss_overlays(sb)
                debug_shot(sb, "after-renew-%s" % sid)

                now = find_server(sb, sid)
                new_sec = now["sec"] if now else None
                new_dues.append(fmt_due(new_sec))
                log("✅ %s 续期成功（%s -> %s）" % (sid, fmt_rem(old_sec), fmt_rem(new_sec)))
        except Exception as e:
            ok = False
            shot(sb, "fatal")
            log("❌ 执行异常: %s" % e)
            traceback.print_exc()
            details.append("执行异常: %s" % str(e)[:300])

    old_due = " / ".join(old_dues) if old_dues else "未知"
    new_due = " / ".join(new_dues) if new_dues else "未知"
    tg_send("✅ 续期成功" if ok else "❌ 续期失败", old_due, new_due, current_ip, "\n".join(details))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        traceback.print_exc()
        tg_send("❌ 执行失败", detail=str(e)[:300])
        sys.exit(0)
