#!/usr/bin/env bash
# socat-panel 一键安装脚本
#   安装/升级:  bash <(curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/socat-panel/main/install.sh)
# 安装完成后，用 `socat-panel` 命令管理 (socat-panel help 查看全部)。
# 可选环境变量:
#   PANEL_PORT(初始端口,默认8080; 之后可在网页里改)  PANEL_HOST(默认0.0.0.0)  PANEL_USER(默认admin)
#   PANEL_PASS(默认随机)  PANEL_PATH(访问路径，默认随机16位)
set -euo pipefail

REPO="${REPO:-YOUR_GITHUB_USER/socat-panel}"
BRANCH="${BRANCH:-main}"
DIR="/opt/socat-panel"
SVC="socat-panel"
UNIT="/etc/systemd/system/${SVC}.service"
BIN="/usr/local/bin/socat-panel"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请使用 root 运行 (sudo -i 后再执行)"
command -v systemctl >/dev/null 2>&1 || die "需要 systemd (未找到 systemctl)"

# 兼容: 通过 install.sh 调用管理命令
case "${1:-install}" in
  install) ;;
  url|reset-password|reset-path|uninstall)
    [ -x "$BIN" ] || die "尚未安装，或版本过旧，请先重新执行安装命令"
    exec "$BIN" "$1" ;;
  *) die "未知参数: $1  (可用: install | url | reset-password | reset-path | uninstall)" ;;
esac

cfg_get() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get(sys.argv[2],""))' "$DIR/panel.json" "$1" 2>/dev/null || true; }

# 升级时沿用原来的监听地址/端口，除非显式指定
PANEL_HOST="${PANEL_HOST:-}"; PANEL_PORT="${PANEL_PORT:-}"
if [ -f "$DIR/panel.json" ]; then
  [ -n "$PANEL_HOST" ] || PANEL_HOST="$(cfg_get host)"
  [ -n "$PANEL_PORT" ] || PANEL_PORT="$(cfg_get port)"
fi
PANEL_HOST="${PANEL_HOST:-0.0.0.0}"; PANEL_PORT="${PANEL_PORT:-8080}"
PANEL_USER="${PANEL_USER:-admin}"
case "$PANEL_PORT" in ''|*[!0-9]*) die "PANEL_PORT 必须是数字";; esac

# ---------- 依赖 ----------
pkgs=()
command -v socat   >/dev/null 2>&1 || pkgs+=(socat)
command -v python3 >/dev/null 2>&1 || pkgs+=(python3)
command -v curl    >/dev/null 2>&1 || pkgs+=(curl)
if [ "${#pkgs[@]}" -gt 0 ]; then
  say "安装依赖: ${pkgs[*]}"
  if   command -v apt-get >/dev/null 2>&1; then apt-get update -y && DEBIAN_FRONTEND=noninteractive apt-get install -y "${pkgs[@]}"
  elif command -v dnf     >/dev/null 2>&1; then dnf install -y "${pkgs[@]}"
  elif command -v yum     >/dev/null 2>&1; then yum install -y "${pkgs[@]}"
  elif command -v pacman  >/dev/null 2>&1; then pacman -Sy --noconfirm "${pkgs[@]}"
  else die "无法识别包管理器，请手动安装: ${pkgs[*]}"; fi
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info>=(3,8) else 1)' || die "需要 Python 3.8+"

# ---------- 获取 app.py ----------
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$SRC_DIR" ] && [ -f "$SRC_DIR/app.py" ]; then
  say "使用本地 app.py"
  cp "$SRC_DIR/app.py" "$TMP"
