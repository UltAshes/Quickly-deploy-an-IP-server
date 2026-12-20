#!/usr/bin/env bash
# =============================================================================
#  Xray + VLESS + Reality 一键部署
#  适用：Ubuntu 22.04+ / Debian 12+（全新机器，root 运行）
#  用法：bash server-setup.sh
#  可选：XRAY_PORT=443 XRAY_SNI=www.microsoft.com XRAY_NAME=my-vps bash server-setup.sh
# =============================================================================

set -euo pipefail

PORT="${XRAY_PORT:-443}"
SNI="${XRAY_SNI:-www.microsoft.com}"
NAME="${XRAY_NAME:-my-vps}"

say()  { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m  ✓ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m  ! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m错误: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash server-setup.sh"
command -v apt-get >/dev/null 2>&1 || die "本脚本只支持 Debian/Ubuntu"
command -v python3 >/dev/null 2>&1 || die "缺少 python3"

echo
say "1/7 安装基础依赖"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl openssl ca-certificates python3 unzip >/dev/null
ok "依赖就绪"

say "2/7 安装 Xray"
if command -v xray >/dev/null 2>&1; then
  warn "已安装 $(xray version 2>/dev/null | head -n1)，将覆盖配置"
fi
bash -c "$(curl -L -s https://github.com/XTLS/Xray-install/raw/main/install-release.sh)" @ install >/dev/null 2>&1 || \
  die "Xray 安装失败，检查网络：curl -I https://github.com"
command -v xray >/dev/null 2>&1 || die "Xray 未安装成功"
ok "$(xray version 2>/dev/null | head -n1)"

say "3/7 生成节点参数（UUID / Reality 密钥 / shortId）"
UUID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
SID="$(openssl rand -hex 8)"

# Reality 私钥 + 从私钥推导公钥（纯 Python X25519，不依赖 xray 的 CLI 输出格式）
KEYS="$(python3 - <<'PY'
import secrets, base64

P = 2**255 - 19

def derive(priv):
    k = bytearray(priv)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    n = int.from_bytes(k, "little")
    x1 = 9
    x2, z2 = 1, 0
    x3, z3 = x1, 1
    swap = 0
    for t in range(254, -1, -1):
        kt = (n >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % P; aa = a * a % P
        b = (x2 - z2) % P; bb = b * b % P
        e = (aa - bb) % P
        c = (x3 + z3) % P; d = (x3 - z3) % P
        da = d * a % P; cb = c * b % P
        x3 = (da + cb) % P; x3 = x3 * x3 % P
        z3 = (da - cb) % P; z3 = x1 * (z3 * z3 % P) % P
        x2 = aa * bb % P
        z2 = e * (aa + 121665 * e) % P
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    return (x2 * pow(z2, P - 2, P) % P).to_bytes(32, "little")

priv = secrets.token_bytes(32)
enc = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
print(enc(priv), enc(derive(priv)))
PY
)"

PRIV="$(echo "$KEYS" | cut -d' ' -f1)"
PUB="$(echo "$KEYS" | cut -d' ' -f2)"
[ -n "$PRIV" ] && [ -n "$PUB" ] || die "密钥生成失败"
ok "UUID       = $UUID"
ok "PublicKey  = $PUB"
ok "shortId    = $SID"
ok "PrivateKey = 已生成并写入配置（不外显）"

say "4/7 写入 Xray 配置"
mkdir -p /usr/local/etc/xray
if [ -f /usr/local/etc/xray/config.json ]; then
  cp /usr/local/etc/xray/config.json "/usr/local/etc/xray/config.json.bak.$(date +%s)"
  warn "已备份旧配置"
fi

cat > /usr/local/etc/xray/config.json <<JSON
{
  "log": { "loglevel": "warning" },
  "inbounds": [
    {
      "tag": "${NAME}",
      "listen": "0.0.0.0",
      "port": ${PORT},
      "protocol": "vless",
      "settings": {
        "clients": [
          { "id": "${UUID}", "flow": "xtls-rprx-vision" }
        ],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
          "show": false,
          "dest": "${SNI}:443",
          "xver": 0,
          "serverNames": ["${SNI}"],
          "privateKey": "${PRIV}",
          "shortIds": ["${SID}"]
        }
      }
    }
  ],
  "outbounds": [
    { "protocol": "freedom", "tag": "direct" }
  ]
}
JSON

# Xray 的 systemd 单元以独立用户运行（通常是 xray 或 nobody），
# 配置文件必须对该用户可读，否则会报 permission denied 起不来
XU="$(awk -F= '/^User=/{print $2}' /etc/systemd/system/xray.service 2>/dev/null || true)"
XU="${XU:-nobody}"
if id "$XU" >/dev/null 2>&1; then
  chown "$XU" /usr/local/etc/xray/config.json
  chmod 640 /usr/local/etc/xray/config.json
else
  chmod 644 /usr/local/etc/xray/config.json
fi
ok "配置写入 /usr/local/etc/xray/config.json（属主 $XU）"

say "5/7 启动服务"
systemctl enable xray >/dev/null 2>&1 || true
systemctl restart xray >/dev/null 2>&1 || true
sleep 1
if ! systemctl is-active --quiet xray; then
  echo
  journalctl -u xray -n 30 --no-pager || true
  die "Xray 启动失败，日志见上方"
fi
ok "xray 运行中 (systemctl status xray)"

say "6/7 开启 BBR"
if sysctl net.ipv4.tcp_congestion_control 2>/dev/null | grep -q bbr; then
  ok "BBR 已启用"
else
  {
    echo "net.core.default_qdisc=fq"
    echo "net.ipv4.tcp_congestion_control=bbr"
  } >> /etc/sysctl.conf
  sysctl -p >/dev/null 2>&1 || true
  ok "已写入 /etc/sysctl.conf 并生效"
fi

say "7/7 处理防火墙"
if systemctl is-active --quiet ufw 2>/dev/null; then
  ufw allow "${PORT}"/tcp >/dev/null 2>&1 || true
  ok "ufw 已放行 ${PORT}/tcp"
else
  warn "ufw 未启用，跳过（阿里云请务必去控制台安全组放行 ${PORT}）"
fi

# ---------------------------------------------------------------------------
PUBIP="$(curl -s --max-time 8 https://api.ipify.org || true)"
[ -n "$PUBIP" ] || PUBIP="$(curl -s --max-time 8 https://ifconfig.me || true)"
[ -n "$PUBIP" ] || PUBIP="你的服务器公网IP"

LINK="vless://${UUID}@${PUBIP}:${PORT}?encryption=none&flow=xtls-rprx-vision&security=reality&sni=${SNI}&fp=chrome&pbk=${PUB}&sid=${SID}&type=tcp#${NAME}"

cat > /root/xray-link.txt <<TXT
服务器: ${PUBIP}:${PORT}
SNI:    ${SNI}
UUID:   ${UUID}
公钥:   ${PUB}
shortId:${SID}

${LINK}
TXT
chmod 600 /root/xray-link.txt

echo
printf '\033[1;32m══════════════════════════════════════════════════════\033[0m\n'
printf '\033[1;32m  部署完成\033[0m\n'
printf '\033[1;32m══════════════════════════════════════════════════════\033[0m\n'
echo
echo "  节点链接（复制到客户端）："
echo
echo "  ${LINK}"
echo
echo "  已保存到 /root/xray-link.txt（权限 600）"
echo
echo "  ── 还没做完的一步 ─────────────────────────────"
echo "  阿里云控制台 → 安全组 → 放行 ${PORT}/tcp 入方向"
echo "  否则客户端连不上（这是最常见的原因）"
echo
