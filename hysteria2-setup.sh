#!/usr/bin/env bash
# =============================================================================
#  Hysteria2 一键部署（与现有 Xray 并存，不修改 Xray 任何配置）
#  适用：Ubuntu 22.04+ / Debian 12+
#  用法：bash hysteria2-setup.sh
#  可选：HY2_PORT=8443 HY2_NAME=hy2-8443 bash hysteria2-setup.sh
# =============================================================================

set -euo pipefail

PORT="${HY2_PORT:-8443}"
NAME="${HY2_NAME:-hy2-8443}"
MASQ_HOST="www.bing.com"

say()  { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m  ✓ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m  ! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m错误: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash hysteria2-setup.sh"
command -v apt-get >/dev/null 2>&1 || die "本脚本只支持 Debian/Ubuntu"

echo
say "1/6 安装 Hysteria2"
export DEBIAN_FRONTEND=noninteractive
apt-get install -y -qq curl openssl ca-certificates >/dev/null 2>&1 || true
bash -c "$(curl -fsSL https://get.hy2.sh/)" >/dev/null 2>&1 || die "安装失败，检查能否访问 get.hy2.sh"
command -v hysteria >/dev/null 2>&1 || die "hysteria 未安装成功"
ok "hysteria $(hysteria version 2>/dev/null | head -n1 || echo '已安装')"

say "2/6 生成认证密码"
PASS="$(openssl rand -hex 16)"
ok "密码已生成（32 位十六进制）"

say "3/6 生成自签证书"
mkdir -p /etc/hysteria
openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
  -keyout /etc/hysteria/key.pem \
  -out /etc/hysteria/cert.pem \
  -days 3650 -subj "/CN=${MASQ_HOST}" >/dev/null 2>&1 \
  || die "证书生成失败"
ok "证书有效期 10 年（CN=${MASQ_HOST}）"

say "4/6 写入配置"
cat > /etc/hysteria/config.yaml <<YAML
listen: :${PORT}

tls:
  cert: /etc/hysteria/cert.pem
  key: /etc/hysteria/key.pem

auth:
  type: password
  password: ${PASS}

# 被主动探测时伪装成一个正常网站
masquerade:
  type: proxy
  proxy:
    url: https://${MASQ_HOST}/
    rewriteHost: true
YAML

# 服务以 hysteria 用户运行，必须让它能读到这两个文件
chown -R hysteria:hysteria /etc/hysteria 2>/dev/null || warn "找不到 hysteria 用户，稍后检查权限"
chmod 640 /etc/hysteria/key.pem
chmod 644 /etc/hysteria/cert.pem
chmod 600 /etc/hysteria/config.yaml
ok "配置写入 /etc/hysteria/config.yaml"

say "5/6 启动服务"
systemctl enable hysteria-server >/dev/null 2>&1 || true
systemctl restart hysteria-server >/dev/null 2>&1 || true
sleep 1
if ! systemctl is-active --quiet hysteria-server; then
  echo
  journalctl -u hysteria-server -n 30 --no-pager || true
  die "Hysteria2 启动失败，日志见上方"
fi
ok "hysteria-server 运行中"

say "6/6 处理防火墙"
if systemctl is-active --quiet ufw 2>/dev/null; then
  ufw allow "${PORT}"/udp >/dev/null 2>&1 || true
  ok "ufw 已放行 ${PORT}/udp"
else
  warn "ufw 未启用，别忘了去阿里云安全组放行 UDP ${PORT}"
fi

ss -lunp 2>/dev/null | grep -q ":${PORT}" && ok "端口 ${PORT}/udp 正在监听" || warn "端口未监听，稍后检查"

# ---------------------------------------------------------------------------
PUBIP="$(curl -s --max-time 8 https://api.ipify.org || true)"
[ -n "$PUBIP" ] || PUBIP="$(curl -s --max-time 8 https://ifconfig.me || true)"
[ -n "$PUBIP" ] || PUBIP="你的服务器公网IP"

LINK="hysteria2://${PASS}@${PUBIP}:${PORT}/?sni=${MASQ_HOST}&insecure=1#${NAME}"

cat > /root/hysteria-link.txt <<TXT
服务器 : ${PUBIP}:${PORT} (UDP)
密码   : ${PASS}
SNI    : ${MASQ_HOST}
证书   : 自签，客户端需勾选 "允许不安全" / insecure

${LINK}
TXT
chmod 600 /root/hysteria-link.txt

echo
printf '\033[1;32m══════════════════════════════════════════════════════\033[0m\n'
printf '\033[1;32m  Hysteria2 部署完成（已与 Xray 并存）\033[0m\n'
printf '\033[1;32m══════════════════════════════════════════════════════\033[0m\n'
echo
echo "  节点链接（复制到 v2rayN）："
echo
echo "  ${LINK}"
echo
echo "  已保存到 /root/hysteria-link.txt"
echo
echo "  ── 必须做的一步 ────────────────────────────────"
echo "  ⚠️  阿里云控制台 → 安全组 → 放行 UDP ${PORT} 入方向"
echo "     注意协议要选 UDP，不是 TCP"
echo
echo "  ── 想卸载 Hysteria2（保留 Xray）────────────────"
echo "  systemctl disable --now hysteria-server"
echo "  bash <(curl -fsSL https://get.hy2.sh/) --remove"
echo "  rm -rf /etc/hysteria /root/hysteria-link.txt"
echo
