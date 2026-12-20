#!/usr/bin/env bash
# =============================================================================
#  xray-lazy-pack 一键部署
#  用法（root）:
#      bash deploy.sh <服务器公网IP>
#  不填 IP 时会自动探测本机公网 IP。
#
#  做了什么:
#      1. Xray + VLESS + Reality (TCP 443)
#      2. Hysteria2 (UDP 8443)
#      3. xray-panel 控制面板 (仅监听 127.0.0.1:8080)
# =============================================================================
set -euo pipefail

say() { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
ok()  { printf '\033[1;32m  ✓ %s\033[0m\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "请用 root 运行：sudo bash deploy.sh <服务器公网IP>"; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

for f in server-setup.sh hysteria2-setup.sh install.sh xray-panel.py; do
  [ -f "$f" ] || { echo "缺少文件: $f（请在完整的包目录里运行）"; exit 1; }
done

IP="${1:-}"
if [ -z "$IP" ]; then
  IP="$(curl -s --max-time 8 https://api.ipify.org || true)"
fi
if [ -z "$IP" ]; then
  echo "拿不到公网 IP，请手动指定：bash deploy.sh 1.2.3.4"
  exit 1
fi

say "服务器公网 IP: $IP"

export XRAY_NAME="${XRAY_NAME:-vps}"
export HY2_NAME="${HY2_NAME:-hy2}"
export PANEL_ADDRESS="$IP"

say "1/3 部署 Xray (VLESS + Reality)"
bash ./server-setup.sh

say "2/3 部署 Hysteria2"
bash ./hysteria2-setup.sh

say "3/3 部署控制面板"
bash ./install.sh

echo
printf '\033[1;32m========== 部署完成 ==========\033[0m\n'
echo
echo "vless 节点链接："
echo "------------------------------------------------------------"
cat /root/xray-link.txt 2>/dev/null || echo "(未找到 /root/xray-link.txt)"
echo "------------------------------------------------------------"
echo
echo "hysteria2 节点链接："
echo "------------------------------------------------------------"
cat /root/hysteria-link.txt 2>/dev/null || echo "(未找到 /root/hysteria-link.txt)"
echo "------------------------------------------------------------"
echo
echo "面板地址（本机通过 SSH 隧道访问）： http://127.0.0.1:8080"
echo "面板密码： $(cat /etc/xray-panel/password 2>/dev/null || echo '见 /etc/xray-panel/password')"
echo
echo "下一步：在本地 Windows 上双击 open-panel.bat 打开面板，"
echo "并把上面两条链接导入 v2rayN（Hysteria2 节点的核心需设为 sing-box）。"
