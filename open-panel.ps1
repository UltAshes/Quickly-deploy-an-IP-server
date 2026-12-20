# Xray 面板隧道一键启动（通用版）
# 首次运行会提示输入服务器公网 IP，之后从同目录 server-ip.txt 读取。
param(
    [string]$Server = "",
    [int]$LocalPort = 18080
)

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$IpFile    = Join-Path $ScriptDir 'server-ip.txt'

if (-not $Server) {
    if (Test-Path $IpFile) {
        try { $Server = (Get-Content -Path $IpFile -TotalCount 1 -ErrorAction Stop).Trim() } catch { }
    }
}
if (-not $Server) {
    $Server = (Read-Host '请输入服务器公网 IP').Trim()
    if ($Server) {
        try { Set-Content -Path $IpFile -Value $Server -Encoding ASCII -Force } catch { }
    }
}
if (-not $Server) {
    Write-Host '没有服务器 IP，退出。' -ForegroundColor Red
    exit 1
}

$User       = 'root'
$RemotePort = 8080
$BaseUrl    = "http://127.0.0.1:$LocalPort"

$KeyPath = $env:PANEL_KEY
if (-not $KeyPath) {
    $candidates = @(
        (Join-Path $env:USERPROFILE '.ssh\id_ed25519'),
        (Join-Path $env:USERPROFILE '.ssh\aliyun'),
        (Join-Path $env:USERPROFILE '.ssh\id_rsa')
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { $KeyPath = $c; break }
    }
}

function Test-LocalPort {
    param([int]$Port)
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $client.Connect('127.0.0.1', $Port)
        $client.Close()
        return $true
    } catch { return $false }
}

function Get-AutoLoginUrl {
    param([string]$Base)
    if (-not $KeyPath) { return $Base }
    try {
        $out = & ssh -i $KeyPath -o BatchMode=yes -o ConnectTimeout=8 "${User}@${Server}" "cat /etc/xray-panel/token" 2>$null
        $tok = ($out | ForEach-Object { "$_".Trim() } | Where-Object { $_ -match '^[A-Za-z0-9_-]{16,}$' } | Select-Object -First 1)
        if ($tok) { return "$Base/autologin?token=$tok" }
    } catch { }
    return $Base
}

Write-Host "==> Xray 面板隧道" -ForegroundColor Cyan
Write-Host "    服务器  : $Server"
Write-Host "    本地入口: $BaseUrl"

$LoginUrl = Get-AutoLoginUrl $BaseUrl

if (Test-LocalPort $LocalPort) {
    Write-Host "隧道已在运行，直接打开页面..." -ForegroundColor Green
    Start-Process $LoginUrl
    exit 0
}

if ($KeyPath -and (Test-Path $KeyPath)) {
    Write-Host "正在建立隧道（密钥认证: $KeyPath）..." -ForegroundColor Cyan
    Start-Process ssh -ArgumentList '-i', $KeyPath, '-N', '-L', "${LocalPort}:127.0.0.1:${RemotePort}", "${User}@${Server}"
} else {
    Write-Host "未找到 SSH 密钥，将使用密码登录（在新窗口里输入）..." -ForegroundColor Yellow
    Start-Process ssh -ArgumentList '-N', '-L', "${LocalPort}:127.0.0.1:${RemotePort}", "${User}@${Server}"
}

$deadline = (Get-Date).AddSeconds(90)
while (-not (Test-LocalPort $LocalPort) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
}

if (Test-LocalPort $LocalPort) {
    Write-Host "隧道已就绪，打开浏览器..." -ForegroundColor Green
    Start-Process $LoginUrl
} else {
    Write-Host "等待超时：请查看 SSH 窗口里的错误信息。" -ForegroundColor Yellow
    Write-Host "连接成功后，可手动访问: $BaseUrl" -ForegroundColor Yellow
}
Read-Host "按回车退出"
