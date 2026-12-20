#!/usr/bin/env bash
# xray-panel 一键安装脚本（Debian / Ubuntu，需 root）
# 用法: sudo bash install.sh
# 可选: PANEL_PORT=8080 PANEL_ADDRESS=1.2.3.4 sudo -E bash install.sh

set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/xray-panel"
CONF_DIR="/etc/xray-panel"
UNIT="/etc/systemd/system/xray-panel.service"
PORT="${PANEL_PORT:-8080}"
ADDRESS="${PANEL_ADDRESS:-}"

say()  { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m%s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m错误: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash install.sh"
command -v python3 >/dev/null 2>&1 || die "未找到 python3，请先执行: apt install -y python3"
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)' \
  || die "需要 Python 3.8 及以上版本"
command -v systemctl >/dev/null 2>&1 || die "系统没有 systemd，请手动运行 xray-panel.py"
[ -f "$SRC_DIR/xray-panel.py" ] || die "同目录下找不到 xray-panel.py"

PY="$(command -v python3)"

say "安装程序到 $APP_DIR"
install -d -m 755 "$APP_DIR"
install -m 755 "$SRC_DIR/xray-panel.py" "$APP_DIR/xray-panel.py"
install -d -m 700 "$CONF_DIR"

if [ ! -s "$CONF_DIR/password" ]; then
  say "生成随机登录密码"
  "$PY" -c 'import secrets; print(secrets.token_urlsafe(15))' > "$CONF_DIR/password"
fi
chmod 600 "$CONF_DIR/password"

say "写入 systemd 单元"
cat > "$UNIT" <<EOF
[Unit]
Description=Xray 控制面板 (xray-panel)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=$APP_DIR
ExecStart=$PY $APP_DIR/xray-panel.py --host 127.0.0.1 --port $PORT${ADDRESS:+ --address $ADDRESS} --password-file $CONF_DIR/password
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable xray-panel >/dev/null 2>&1 || true
systemctl restart xray-panel
sleep 1

if ! systemctl is-active --quiet xray-panel; then
  echo
  die "服务未能启动，请查看日志： journalctl -u xray-panel -n 50 --no-pager"
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')" || true
[ -n "${IP:-}" ] || IP="<服务器IP>"
PW="$(cat "$CONF_DIR/password")"

echo
ok "安装完成。"
echo
echo "  面板已启动，监听 127.0.0.1:$PORT（仅本机可访问）"
echo
echo "  ── 推荐访问方式：SSH 隧道 ─────────────────────────────"
echo "  在你自己的电脑上执行："
echo "      ssh -N -L $PORT:127.0.0.1:$PORT root@$IP"
echo "  然后浏览器打开："
echo "      http://127.0.0.1:$PORT"
echo
echo "  ── 登录信息 ──────────────────────────────────────────"
echo "      用户名: admin"
echo "      密  码: $PW"
echo "      （密码保存在 $CONF_DIR/password，可修改后 systemctl restart xray-panel）"
echo
echo "  ── 常用命令 ──────────────────────────────────────────"
if [ -z "$ADDRESS" ]; then
  echo "  提示：如果面板里节点地址显示的是私网 IP，重新安装时指定："
  echo "        PANEL_ADDRESS=你的公网IP sudo -E bash install.sh"
  echo
fi
echo "      ── 常用命令 ──"
echo "      systemctl status xray-panel"
echo "      journalctl -u xray-panel -f"
echo
