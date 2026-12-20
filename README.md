# xray-lazy-pack

一台新 VPS 的代理一键部署：Xray（VLESS + Reality）+ Hysteria2 + 一个网页面板。

## 文件

- `deploy.sh`：一键部署三个组件
- `server-setup.sh`：只装 Xray
- `hysteria2-setup.sh`：只装 Hysteria2
- `install.sh`：只装面板
- `xray-panel.py`：面板程序，纯 Python 标准库
- `open-panel.bat` / `open-panel.ps1`：Windows 上双击打开面板（SSH 隧道 + 自动登录）
- `check-ip.sh`：检查服务器出口 IP 的干净度

## 准备

- Ubuntu 22.04+ 或 Debian 12+，1 GiB 内存以上，root
- 控制台放行 TCP 443、UDP 8443、TCP 22
- 本机能 SSH 到服务器，推荐配好密钥
- 客户端：Windows 用 v2rayN；手机用 Hiddify、sing-box 或 Shadowrocket

## 部署

把文件传到服务器：

```powershell
scp -i "$env:USERPROFILE\.ssh\id_ed25519" deploy.sh server-setup.sh hysteria2-setup.sh install.sh xray-panel.py root@<IP>:/root/
```

登录服务器执行：

```bash
cd /root
bash deploy.sh <IP>
```

脚本会生成新的 UUID、密钥、密码，最后打印两条节点链接。

## 取链接

```bash
cat /root/xray-link.txt
cat /root/hysteria-link.txt
cat /etc/xray-panel/password
```

## 客户端

v2rayN 导入两条链接。Hysteria2 节点的内核要改成 sing-box（设置 → 参数设置 → Core 类型设置 → Hysteria2 → sing-box），不改会一直显示延迟 -1。路由模式选绕过大陆，再开 TUN。

手机端：Hiddify / sing-box 支持两条链路，v2rayNG 只支持 VLESS。iOS 需要外区 Apple ID 装客户端。

## 面板

面板只监听服务器本地 127.0.0.1:8080。把 `open-panel.bat` 和 `open-panel.ps1` 放在同一目录，双击 `.bat`，第一次输入服务器 IP，之后自动建 SSH 隧道并打开 http://127.0.0.1:18080，不用输面板密码。

它需要能免密 SSH 到 root，默认找 `~/.ssh/id_ed25519`、`aliyun`、`id_rsa`，也可以用环境变量 `PANEL_KEY` 指定私钥路径。

手动方式：

```bash
ssh -N -L 18080:127.0.0.1:8080 root@<IP>
```

浏览器打开 http://127.0.0.1:18080，用户名 admin，密码在 `/etc/xray-panel/password`。

## 常见问题

- SSH 报 `Permission denied (publickey)`：公钥没加到服务器。用控制台远程连接进去，把公钥写进 `/root/.ssh/authorized_keys`。
- 写 `/root` 报 Permission denied：当前不是 root，先执行 `sudo -i`。控制台远程连接要选 Shell 标签，不是 Agent。
- Xray 起不来，日志里 `config.json: permission denied`：配置属主要改成运行用户，`chown xray /usr/local/etc/xray/config.json && chmod 640 /usr/local/etc/xray/config.json`。新版脚本已经处理。
- 面板里没有 Hysteria2 节点：正常，面板只读 Xray 配置。hy2 链接在 `/root/hysteria-link.txt`。
- Hysteria2 连不上：检查安全组里 8443 的协议是不是 UDP。
- TUN 开着时 ping 显示 1ms、0 丢包：这是客户端本地伪造的响应，不代表线路。测线路前先关 TUN。
- 速度慢：先用 hy2 节点试。BBR 只对 TCP 生效；跨境线路晚高峰会变慢。

## 注意

别公开或分享你的节点链接。面板不要暴露到公网。用 AI 类服务时尽量固定一个出口 IP。

## 卸载

```bash
systemctl disable --now xray hysteria-server xray-panel
rm -rf /opt/xray-panel /etc/xray-panel /etc/hysteria /usr/local/etc/xray
rm -f /etc/systemd/system/xray-panel.service /root/xray-link.txt /root/hysteria-link.txt
systemctl daemon-reload
```
