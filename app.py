#!/usr/bin/env python3
"""socat 端口转发管理面板 (单文件, 仅依赖 Python 3.8+ 标准库 与 socat)

运行:  python3 app.py --host 127.0.0.1 --port 8080
首次启动会生成管理员账号并在终端打印初始密码 (也可用环境变量 PANEL_USER / PANEL_PASS 指定)。
"""
import argparse, atexit, hashlib, hmac, ipaddress, json, os, re, secrets
import shutil, signal, socket, string, subprocess, threading, time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(BASE, "panel.json")
LOG = os.path.join(BASE, "socat.log")
LOCK = threading.RLock()
PROCS = {}          # rule id -> Popen
SESSIONS = {}       # token -> expiry
FAILS = {}          # ip -> (count, first_ts)
SESSION_TTL = 12 * 3600
HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


# ---------- 配置 / 密码 ----------
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
    return {"salt": salt, "hash": h}

def check_pw(pw, rec):
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(rec["salt"]), 200_000).hex()
    return hmac.compare_digest(h, rec["hash"])

PATH_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

def gen_path():
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(16))

def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))          # UDP connect 不会真正发包
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "服务器IP"

def panel_url():
    host = CFG.get("host", "0.0.0.0")
    h = local_ip() if host == "0.0.0.0" else host
    return f"http://{h}:{CFG.get('port', 8080)}/{CFG['path']}/"

def load():
    if os.path.exists(CONF):
        with open(CONF, encoding="utf-8") as f:
            cfg = json.load(f)
        for r in cfg["rules"]:               # 兼容旧版本: enabled -> autostart
            r["autostart"] = bool(r.pop("enabled", r.get("autostart", True)))
        if not cfg.get("path"):              # 兼容旧版本: 补随机访问路径
            cfg["path"] = gen_path()
            save(cfg)
        return cfg
    user = os.environ.get("PANEL_USER", "admin")
    given = os.environ.get("PANEL_PASS")
    pw = given or secrets.token_urlsafe(9)
    path = os.environ.get("PANEL_PATH") or gen_path()
    if not PATH_RE.match(path):
        raise SystemExit("PANEL_PATH 只能包含字母、数字、下划线、连字符，长度 4-64")
    cfg = {"user": user, "pw": hash_pw(pw), "path": path, "rules": []}
    save(cfg)
    if not given:
        print(f"\n*** 初始账号: {user}   初始密码: {pw}  (登录后请在面板里修改) ***\n", flush=True)
    return cfg

def save(cfg):
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONF)

CFG = None


# ---------- 校验 ----------
def v_port(x, label):
    try:
        p = int(x)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字")
    if not 1 <= p <= 65535:
        raise ValueError(f"{label}范围 1-65535")
    return p

def v_host(h):
    h = (h or "").strip()
    try:
        return str(ipaddress.IPv4Address(h))
    except ValueError:
        pass
    if HOST_RE.match(h) and not h.startswith("-"):
        return h
    raise ValueError("目标地址必须是 IPv4 或合法域名")

def v_bind(b):
    b = (b or "0.0.0.0").strip()
    try:
        return str(ipaddress.IPv4Address(b))
    except ValueError:
        raise ValueError("监听地址必须是 IPv4")


# ---------- 进程管理 ----------
def running(rid):
    p = PROCS.get(rid)
    return p is not None and p.poll() is None

def start_rule(rule):
    rid = rule["id"]
    if running(rid):
        return
    if not shutil.which("socat"):
        raise RuntimeError("未找到 socat，请先 apt-get install -y socat")
    cmd = ["socat",
           f"TCP4-LISTEN:{rule['listen_port']},bind={rule['bind']},reuseaddr,fork",
           f"TCP4:{rule['target_host']}:{rule['target_port']}"]
    logf = open(LOG, "ab")
    p = subprocess.Popen(cmd, stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, start_new_session=True)
    time.sleep(0.25)
    if p.poll() is not None:
        raise RuntimeError(f"端口 {rule['listen_port']} 启动失败 (可能已被占用)，详见日志")
    PROCS[rid] = p

