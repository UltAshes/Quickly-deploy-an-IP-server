#!/usr/bin/env bash
# =============================================================================
#  检查服务器出口 IP 的“干净度”，判断是否适合跑 AI 类工具
#  用法：bash check-ip.sh
# =============================================================================
set -uo pipefail

IP="$(curl -s --max-time 8 https://api.ipify.org || true)"
[ -n "$IP" ] || IP="$(curl -s --max-time 8 https://ifconfig.me || true)"
[ -n "$IP" ] || { echo "拿不到公网 IP，检查网络连通性"; exit 1; }

echo "══════════════════════════════════════════════"
echo "  出口 IP 检查"
echo "══════════════════════════════════════════════"
echo "  公网 IP : $IP"
echo

JSON="$(curl -s --max-time 10 "https://ipinfo.io/${IP}/json" || true)"
if [ -n "$JSON" ]; then
  echo "$JSON" | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    print("  ipinfo.io 返回异常"); sys.exit(0)
org = d.get("org") or ""
print("  地区    : %s / %s" % (d.get("city") or "?", d.get("country") or "?"))
print("  运营商  : %s" % (org or "?"))

cloud = ["alibaba", "aliyun", "amazon", "aws", "google", "microsoft", "azure",
         "digitalocean", "vultr", "linode", "oracle", "tencent", "huawei",
         "cloudflare", "ovh", "hetzner", "contabo", "bandwagon", "choopa",
         "leaseweb", "colocation"]
low = org.lower()
hit = [k for k in cloud if k in low]
if hit:
    print("  判定    : 机房 IP（命中关键字: %s）" % ", ".join(hit))
    print("            大多数 AI 平台能正常用，但可能偶尔要求人机验证")
else:
    print("  判定    : 非典型云厂商 — 可能是原生或住宅段，风控概率更低")
'
else
  echo "  ipinfo.io 查询失败（不影响使用，只是看不到归属）"
fi

echo
echo "  联通性测试："
for u in "https://www.google.com" "https://gemini.google.com" "https://www.cloudflare.com"; do
  RESULT="$(curl -s -o /dev/null -w '%{http_code}  %{time_total}s' --max-time 10 "$u" 2>/dev/null || echo "失败")"
  printf '    %-32s -> %s\n' "$u" "$RESULT"
done

echo
echo "  人工复核（可选，能看出更细的风控标记）："
echo "    https://scamalytics.com/ip/$IP"
echo "    https://ipinfo.io/$IP"
echo
echo "  更直接的判断：把代理挂上，打开目标 AI 服务用一会儿。"
echo "  连续几天都正常 = 这个 IP 可以用；反复弹验证 = 换 IP。"
echo
