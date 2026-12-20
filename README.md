# xray-lazy-pack

一台新 VPS 的代理一键部署：Xray（VLESS + Reality）+ Hysteria2 + 一个网页面板。

## 文件

- `deploy.sh`：一键部署三个组件
- `server-setup.sh`：只装 Xray
- `hysteria2-setup.sh`：只装 Hysteria2
- `install.sh`：只装面板
- `xray-panel.py`：面板程序，纯 Python 标准库
- `open-panel.bat` / `open-panel.ps1`：可视化面板
- `check-ip.sh`：检查服务器出口 IP 的干净度

## 准备

- Ubuntu 22.04+ 或 Debian 12+，1 GiB 内存以上，root
- 服务器控制台放行 TCP 443、UDP 8443、TCP 22
- 本机能 SSH 到服务器，推荐配好密钥
- 客户端：Windows 用 v2rayN；手机用 Hiddify(别的也行，最好支持Hysteria2，不然丢包严重）

## 部署

把文件传到服务器：

```powershell
scp -i "$env:USERPROFILE\.ssh\id_ed25519" deploy.sh server-setup.sh hysteria2-setup.sh install.sh xray-panel.py root@<IP>:/root/
```

登录服务器执行：

```bash
cd /root
bash deploy.sh <你的IP>
```

脚本会生成新的 UUID、密钥、密码，最后打印两条节点链接。

## 取链接

```bash
cat /root/xray-link.txt
cat /root/hysteria-link.txt
cat /etc/xray-panel/password
```

## 面板

面板只监听服务器本地 127.0.0.1:8080。把 `open-panel.bat` 和 `open-panel.ps1` 放在同一目录，双击 `.bat`，第一次输入服务器 IP，之后自动建 SSH 隧道并打开监控面板

它需要能免密 SSH 到 root，默认找 `~/.ssh/id_ed25519`、`aliyun`、`id_rsa`，也可以用环境变量 `PANEL_KEY` 指定私钥路径。

手动方式：

```bash
ssh -N -L 18080:127.0.0.1:8080 root@<IP>
```

浏览器打开 http://127.0.0.1:18080，用户名 admin，密码在 `/etc/xray-panel/password`。

## 卸载

```bash
systemctl disable --now xray hysteria-server xray-panel
rm -rf /opt/xray-panel /etc/xray-panel /etc/hysteria /usr/local/etc/xray
rm -f /etc/systemd/system/xray-panel.service /root/xray-link.txt /root/hysteria-link.txt
systemctl daemon-reload
```