def stop_rule(rid):
    p = PROCS.pop(rid, None)
    if p and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)

def stop_all():
    for rid in list(PROCS):
        stop_rule(rid)

def public(rule):
    r = dict(rule)
    r["running"] = running(rule["id"])
    return r

def find(rid):
    for r in CFG["rules"]:
        if r["id"] == rid:
            return r
    raise KeyError("规则不存在")

def port_taken(port, bind, exclude=None):
    if port == CFG.get("port"):
        return True
    for r in CFG["rules"]:
        if r["id"] != exclude and r["listen_port"] == port and (
                r["bind"] == bind or "0.0.0.0" in (r["bind"], bind)):
            return True
    return False


# ---------- API ----------
def api_add(d):
    host = v_host(d.get("target_host"))
    bind = v_bind(d.get("bind"))
    name = (d.get("name") or "").strip()[:60]
    lp1 = v_port(d.get("listen_port"), "监听端口")
    tp1 = v_port(d.get("target_port"), "目标端口")
    count = 1
    if d.get("range_end") not in (None, ""):
        lp2 = v_port(d["range_end"], "结束端口")
        if lp2 < lp1:
            raise ValueError("结束端口不能小于起始端口")
        count = lp2 - lp1 + 1
        if count > 200:
            raise ValueError("一次最多批量创建 200 条")
        if tp1 + count - 1 > 65535:
            raise ValueError("目标端口超出范围")
    new = []
    for i in range(count):
        lp = lp1 + i
        if port_taken(lp, bind):
            raise ValueError(f"监听端口 {lp} 已被其它规则或面板占用")
        new.append({"id": secrets.token_hex(4), "name": name, "bind": bind,
                    "listen_port": lp, "target_host": host, "target_port": tp1 + i,
                    "autostart": bool(d.get("autostart", True))})
    errors = []
    for r in new:
        CFG["rules"].append(r)
        try:
            start_rule(r)
        except Exception as e:
            errors.append(str(e))
    save(CFG)
    return {"added": len(new), "errors": errors}

def api_update(rid, d):
    r = find(rid)
    host = v_host(d.get("target_host"))
    bind = v_bind(d.get("bind"))
    lp = v_port(d.get("listen_port"), "监听端口")
    tp = v_port(d.get("target_port"), "目标端口")
    if port_taken(lp, bind, exclude=rid):
        raise ValueError(f"监听端口 {lp} 已被其它规则或面板占用")
    was = running(rid)
    stop_rule(rid)
    r.update(name=(d.get("name") or "").strip()[:60], bind=bind, listen_port=lp,
             target_host=host, target_port=tp)
    if "autostart" in d:
        r["autostart"] = bool(d["autostart"])
    save(CFG)
    if was:
        start_rule(r)
    return {}

def api_delete(rid):
    r = find(rid)
    stop_rule(rid)
    CFG["rules"].remove(r)
    save(CFG)
    return {}

def api_toggle(rid, on):
    r = find(rid)
    if on:
        start_rule(r)
    else:
        stop_rule(rid)
    return {}

def api_autostart(rid, on):
    find(rid)["autostart"] = bool(on)
    save(CFG)
    return {}

def api_password(d):
    if not check_pw(d.get("old", ""), CFG["pw"]):
        raise ValueError("原密码错误")
    new = d.get("new", "")
    if len(new) < 8:
        raise ValueError("新密码至少 8 位")
    nu = (d.get("user") or CFG["user"]).strip()
    if not nu:
        raise ValueError("用户名不能为空")
    CFG["user"], CFG["pw"] = nu, hash_pw(new)
    save(CFG)
    SESSIONS.clear()
    return {}

