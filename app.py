#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, random, json, requests, subprocess, ctypes
from seleniumbase import SB

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱必填，登录和通知使用
PASSWORD      = os.environ.get("PASSWORD") or ""        # 主用密码登录方式,失败时才使用,必须填写
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token

BASE_URL = "https://bot-hosting.net"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

# 发送tg通知
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

# 通知格式
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****'

    lines = [
        "🇫🇮 Bot-hosting 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            cdp = getattr(sb, "cdp", None)
            if cdp is not None and hasattr(cdp, "evaluate"):
                result = cdp.evaluate("(function(){ " + script + " })()")
                return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
        return default

# Turnstile 渲染钩子：在页面加载后、组件渲染前注入，记录成功/错误码
# 600* / 300* = Cloudflare 通用挑战失败（判定为机器人环境，通常是出口 IP 不干净）
TS_HOOK_JS = """
window.__ts = window.__ts || {ok: 0, err: '', renders: 0};
(function hook(){
  if (window.turnstile && typeof window.turnstile.render === 'function') {
    if (window.turnstile.__hooked) return;
    window.turnstile.__hooked = true;
    var orig = window.turnstile.render;
    window.turnstile.render = function(el, opts){
      window.__ts.renders++;
      try {
        opts = opts || {};
        var eo = opts['error-callback'];
        opts['error-callback'] = function(c){ window.__ts.err = String(c); if (eo) eo(c); };
        var cb = opts.callback;
        opts.callback = function(t){ window.__ts.ok++; window.__ts.err = ''; if (cb) cb(t); };
        var ex = opts['expired-callback'];
        opts['expired-callback'] = function(){ window.__ts.err = 'expired'; if (ex) ex(); };
      } catch(e) {}
      return orig.call(this, el, opts);
    };
  } else { setTimeout(hook, 20); }
})();
return 'ok';
"""

TS_STATE_JS = """
var tk = '';
try { if (window.turnstile && window.turnstile.getResponse) { tk = window.turnstile.getResponse() || ''; } } catch(e) {}
if (!tk) { var el = document.querySelector('input[name="cf-turnstile-response"]'); tk = el ? (el.value || '') : ''; }
var st = window.__ts || {};
return JSON.stringify({
  token: tk,
  err: st.err || '',
  ok: st.ok || 0,
  renders: st.renders || 0,
  has_input: !!document.querySelector('input[name="cf-turnstile-response"]')
});
"""

# 组件是否存在（注意：新版 Turnstile 的 iframe 在 closed shadow root 里，
# 顶层 document.querySelectorAll('iframe') 永远是 0，所以用隐藏域判断）
TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

# 计算 Turnstile 组件的点击坐标（视口坐标系）
# 页面上组件结构：<div style="display:flex;min-height:65px;justify-content:center">
#                     <div><div></div><input type="hidden" name="cf-turnstile-response"></div>
#                   </div>
# 可见的 checkbox 在隐藏域父容器的左侧约 30px、垂直居中位置
TS_COORDS_JS = """
function findWidget(root) {
    var els = root.querySelectorAll(
        'iframe[src*="challenges.cloudflare.com"], .cf-turnstile, [id*="cf-chl"]');
    for (var i = 0; i < els.length; i++) {
        var r = els[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return els[i];
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = boxFromTokenInput() || findWidget(document);
if (!hit) return null;
var hr = hit.getBoundingClientRect();
return {cx: Math.round(hr.x + 30), cy: Math.round(hr.y + hr.height / 2)};
"""

def diag_turnstile_dom(sb, errors=None):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        var inp = document.querySelector('input[name="cf-turnstile-response"]');
        out.push('turnstile input: ' + (inp ? 'present, value_len=' + (inp.value || '').length : 'missing'));
        if (inp && inp.parentElement) {
            var r = inp.parentElement.getBoundingClientRect();
            out.push('widget box: x=' + Math.round(r.x) + ' y=' + Math.round(r.y) + ' w=' + Math.round(r.width) + ' h=' + Math.round(r.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        var st = window.__ts || {};
        out.push('turnstile state: renders=' + (st.renders || 0) + ' ok=' + (st.ok || 0) + ' err=' + (st.err || '(none)'));
        var res = performance.getEntriesByType('resource').map(function(r){return r.name;}).filter(function(n){return n.indexOf('cloudflare')>=0 || n.indexOf('turnstile')>=0;});
        out.push('cloudflare resources: ' + (res.length ? res.slice(0,4).join(' | ') : '(none)'));
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

def install_ts_hook(sb):
    try:
        js(sb, TS_HOOK_JS, "ok")
    except Exception:
        pass

def ts_state(sb):
    raw = js(sb, TS_STATE_JS, "")
    try:
        return json.loads(raw) if isinstance(raw, str) and raw else {}
    except Exception:
        return {}

def turnstile_token(sb) -> str:
    tok = ts_state(sb).get("token") or ""
    return tok if isinstance(tok, str) else ""

# 等 Turnstile 组件出现
def wait_turnstile_present(sb, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(0.8)
    return False

# ---------- 真实鼠标点击（X11 / Windows） ----------
def _sh(*args, timeout=5):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None

def _activate_window():
    if os.name == "nt":
        return
    for cls in ["Chromium-browser", "Google-chrome", "google-chrome", "chromium", "chrome"]:
        r = _sh("xdotool", "search", "--onlyvisible", "--class", cls)
        if r and r.stdout.strip():
            wid = r.stdout.strip().splitlines()[0].strip()
            _sh("xdotool", "windowfocus", "--sync", wid)
            _sh("xdotool", "windowraise", wid)
            time.sleep(0.2)
            return

def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return
    _activate_window()
    # 分几步移动鼠标，避免坐标瞬移
    try:
        r = _sh("xdotool", "getmouselocation", "--shell")
        sx = sy = None
        if r and r.returncode == 0:
            vals = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
            sx, sy = int(vals.get("X", x)), int(vals.get("Y", y))
        if sx is None:
            _sh("xdotool", "mousemove", "--sync", str(x), str(y))
        else:
            steps = 5
            for i in range(1, steps + 1):
                t = i / steps
                mx = int(sx + (x - sx) * t + random.uniform(-4, 4))
                my = int(sy + (y - sy) * t + random.uniform(-4, 4))
                _sh("xdotool", "mousemove", str(mx), str(my), timeout=2)
                time.sleep(random.uniform(0.05, 0.12))
        time.sleep(0.25)
        _sh("xdotool", "click", "1", timeout=2)
    except Exception:
        _sh("xdotool", "mousemove", str(x), str(y))
        _sh("xdotool", "click", "1")

def _screen_point(sb, cx, cy):
    wi = js(sb, "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
                " window.outerHeight + '|' + window.innerHeight;", "")
    parts = str(wi).split("|")
    sx, sy = int(parts[0] or 0), int(parts[1] or 0)
    bar = int(parts[2] or 800) - int(parts[3] or 768)
    return int(cx) + sx, int(cy) + sy + bar

def _cdp_click(sb, cx, cy) -> bool:
    """CDP 可信鼠标点击（不依赖窗口焦点，作为 xdotool 的兜底）"""
    try:
        sb.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": float(cx), "y": float(cy)})
        time.sleep(0.05)
        for typ in ("mousePressed", "mouseReleased"):
            sb.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                "type": typ, "x": float(cx), "y": float(cy),
                "button": "left", "buttons": 1, "clickCount": 1})
            time.sleep(0.06)
        return True
    except Exception as e:
        print(f"⚠️ CDP 点击失败: {type(e).__name__}: {str(e)[:100]}")
        return False

def click_turnstile(sb) -> bool:
    coords = None
    errors = []
    deadline = time.time() + 8
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(0.8)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    cx, cy = int(coords["cx"]), int(coords["cy"])
    # 真实鼠标点击（xdotool + windowfocus）。实测在 home IPv6 出口下，xdotool 真实点击
    # 能拿到 token；CDP 合成点击常常无效，且挑战期间 disconnect 会让点击丢失，所以不要断开 driver。
    try:
        ax, ay = _screen_point(sb, cx, cy)
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        time.sleep(2.0)
    except Exception as e:
        print(f"⚠️ 底层点击失败: {type(e).__name__}: {str(e)[:100]}")
        return False
    return True

def solve_turnstile(sb, timeout=45, tag="Turnstile", first_wait=3, max_clicks=4) -> bool:
    if turnstile_token(sb):
        return True

    install_ts_hook(sb)
    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    while time.time() < deadline:
        st = ts_state(sb)
        if st.get("token"):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        err = str(st.get("err") or "")
        if err and err != "expired":
            print(f"❌ {tag} 被 Cloudflare 拒绝: 错误码 {err}")
            if err.startswith(("600", "300")):
                print("   ↳ 600*/300* = 通用挑战失败(判定机器人/环境失败)，通常是出口 IP 不干净，需换住宅 IP 或家宽；重试无用。")
            return False
        if time.time() >= next_click:
            if clicks >= max_clicks:
                print(f"⚠️ {tag} 已点击 {clicks} 次仍未通过，提前结束等待")
                break
            clicks += 1
            print(f"🖱️ 第 {clicks} 次处理 {tag} 验证框...")
            click_turnstile(sb)
            next_click = time.time() + 9 + random.uniform(0, 2)
        time.sleep(1.5)
    ok = bool(turnstile_token(sb))
    if ok:
        print(f"✅ {tag}已通过(已获取 token)")
    else:
        print(f"❌ {tag}未通过(超时 {timeout}s，无 token)")
        diag_turnstile_dom(sb)
    return ok

def handle_turnstile(sb, timeout=45) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=timeout, tag="Turnstile")

# 获取当前出口ip / 归属信息
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

def get_ip_info(proxy_server: str = "") -> str:
    proxies = {"http": proxy_server, "https": proxy_server} if proxy_server else None
    try:
        r = requests.get("https://ipinfo.io/json", proxies=proxies, timeout=15)
        j = r.json()
        return f"{j.get('ip', '?')} | {j.get('city', '')},{j.get('country', '')} | {j.get('org', '')}"
    except Exception as e:
        return f"(ipinfo 获取失败: {type(e).__name__}: {e})"

def warn_if_datacenter(ipinfo: str):
    low = (ipinfo or "").lower()
    if "cloudflare" in low:
        print("ℹ️ 当前出口是 Cloudflare WARP（AS13335），已实测可正常通过 Turnstile")
        return
    dc_kw = ["cloud", "hosting", "server", "vps", "data", "oracle", "amazon", "aws", "azure",
             "google", "microsoft", "digitalocean", "hetzner", "ovh", "alibaba", "tencent",
             "vultr", "linode", "contabo", "leaseweb"]
    if any(k in low for k in dc_kw):
        print("⚠️ 当前出口是机房/云厂商 IP：Cloudflare Turnstile 很可能直接判定失败(600*)。")
        print("   建议：NODE_LINK 换成住宅/家宽节点，或直接在家宽设备上运行本脚本。")

# 时间格式化
def format_countdown(countdown_str: str) -> str:
    try:
        h, m, _ = countdown_str.split(':')
        h = int(h); m = int(m)
        return f"{h}h{m}min" if h > 0 else f"{m}min"
    except Exception:
        return countdown_str

# 解析续期冷却倒计时（英文 Renew in HH:MM:SS / Renewal cooldown HH:MM:SS，中文 HH:MM:SS 后可续期）
def find_countdown(text: str):
    if not text:
        return None
    m = re.search(r"(?:Renew in|Renewal cooldown)\s+(\d{1,2}:\d{2}:\d{2})", text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"(\d{1,2}:\d{2}:\d{2})\s*后可续期", text)
    if m:
        return m.group(1)
    return None

# 归一化日期为 YYYY/MM/DD
def normalize_date(date_str: str) -> str:
    m = re.match(r"^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$", date_str.strip())
    if m:
        return f"{m.group(1)}/{int(m.group(2)):02d}/{int(m.group(3)):02d}"
    parts = date_str.split('/')
    if len(parts) == 3:
        if len(parts[2]) == 4:   # MM/DD/YYYY
            return f"{parts[2]}/{int(parts[0]):02d}/{int(parts[1]):02d}"
        if len(parts[0]) == 4:   # YYYY/MM/DD
            return f"{parts[0]}/{int(parts[1]):02d}/{int(parts[2]):02d}"
    return date_str

DATE_RE = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
def extract_expiry_date(page_source: str) -> str:
    patterns = [
        r"[Ee]xpires\s*[:\-]?\s*" + DATE_RE,   # 优先匹配包含 "Expires" 的
        DATE_RE,                                # 兜底匹配
    ]
    for pattern in patterns:
        match = re.search(pattern, page_source)
        if match:
            return normalize_date(match.group(1))
    return None

# 优先从 DOM 的 st-meta 元素提取到期日期 (不依赖页面语言)
def get_expiry_from_dom(sb) -> str:
    for selector in ['span.st-meta', '.st-meta', '[class*="st-meta"]']:
        try:
            if sb.is_element_present(selector):
                match = re.search(DATE_RE, sb.get_text(selector))
                if match:
                    return normalize_date(match.group(1))
        except Exception:
            pass
    return None

# 失败现场诊断：截图 + 页面文本摘要（供 Actions artifact 和日志排查）
def save_diag(sb, tag):
    try:
        sb.save_screenshot(f"diag_{tag}.png")
        print(f"📸 已保存诊断截图 diag_{tag}.png")
    except Exception as e:
        print(f"⚠️ 诊断截图失败: {e}")
    try:
        text = sb.get_text("body") or ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        print(f"📄 [{tag}] 页面文本摘要:")
        for ln in lines[:20]:
            print(f"   | {ln[:160]}")
    except Exception as e:
        print(f"⚠️ 读取页面文本失败: {e}")
    diag_turnstile_dom(sb)

# 打开页面（CDP/UC 偶发 500 时重试）
def _open_retry(sb, url, tries=3):
    for i in range(tries):
        try:
            sb.open(url)
            return True
        except Exception as e:
            print(f"⚠️ 打开 {url} 异常({type(e).__name__}: {str(e)[:80]})，重试 {i+1}/{tries}")
            time.sleep(2)
    return False

# 账号密码登录（一次尝试）
def password_login_once(sb, attempt) -> tuple:
    if attempt > 1:
        # 上一次可能其实已登录成功，只是后续跳转报错；先确认会话是否已建立
        try:
            _open_retry(sb, f"{BASE_URL}/dash/billings", tries=2)
            sb.sleep(2)
            cur = sb.get_current_url()
            if "/dash/billings" in cur and "/login" not in cur:
                print("✅ 检测到已登录会话，当前已在账单页")
                return True, ""
        except Exception:
            pass
    print(f"🌐 访问 {BASE_URL}/login (第 {attempt} 次)")
    try:
        sb.uc_open_with_reconnect(f"{BASE_URL}/login", reconnect_time=6)
    except Exception:
        sb.open(f"{BASE_URL}/login")
    sb.wait_for_ready_state_complete()
    sb.sleep(2.5)
    install_ts_hook(sb)  # 在组件渲染前挂 hook，才能拿到错误码
    sb.click('button[type="submit"]')  # 点击 Continue with email 按钮
    try:
        sb.wait_for_element('input[type="password"]', timeout=25)
    except Exception:
        print("⚠️ 25 秒内未出现密码输入框，继续尝试填写")
    sb.sleep(1.5)
    print("📧 填写邮箱...")
    sb.input('input[type="email"]', EMAIL)
    sb.sleep(0.8)
    print("🔑 填写密码...")
    sb.input('input[type="password"]', PASSWORD)
    sb.sleep(1.5)

    if not wait_turnstile_present(sb, timeout=25):
        print("❌ 登录页 25 秒内未检测到 Turnstile 组件")
        save_diag(sb, "login_no_turnstile")
        return False, "登录页未加载出 Turnstile 组件（检查网络 / challenges.cloudflare.com 是否可达）"

    if not handle_turnstile(sb, timeout=45):
        print("❌ 登录界面的 Turnstile 未通过，不提交登录（无 token 提交只会被打回）")
        save_diag(sb, "login_turnstile_fail")
        return False, "登录页 Turnstile 未通过（600*/300* = Cloudflare 判定环境/出口 IP 不合格）"

    sb.sleep(random.uniform(0.8, 1.6))
    print("🖱️ 提交登录按钮")
    try:
        sb.click('button[type="submit"]')  # 点击登录按钮
    except Exception as click_err:
        # UC 模式下页面跳转时偶发 CDP websocket 500，用 JS 点击兜底
        print(f"⚠️ 提交点击异常({type(click_err).__name__}: {str(click_err)[:100]})，尝试 JS 提交")
        try:
            js(sb, "var b=document.querySelector('button[type=\\\"submit\\\"]'); if(b) b.click(); return !!b;", "ok")
        except Exception as js_err:
            print(f"⚠️ JS 提交也失败: {type(js_err).__name__}: {str(js_err)[:100]}")

    # 等登录请求完成/跳转
    for _ in range(25):
        sb.sleep(1)
        try:
            cur = sb.get_current_url()
        except Exception:
            continue
        if "/login" not in cur or "error=" in cur:
            break
    try:
        sb.wait_for_ready_state_complete()
    except Exception:
        pass
    sb.sleep(1.5)

    _open_retry(sb, f"{BASE_URL}/dash/billings")
    try:
        sb.wait_for_ready_state_complete()
    except Exception:
        pass
    sb.sleep(2.5)
    try:
        current_url = sb.get_current_url()
    except Exception as e:
        current_url = f"(获取URL失败: {type(e).__name__})"
    current_title = sb.get_title()
    print(f"📝 当前URL: {current_url}, Title: {current_title}")

    if "/dash/billings" in current_url and "/login" not in current_url and "error=" not in current_url:
        print("✅ Password 登录成功,当前已到达账单页")
        return True, ""
    print(f"❌ Password 登录后仍未到达账单页，当前URL: {current_url}")
    save_diag(sb, "login_fail")
    return False, f"登录后未到达账单页: {current_url}"

# 主流程
def main() -> bool:
    print("#" * 25)
    print("   Bot-hosting 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        sb_kwargs["proxy"] = PROXY_SERVER
    else:
        print("🍭 未使用代理，直连访问")

    with SB(**sb_kwargs) as sb:
        try:
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")
        info = get_ip_info(PROXY_SERVER if IS_PROXY else "")
        print(f"🌍 出口归属: {info}")
        warn_if_datacenter(info)

        login_ok = False
        login_error = ""

        # 账号密码登录（失败自动重试 1 次，共 2 次）
        if EMAIL and PASSWORD:
            print("🚀 启动浏览器...")
            for attempt in (1, 2):
                try:
                    ok, reason = password_login_once(sb, attempt)
                except Exception as e:
                    import traceback as _tb
                    _tb.print_exc()
                    ok, reason = False, f"{type(e).__name__}: {str(e)[:200]}"
                if ok:
                    login_ok = True
                    break
                login_error = reason
                print(f"❌ 第 {attempt} 次登录失败: {login_error}")
                if attempt == 1:
                    print("🔁 重新加载登录页再试一次...")
                    sb.sleep(2)

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error=login_error or "未到达账单页，见 Actions 日志"))
            return False

        # 提取当前到期日期
        sb.sleep(2)
        try:
            page_source = sb.get_text("body") + "\n" + sb.get_page_source()
        except Exception:
            page_source = sb.get_page_source()
        current_expiry = get_expiry_from_dom(sb) or extract_expiry_date(page_source)
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}")
        else:
            print("⚠️ 未能提取当前到期日期")

        # 寻找外部续期按钮
        outer_renew_selector = None
        countdown_text = None
        possible_selectors = [
            'type:button("Renew free plan")',
            'button:contains("Renew free plan")',
            'button:contains("续期")',
            'button:contains("Renew")',
            '[class*="btn btn-primary btn-sm"]',
        ]

        for selector in possible_selectors:
            try:
                if sb.is_element_visible(selector):
                    button_text = sb.get_text(selector)
                    # "Renew in HH:MM:SS" / "Renewal cooldown HH:MM:SS" / "HH:MM:SS 后可续期" 都表示冷却中
                    match_text = find_countdown(button_text)
                    if match_text:
                        countdown_text = match_text
                        print(f"⏳ 续期冷却中, 未到续期时间: '{button_text}'")
                        break
                    elif ("Renew" in button_text) or ("续期" in button_text):
                        outer_renew_selector = selector
                        print(f"✅ 续期按钮可用: '{button_text}'")
                        break
            except Exception:
                pass

        # 点击外部续期按钮等待弹窗
        if outer_renew_selector:
            print("🔄 点击外部续期按钮，等待验证窗口...")
            try:
                sb.sleep(2)
                sb.click(outer_renew_selector)
                # 轮询等待弹窗（最多 20 秒）
                for _ in range(20):
                    sb.sleep(1)
                    try:
                        if sb.is_element_present('div[role="dialog"]'):
                            break
                    except Exception:
                        pass
                sb.sleep(1)
            except Exception as e:
                print(f"❌ 点击外部按钮失败: {e}")
                send_telegram_message(format_notification("❌ 续期失败", error="点击外部续期按钮出错"))
                return False

            # 处理弹窗中的 Turnstile
            turnstile_passed = True
            if wait_turnstile_present(sb, timeout=20):
                install_ts_hook(sb)
                turnstile_passed = handle_turnstile(sb, timeout=45)
            else:
                print("ℹ️ 未检测到 Turnstile")
            if not turnstile_passed:
                print("❌ Turnstile 验证最终未通过，脚本退出")
                save_diag(sb, "renew_turnstile_fail")
                send_telegram_message(format_notification("❌ 续期失败", error="续期弹窗 Turnstile 验证未通过"))
                return False

            # 点击续期按钮
            print("⏳ 等待续期按钮可用并点击...")
            time.sleep(4)
            try:
                selector = 'div[role="dialog"] button.btn-primary'
                sb.click(selector, timeout=8)
                print("✅ 已点击续期按钮")
            except Exception as e:
                print(f"续期按钮点击失败: {e}")

            sb.sleep(4)
            sb.refresh()
            print("⏳ 等待新的过期时间...")
            sb.wait_for_ready_state_complete()
            sb.sleep(3)

            # 提取新的到期日期和倒计时
            try:
                new_page_text = sb.get_text("body") + "\n" + sb.get_page_source()
            except Exception:
                new_page_text = sb.get_page_source()
            new_expiry = get_expiry_from_dom(sb) or extract_expiry_date(new_page_text)
            new_match = find_countdown(new_page_text)
            if new_match:
                new_countdown = new_match
                print(f"✅ 续期成功！新的倒计时: {new_countdown}")
                if new_expiry:
                    print(f"📅 新的到期日期: {new_expiry}")
                send_telegram_message(
                    format_notification(
                        "✅ 续期成功",
                        extra=f"⏱️ 可续期时间: {format_countdown(new_countdown)}后",
                        expiry_date=new_expiry or "（未获取到）"
                    )
                )
                print("🏁 脚本执行完毕")
                return True
            else:
                if new_expiry and new_expiry != current_expiry:
                    print(f"✅ 续期成功，到期日期已更新为: {new_expiry}")
                    send_telegram_message(
                        format_notification("✅ 续期成功", extra="到期日期已更新", expiry_date=new_expiry)
                    )
                    print("🏁 脚本执行完毕")
                    return True
                else:
                    print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
                    save_diag(sb, "renew_unknown")
                    send_telegram_message(
                        format_notification("⚠️ 续期可能未成功", extra="请登录后台检查",
                                            expiry_date=current_expiry or "（未获取到）")
                    )
                    return False

        else:
            if countdown_text:
                friendly = format_countdown(countdown_text)
                print(f"⏳ 未到续期时间，倒计时: {countdown_text} ({friendly})")
                send_telegram_message(
                    format_notification("⏳ 未到续期时间",
                                        extra=f"⏱️ 可续期时间: {friendly}后",
                                        expiry_date=current_expiry or "（未获取到）")
                )
                print("🏁 脚本执行完毕")
                return True
            else:
                print("ℹ️ 未找到续期按钮或倒计时，状态未知")
                save_diag(sb, "no_renew_button")
                send_telegram_message(
                    format_notification("ℹ️ 无需续期", extra="当前状态未知，请手动检查",
                                        expiry_date=current_expiry or "（未获取到）")
                )
                return False

if __name__ == "__main__":
    try:
        ok = main()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        try:
            send_telegram_message(format_notification("❌ 脚本异常", error=f"{type(exc).__name__}: {str(exc)[:200]}"))
        except Exception:
            pass
        ok = False
    sys.exit(0 if ok else 1)