else
  case "$REPO" in YOUR_GITHUB_USER/*) die "请先把脚本里的 YOUR_GITHUB_USER 改成你的 GitHub 用户名，或用 REPO=用户名/仓库 运行";; esac
  say "下载 app.py (${REPO}@${BRANCH})"
  curl -fsSL "https://raw.githubusercontent.com/${REPO}/${BRANCH}/app.py" -o "$TMP" || die "下载失败"
fi
python3 -m py_compile "$TMP" || die "app.py 校验失败"

# ---------- 安装 ----------
UPGRADE=0; [ -f "$DIR/app.py" ] && UPGRADE=1
systemctl stop "$SVC" 2>/dev/null || true
mkdir -p "$DIR"; chmod 700 "$DIR"
install -m 755 "$TMP" "$DIR/app.py"

NEWPASS=""
[ -f "$DIR/panel.json" ] || NEWPASS="${PANEL_PASS:-$(python3 -c 'import secrets;print(secrets.token_urlsafe(9))')}"
PANEL_USER="$PANEL_USER" PANEL_PASS="$NEWPASS" PANEL_PATH="${PANEL_PATH:-}" \
  python3 "$DIR/app.py" --init --host "$PANEL_HOST" --port "$PANEL_PORT"

PY="$(command -v python3)"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=socat port-forward web panel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${PY} ${DIR}/app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNITEOF

# ---------- 管理命令 socat-panel ----------
cat > "$BIN" <<BINEOF
#!/usr/bin/env bash
DIR="${DIR}"; SVC="${SVC}"; UNIT="${UNIT}"; PY="${PY}"
[ "\$(id -u)" -eq 0 ] || { echo "请使用 root 运行" >&2; exit 1; }
case "\${1:-help}" in
  url)            "\$PY" "\$DIR/app.py" --show-url ;;
  reset-path)     "\$PY" "\$DIR/app.py" --reset-path >/dev/null && systemctl restart "\$SVC" && echo "访问路径已重置，新链接:" && "\$PY" "\$DIR/app.py" --show-url ;;
  reset-password) "\$PY" "\$DIR/app.py" --reset-password && systemctl restart "\$SVC" ;;
  port)           [ -n "\${2:-}" ] || { echo "用法: socat-panel port <端口>" >&2; exit 1; }
                  "\$PY" "\$DIR/app.py" --set-port "\$2" && systemctl restart "\$SVC" && echo "面板端口已修改，新链接:" && "\$PY" "\$DIR/app.py" --show-url ;;
  status)         systemctl status "\$SVC" --no-pager ;;
  start|stop|restart) systemctl "\$1" "\$SVC" ;;
  logs)           journalctl -u "\$SVC" -f ;;
  uninstall)
    read -r -p "将删除面板和所有转发规则，确认卸载? [y/N] " a
    [ "\$a" = "y" ] || [ "\$a" = "Y" ] || { echo "已取消"; exit 0; }
    systemctl disable --now "\$SVC" 2>/dev/null || true
    rm -f "\$UNIT"; systemctl daemon-reload
    rm -rf "\$DIR" /usr/local/bin/socat-panel
    echo "已卸载" ;;
  *) cat <<'HELP'
用法: socat-panel <命令>
  url              显示面板访问链接 (含随机路径)
  reset-path       重新生成随机访问路径 (旧链接立即失效)
  port <端口>      修改面板端口 (网页里也能改，打不开时用这个恢复)
  reset-password   重置管理员密码
  status|start|stop|restart   管理面板服务
  logs             查看面板运行日志
  uninstall        卸载
HELP
  ;;
esac
BINEOF
chmod 755 "$BIN"

systemctl daemon-reload
systemctl enable --now "$SVC"
sleep 1
systemctl is-active --quiet "$SVC" || { journalctl -u "$SVC" -n 20 --no-pager; die "服务启动失败"; }

URL="$("$PY" "$DIR/app.py" --show-url)"
echo
say "$([ $UPGRADE = 1 ] && echo 升级完成 || echo 安装完成)  (面板已设置开机自启)"
echo
echo "    面板链接: ${URL}"
if [ -n "$NEWPASS" ]; then
  echo "    账号:     ${PANEL_USER}"
  echo "    密码:     ${NEWPASS}"
  warn "密码只显示这一次，请立即登录修改"
else
  echo "    账号密码沿用原有设置 (忘记密码: socat-panel reset-password)"
fi
echo
echo "    链接里的随机字符是访问路径，路径不对会直接 404，请妥善保存。"
echo "    链接丢了？在服务器上执行:  socat-panel url"
echo "    若服务器在 NAT/云主机后，请把链接里的 IP 换成公网 IP。"
echo "    面板端口可在网页「账号设置」里修改，也可用:  socat-panel port <端口>"
echo "    其它管理命令:               socat-panel help"
[ "$PANEL_HOST" != "0.0.0.0" ] || warn "面板当前是 HTTP 明文，建议放在 HTTPS 反向代理后，或用 PANEL_HOST=127.0.0.1 配合 SSH 隧道访问"