SRV = None      # 当前对外服务的 HTTP server
NEXT = None     # 改端口时预先绑定好的新 server

def api_port(d):
    global NEXT
    p = v_port(d.get("port"), "面板端口")
    if p == CFG.get("port"):
        raise ValueError("与当前面板端口相同")
    if any(r["listen_port"] == p for r in CFG["rules"]):
        raise ValueError(f"端口 {p} 已被转发规则使用")
    try:
        new = ThreadingHTTPServer((CFG.get("host") or "127.0.0.1", p), H)
    except OSError as e:
        raise ValueError(f"端口 {p} 无法使用: {e.strerror or e}")
    if NEXT is not None:
        NEXT.server_close()
    NEXT = new
    CFG["port"] = p
    save(CFG)
    threading.Timer(0.4, SRV.shutdown).start()   # 先让本次响应发出去，再切换
    return {"port": p}

def tail_log(n=200):
    if not os.path.exists(LOG):
        return ""
    with open(LOG, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 64 * 1024))
        data = f.read().decode("utf-8", "replace")
    return "\n".join(data.splitlines()[-n:])


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    server_version = "srv"
    sys_version = ""

    def _sub(self):
        """返回去掉随机前缀后的子路径；前缀不对返回 None"""
        p = self.path.split("?", 1)[0]
        base = "/" + CFG["path"]
        if p == base:
            return "/"
        if p.startswith(base + "/"):
            return p[len(base):]
        return None

    def _404(self):
        self._send(404, "404 page not found\n", "text/plain; charset=utf-8")

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(body, bytes):
            body = (json.dumps(body, ensure_ascii=False) if ctype.startswith("application/json") else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        t = c.get("sid")
        exp = SESSIONS.get(t.value) if t else None
        if exp and exp > time.time():
            return True
        return False

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 65536:
            raise ValueError("请求过大")
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("Content-Type 必须为 application/json")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        sub = self._sub()
        if sub is None:
            return self._404()
        if sub in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__BASE__", "/" + CFG["path"]), "text/html; charset=utf-8")
        if not self._authed():
            return self._send(401, {"error": "未登录"})
        with LOCK:
            if sub == "/api/rules":
                return self._send(200, {"user": CFG["user"], "port": CFG.get("port"),
                                        "rules": [public(r) for r in CFG["rules"]]})
            if sub == "/api/logs":
                return self._send(200, {"log": tail_log()})
        self._send(404, {"error": "not found"})

    def do_POST(self): self._mut("POST")
    def do_PUT(self): self._mut("PUT")
    def do_DELETE(self): self._mut("DELETE")

    def _mut(self, method):
        try:
            sub = self._sub()
            if sub is None:
                return self._404()
            base = "/" + CFG["path"]
            if sub == "/api/login" and method == "POST":
                return self._login()
            if sub == "/api/logout" and method == "POST":
                c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
                if c.get("sid"):
                    SESSIONS.pop(c["sid"].value, None)
                return self._send(200, {}, extra=[("Set-Cookie", f"sid=; Max-Age=0; Path={base}")])
            if not self._authed():
                return self._send(401, {"error": "未登录"})
            d = self._json() if method != "DELETE" else {}
            parts = sub.strip("/").split("/")
            with LOCK:
                if parts == ["api", "rules"] and method == "POST":
                    return self._send(200, api_add(d))
                if parts == ["api", "port"] and method == "POST":
                    return self._send(200, api_port(d))
                if parts == ["api", "password"] and method == "POST":
                    return self._send(200, api_password(d))
                if len(parts) == 3 and parts[:2] == ["api", "rules"]:
                    if method == "PUT":
                        return self._send(200, api_update(parts[2], d))
                    if method == "DELETE":
                        return self._send(200, api_delete(parts[2]))
                if len(parts) == 4 and parts[:2] == ["api", "rules"] and method == "POST" and parts[3] in ("start", "stop"):
                    return self._send(200, api_toggle(parts[2], parts[3] == "start"))
                if len(parts) == 4 and parts[:2] == ["api", "rules"] and method == "POST" and parts[3] == "autostart":
                    return self._send(200, api_autostart(parts[2], d.get("on")))
            self._send(404, {"error": "not found"})
        except (ValueError, KeyError, RuntimeError) as e:
            self._send(400, {"error": str(e).strip("'")})
        except json.JSONDecodeError:
            self._send(400, {"error": "JSON 格式错误"})

    def _login(self):
        ip = self.client_address[0]
        cnt, ts = FAILS.get(ip, (0, time.time()))
        if time.time() - ts > 600:
            cnt, ts = 0, time.time()
        if cnt >= 5:
            return self._send(429, {"error": "尝试次数过多，请 10 分钟后再试"})
        d = self._json()
        ok_user = hmac.compare_digest(str(d.get("user", "")), CFG["user"])
        ok_pw = check_pw(str(d.get("pass", "")), CFG["pw"])
        if not (ok_user and ok_pw):
            FAILS[ip] = (cnt + 1, ts)
            return self._send(401, {"error": "账号或密码错误"})
        FAILS.pop(ip, None)
        tok = secrets.token_urlsafe(32)
        SESSIONS[tok] = time.time() + SESSION_TTL
        self._send(200, {}, extra=[("Set-Cookie",
                   f"sid={tok}; HttpOnly; SameSite=Strict; Path=/{CFG['path']}; Max-Age={SESSION_TTL}")])


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>端口转发面板</title>
<style>
:root{--bg:#f5f6f8;--card:#fff;--tx:#1b1f27;--mut:#6b7280;--bd:#e3e6eb;--pri:#2563eb;--ok:#16a34a;--bad:#dc2626;color-scheme:light}
@media(prefers-color-scheme:dark){:root{--bg:#0f1218;--card:#181c25;--tx:#e6e9ef;--mut:#8b93a3;--bd:#2a303c;--pri:#4f8cff;--ok:#34d399;--bad:#f87171;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.5 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1000px;margin:0 auto;padding:20px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:18px;margin-bottom:16px}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 12px}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;gap:8px;flex-wrap:wrap}
input{width:100%;padding:8px 10px;border:1px solid var(--bd);border-radius:8px;background:var(--bg);color:var(--tx);font:inherit}
input:focus{outline:2px solid var(--pri);outline-offset:-1px}
label{display:block;font-size:12px;color:var(--mut);margin-bottom:3px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;align-items:end}
button{padding:8px 14px;border-radius:8px;border:1px solid var(--bd);background:var(--card);color:var(--tx);cursor:pointer;font:inherit}
button:hover{border-color:var(--pri)}button.pri{background:var(--pri);border-color:var(--pri);color:#fff}
button.del{color:var(--bad)}button.sm{padding:4px 9px;font-size:12px}
.tbl{overflow-x:auto}table{width:100%;border-collapse:collapse;min-width:780px}
th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--bd);white-space:nowrap}th{color:var(--mut);font-weight:500;font-size:12px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:var(--bad)}.dot.on{background:var(--ok)}
.msg{margin-top:10px;font-size:13px}.err{color:var(--bad)}.okc{color:var(--ok)}
pre{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:10px;max-height:240px;overflow:auto;font-size:12px;margin:0;white-space:pre-wrap}
#login{max-width:340px;margin:12vh auto}#login .card>*+*{margin-top:12px}
.sw{position:relative;display:inline-block;width:36px;height:20px;margin:0}
.sw input{position:absolute;opacity:0;width:0;height:0}
.sw span{position:absolute;inset:0;background:var(--bd);border-radius:20px;cursor:pointer;transition:.2s}
.sw span:before{content:"";position:absolute;width:14px;height:14px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s}
.sw input:checked+span{background:var(--ok)}.sw input:checked+span:before{transform:translateX(16px)}
.hide{display:none}.acts{display:flex;gap:6px}.hint{color:var(--mut);font-size:12px;margin-top:8px}
</style></head><body><div class="wrap">

<div id="login" class="hide"><div class="card">
<h1>端口转发面板</h1>
<div><label>账号</label><input id="lu" autocomplete="username"></div>
<div><label>密码</label><input id="lp" type="password" autocomplete="current-password"></div>
<button class="pri" style="width:100%" onclick="login()">登录</button>
<div id="lmsg" class="msg err"></div>
</div></div>

<div id="app" class="hide">
<div class="top"><h1>端口转发面板</h1>
<div class="acts"><span id="who" style="color:var(--mut);align-self:center"></span>
<button class="sm" onclick="toggle('pwcard')">账号设置</button><button class="sm" onclick="logout()">退出</button></div></div>

<div class="card"><h2 id="ftitle">添加转发</h2>
<div class="grid">
<div><label>备注</label><input id="f_name" placeholder="可选"></div>
<div><label>监听地址</label><input id="f_bind" value="0.0.0.0"></div>
<div><label>监听端口 (起始)</label><input id="f_lp" type="number" min="1" max="65535"></div>
<div id="rangebox"><label>结束端口 (批量，可选)</label><input id="f_re" type="number" min="1" max="65535"></div>
<div><label>目标地址</label><input id="f_th" placeholder="10.8.0.2"></div>
<div><label>目标端口 (起始)</label><input id="f_tp" type="number" min="1" max="65535"></div>
<div><label>开机自启</label><label class="sw"><input type="checkbox" id="f_auto" checked><span></span></label></div>
<div class="acts"><button class="pri" id="fsave" onclick="saveRule()">添加</button><button id="fcancel" class="hide" onclick="resetForm()">取消</button></div>
</div>
<div class="hint">批量示例：监听 31400–31409、目标 10.8.0.2:31400，会生成 10 条 一一对应的规则 (31400→31400 … 31409→31409)。</div>
<div id="fmsg" class="msg"></div></div>

<div class="card hide" id="pwcard"><h2>修改账号 / 密码</h2>
<div class="grid">
<div><label>用户名</label><input id="p_user"></div>
<div><label>原密码</label><input id="p_old" type="password"></div>
<div><label>新密码 (≥8位)</label><input id="p_new" type="password"></div>
<div><button class="pri" onclick="chPw()">保存</button></div></div>
<div id="pmsg" class="msg"></div>
<h2 style="margin-top:18px">面板端口</h2>
<div class="grid"><div><label>面板端口 (1-65535)</label><input id="p_port" type="number" min="1" max="65535"></div>
<div><button class="pri" onclick="chPort()">保存并跳转</button></div></div>
<div class="hint">保存后面板立即切换到新端口并自动跳转。请先在防火墙或云安全组放行新端口；如果之后打不开，在服务器执行 socat-panel port 原端口 即可恢复。</div>
<div id="ptmsg" class="msg"></div></div>

<div class="card"><div class="top" style="margin-bottom:8px"><h2 style="margin:0">转发规则</h2><button class="sm" onclick="load()">刷新</button></div>
<div class="tbl"><table><thead><tr><th>状态</th><th>备注</th><th>监听</th><th>目标</th><th>开机自启</th><th>操作</th></tr></thead><tbody id="rows"></tbody></table></div>
<div id="empty" class="hint hide">还没有规则。</div></div>

<div class="card"><div class="top" style="margin-bottom:8px"><h2 style="margin:0">socat 日志</h2><button class="sm" onclick="loadLog()">刷新</button></div><pre id="log"></pre></div>
</div></div>

<script>
const BASE='__BASE__';
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let rules=[],editing=null;
async function api(m,u,b){
  const r=await fetch(BASE+u,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});
  const j=await r.json().catch(()=>({}));
  if(r.status===401&&u!=='/api/login'){showLogin();throw new Error('未登录')}
  if(!r.ok)throw new Error(j.error||'请求失败');return j;
}
function showLogin(){$('app').classList.add('hide');$('login').classList.remove('hide')}
function toggle(id){$(id).classList.toggle('hide')}
async function login(){
  $('lmsg').textContent='';
  try{await api('POST','/api/login',{user:$('lu').value,pass:$('lp').value});$('lp').value='';await load()}
  catch(e){$('lmsg').textContent=e.message}
}
$('lp').addEventListener('keydown',e=>{if(e.key==='Enter')login()});
async function logout(){await api('POST','/api/logout',{}).catch(()=>{});showLogin()}
async function load(){
  try{const d=await api('GET','/api/rules');rules=d.rules;$('who').textContent=d.user;$('p_user').value=d.user;$('p_port').value=d.port;
    $('login').classList.add('hide');$('app').classList.remove('hide');render();loadLog()}
  catch(e){}
}
function render(){
  $('empty').classList.toggle('hide',rules.length>0);
  $('rows').innerHTML=rules.sort((a,b)=>a.listen_port-b.listen_port).map(r=>`<tr>
  <td><span class="dot ${r.running?'on':''}"></span>${r.running?'运行中':'已停止'}</td>
  <td>${esc(r.name||'-')}</td><td>${esc(r.bind)}:${r.listen_port}</td><td>${esc(r.target_host)}:${r.target_port}</td>
  <td><label class="sw"><input type="checkbox" ${r.autostart?'checked':''} onchange="auto('${r.id}',this.checked)"><span></span></label></td>
  <td><div class="acts">
   <button class="sm" onclick="act('${r.id}','${r.running?'stop':'start'}')">${r.running?'停止':'启动'}</button>
   <button class="sm" onclick="edit('${r.id}')">编辑</button>
   <button class="sm del" onclick="del('${r.id}')">删除</button></div></td></tr>`).join('');
}
async function act(id,a){try{await api('POST',`/api/rules/${id}/${a}`,{})}catch(e){alert(e.message)}load()}
async function auto(id,on){try{await api('POST',`/api/rules/${id}/autostart`,{on})}catch(e){alert(e.message)}load()}
async function del(id){if(!confirm('确定删除这条规则？'))return;try{await api('DELETE','/api/rules/'+id)}catch(e){alert(e.message)}load()}
function edit(id){
  const r=rules.find(x=>x.id===id);editing=id;
  f_name.value=r.name;f_bind.value=r.bind;f_lp.value=r.listen_port;f_th.value=r.target_host;f_tp.value=r.target_port;f_re.value='';f_auto.checked=r.autostart;
  $('rangebox').classList.add('hide');$('ftitle').textContent='编辑转发';$('fsave').textContent='保存';$('fcancel').classList.remove('hide');
  scrollTo({top:0,behavior:'smooth'})
}
function resetForm(){
  editing=null;['f_name','f_lp','f_re','f_th','f_tp'].forEach(i=>$(i).value='');f_bind.value='0.0.0.0';f_auto.checked=true;
  $('rangebox').classList.remove('hide');$('ftitle').textContent='添加转发';$('fsave').textContent='添加';$('fcancel').classList.add('hide')
}
async function saveRule(){
  const b={name:f_name.value,bind:f_bind.value,listen_port:f_lp.value,range_end:f_re.value,target_host:f_th.value,target_port:f_tp.value,autostart:f_auto.checked};
  const m=$('fmsg');m.className='msg';m.textContent='';
  try{
    const r=editing?await api('PUT','/api/rules/'+editing,b):await api('POST','/api/rules',b);
    if(r.errors&&r.errors.length){m.className='msg err';m.textContent=`已添加 ${r.added} 条，其中 ${r.errors.length} 条启动失败：${r.errors[0]}`}
    else{m.className='msg okc';m.textContent='成功'}
    if(!r.errors||!r.errors.length)resetForm();await load()
  }catch(e){m.className='msg err';m.textContent=e.message}
}
async function chPw(){
  const m=$('pmsg');m.className='msg';
  try{await api('POST','/api/password',{user:p_user.value,old:p_old.value,new:p_new.value});m.className='msg okc';m.textContent='已修改，请重新登录';setTimeout(showLogin,800)}
  catch(e){m.className='msg err';m.textContent=e.message}
}
async function chPort(){
  const m=$('ptmsg');m.className='msg';m.textContent='';
  const p=parseInt($('p_port').value,10);
  if(!(p>=1&&p<=65535)){m.className='msg err';m.textContent='端口范围 1-65535';return}
  if(!confirm('面板将切换到端口 '+p+' 并跳转到新地址，确定？'))return;
  try{const r=await api('POST','/api/port',{port:p});m.className='msg okc';m.textContent='已切换，正在跳转…';
    setTimeout(()=>{const u=new URL(location.href);u.port=r.port;location.href=u.href},1000)}
  catch(e){m.className='msg err';m.textContent=e.message}
}
async function loadLog(){try{const d=await api('GET','/api/logs');$('log').textContent=d.log||'(暂无日志)'}catch(e){}}
load();
</script></body></html>
"""


def main():
    global CFG, SRV, NEXT
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=None, help="面板监听地址 (默认仅本机 127.0.0.1)，会保存到配置")
    ap.add_argument("--port", type=int, default=None, help="面板端口 (默认 8080)，会保存到配置")
    ap.add_argument("--set-port", type=int, default=None, metavar="PORT", help="修改面板端口并打印新链接")
    ap.add_argument("--init", action="store_true", help="仅初始化配置文件后退出")
    ap.add_argument("--show-url", action="store_true", help="打印面板访问链接")
    ap.add_argument("--reset-path", action="store_true", help="重新生成随机访问路径")
    ap.add_argument("--reset-password", action="store_true", help="重置管理员密码并打印")
    a = ap.parse_args()
    CFG = load()
    if a.show_url:
        print(panel_url())
        return
    if a.reset_path:
        CFG["path"] = gen_path()
        save(CFG)
        print(panel_url())
        return
    if a.set_port is not None:
        try:
            p = v_port(a.set_port, "端口")
        except ValueError as e:
            raise SystemExit(str(e))
        if any(r["listen_port"] == p for r in CFG["rules"]):
            raise SystemExit(f"端口 {p} 已被转发规则使用")
        CFG["port"] = p
        save(CFG)
        print(panel_url())
        return
    if a.reset_password:
        pw = secrets.token_urlsafe(9)
        CFG["pw"] = hash_pw(pw)
        save(CFG)
        print(f"账号: {CFG['user']}\n新密码: {pw}")
        return
    changed = False
    if a.host and CFG.get("host") != a.host:
        CFG["host"], changed = a.host, True
    if a.port and CFG.get("port") != a.port:
        CFG["port"], changed = a.port, True
    if not CFG.get("host"):
        CFG["host"], changed = "127.0.0.1", True
    if not CFG.get("port"):
        CFG["port"], changed = 8080, True
    if changed:
        save(CFG)
    if a.init:
        return
    atexit.register(stop_all)
    def _term(*_):
        stop_all()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, _term)
    with LOCK:
        for r in CFG["rules"]:
            if r.get("autostart"):
                try:
                    start_rule(r)
                except Exception as e:
                    print(f"[warn] 规则 {r['listen_port']} 启动失败: {e}", flush=True)
    SRV = ThreadingHTTPServer((CFG["host"], CFG["port"]), H)
    print(f"面板已启动: {panel_url()}", flush=True)
    try:
        while True:
            SRV.serve_forever()
            SRV.server_close()
            if NEXT is None:
                break
            SRV, NEXT = NEXT, None
            print(f"面板端口已切换: {panel_url()}", flush=True)
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
