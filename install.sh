#!/usr/bin/env bash
# socat-panel 一键安装脚本
#   安装/升级:  bash <(curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/socat-panel/main/install.sh)
#   卸载:       bash <(curl -fsSL .../install.sh) uninstall
#   重置密码:   bash <(curl -fsSL .../install.sh) reset-password
# 可选环境变量: PANEL_PORT(默认8080) PANEL_HOST(默认0.0.0.0) PANEL_USER(默认admin) PANEL_PASS(默认随机)
set -euo pipefail

REPO="${REPO:-YOUR_GITHUB_USER/socat-panel}"
BRANCH="${BRANCH:-main}"
PANEL_HOST="${PANEL_HOST:-0.0.0.0}"
PANEL_PORT="${PANEL_PORT:-8080}"
PANEL_USER="${PANEL_USER:-admin}"
DIR="/opt/socat-panel"
SVC="socat-panel"
UNIT="/etc/systemd/system/${SVC}.service"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请使用 root 运行 (sudo -i 后再执行)"
command -v systemctl >/dev/null 2>&1 || die "需要 systemd (未找到 systemctl)"

ACTION="${1:-install}"

case "$ACTION" in
  uninstall)
    say "卸载 ${SVC}"
    systemctl disable --now "$SVC" 2>/dev/null || true
    rm -f "$UNIT"; systemctl daemon-reload
    rm -rf "$DIR"
    say "已卸载 (规则配置 ${DIR}/panel.json 也已删除)"
    exit 0 ;;
  reset-password)
    [ -f "$DIR/app.py" ] || die "尚未安装"
    python3 "$DIR/app.py" --reset-password
    systemctl restart "$SVC"
    exit 0 ;;
  install) ;;
  *) die "未知参数: $ACTION  (可用: install | uninstall | reset-password)" ;;
esac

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
if [ ! -f "$DIR/panel.json" ]; then
  NEWPASS="${PANEL_PASS:-$(python3 -c 'import secrets;print(secrets.token_urlsafe(9))')}"
  PANEL_USER="$PANEL_USER" PANEL_PASS="$NEWPASS" python3 "$DIR/app.py" --init
fi

PY="$(command -v python3)"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=socat port-forward web panel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${PY} ${DIR}/app.py --host ${PANEL_HOST} --port ${PANEL_PORT}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNITEOF

systemctl daemon-reload
systemctl enable --now "$SVC"
sleep 1
systemctl is-active --quiet "$SVC" || { journalctl -u "$SVC" -n 20 --no-pager; die "服务启动失败"; }

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"; IP="${IP:-服务器IP}"
echo
say "$([ $UPGRADE = 1 ] && echo 升级完成 || echo 安装完成)  (已设置开机自启)"
echo "    面板地址: http://${IP}:${PANEL_PORT}"
if [ -n "$NEWPASS" ]; then
  echo "    账号:     ${PANEL_USER}"
  echo "    密码:     ${NEWPASS}"
  warn "请立即登录并修改密码；这个密码只显示这一次"
else
  echo "    沿用原有账号密码 (忘记了可执行: bash install.sh reset-password)"
fi
if [ "$PANEL_HOST" = "0.0.0.0" ]; then
  warn "面板当前是 HTTP 明文，建议放在 HTTPS 反向代理后，或用 PANEL_HOST=127.0.0.1 配合 SSH 隧道访问"
fi
echo "    管理: systemctl status|restart|stop ${SVC}    日志: journalctl -u ${SVC} -f"
