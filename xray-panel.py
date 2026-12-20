#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xray-panel.py — 单文件、零第三方依赖的 Xray 控制面板

用法:
    python3 xray-panel.py --port 8080 --user admin --password '换成强密码'

特性:
    * 只用 Python 标准库，不需要 pip install / npm install
    * 启动 / 停止 / 重启 Xray，查看运行状态与实时日志
    * 自动读取 Xray 配置，生成 vless:// 分享链接和二维码（内置 QR 编码器）
    * HTTP Basic 认证 + 失败限速 + 安全响应头

作者: 由 AI 生成，供个人自用。
"""

import os
import sys
import io
import re
import ssl
import json
import time
import hmac
import base64
import socket
import platform
import mimetypes
import subprocess
import threading
import argparse
import secrets
import hashlib
import shutil
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"

# =============================================================================
#  QR 编码器（字节模式，版本 1-10，纠错等级 L/M/Q/H）
#  纯标准库实现，输出模块矩阵；由 qr_svg() 渲染为 SVG。
# =============================================================================

_QR_ECL_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}

# version -> {ecl: [(块数, 每块数据码字, 每块纠错码字), ...]}
_QR_BLOCKS = {
    1: {"L": [(1, 19, 7)], "M": [(1, 16, 10)], "Q": [(1, 13, 13)], "H": [(1, 9, 17)]},
    2: {"L": [(1, 34, 10)], "M": [(1, 28, 16)], "Q": [(1, 22, 22)], "H": [(1, 16, 28)]},
    3: {"L": [(1, 55, 15)], "M": [(1, 44, 26)], "Q": [(2, 17, 18)], "H": [(2, 13, 22)]},
    4: {"L": [(1, 80, 20)], "M": [(2, 32, 18)], "Q": [(2, 24, 26)], "H": [(4, 9, 16)]},
    5: {"L": [(1, 108, 26)], "M": [(2, 43, 24)],
        "Q": [(2, 15, 18), (2, 16, 18)], "H": [(2, 11, 22), (2, 12, 22)]},
    6: {"L": [(2, 68, 18)], "M": [(4, 27, 16)], "Q": [(4, 19, 24)], "H": [(4, 15, 28)]},
    7: {"L": [(2, 78, 20)], "M": [(4, 31, 18)],
        "Q": [(2, 14, 18), (4, 15, 18)], "H": [(4, 13, 26), (1, 14, 26)]},
    8: {"L": [(2, 97, 24)], "M": [(2, 38, 22), (2, 39, 22)],
        "Q": [(4, 18, 22), (2, 19, 22)], "H": [(4, 14, 26), (2, 15, 26)]},
    9: {"L": [(2, 116, 30)], "M": [(3, 36, 22), (2, 37, 22)],
        "Q": [(4, 16, 20), (4, 17, 20)], "H": [(4, 12, 24), (4, 13, 24)]},
    10: {"L": [(2, 68, 18), (2, 69, 18)], "M": [(4, 43, 26), (1, 44, 26)],
         "Q": [(6, 19, 24), (2, 20, 24)], "H": [(6, 15, 28), (2, 16, 28)]},
}

_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
             7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}

_QR_REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _gf_init():
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_gf_init()


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(n):
    """生成多项式 g(x) = (x-a^0)(x-a^1)...(x-a^(n-1))，高位在前。"""
    g = [1]
    for i in range(n):
        a = _GF_EXP[i]
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _gf_mul(c, a)
        g = ng
    return g


def _rs_remainder(data, ecc_len):
    gen = _rs_generator(ecc_len)
    rem = [0] * ecc_len
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for i in range(ecc_len):
                rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _qr_data_codewords(version, ecl):
    return sum(nb * d for nb, d, _ in _QR_BLOCKS[version][ecl])


def _qr_byte_capacity(version, ecl):
    header = 4 + (8 if version <= 9 else 16)
    return (_qr_data_codewords(version, ecl) * 8 - header) // 8


def _qr_format_bits(ecl, mask):
    data = (_QR_ECL_BITS[ecl] << 3) | mask
    rem = data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    return ((data << 10) | (rem & 0x3FF)) ^ 0x5412


def _qr_version_bits(version):
    rem = version << 12
    for i in range(5, -1, -1):
        if rem & (1 << (i + 12)):
            rem ^= 0x1F25 << i
    return (version << 12) | (rem & 0xFFF)


def _qr_mask_bit(mask, r, c):
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _qr_build_function_patterns(version):
    """返回 (mod, fn)：函数图形已画好，格式/版本区已预留。"""
    size = 17 + 4 * version
    mod = [[0] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                on = (0 <= dr <= 6 and 0 <= dc <= 6 and
                      (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)))
                mod[r][c] = 1 if on else 0
                fn[r][c] = True

    finder(0, 0)
    finder(0, size - 7)
    finder(size - 7, 0)

    # 定位（timing）图形
    for i in range(8, size - 8):
        v = 1 if i % 2 == 0 else 0
        mod[6][i] = v
        fn[6][i] = True
        mod[i][6] = v
        fn[i][6] = True

    # 校正（alignment）图形
    pos = _QR_ALIGN[version]
    for r0 in pos:
        for c0 in pos:
            if (r0, c0) in ((6, 6), (6, size - 7), (size - 7, 6)):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    r, c = r0 + dr, c0 + dc
                    on = max(abs(dr), abs(dc)) != 1
                    mod[r][c] = 1 if on else 0
                    fn[r][c] = True

    # 固定的暗模块
    mod[size - 8][8] = 1
    fn[size - 8][8] = True

    # 预留格式信息区
    for r, c in _qr_format_pos_1():
        fn[r][c] = True
    for r, c in _qr_format_pos_2(size):
        fn[r][c] = True

    # 预留版本信息区
    if version >= 7:
        for r, c in _qr_version_pos(size):
            fn[r][c] = True

    return mod, fn


def _qr_format_pos_1():
    return [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]


def _qr_format_pos_2(size):
    return [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]


def _qr_version_pos(size):
    a = [(size - 11 + i % 3, i // 3) for i in range(18)]
    b = [(i // 3, size - 11 + i % 3) for i in range(18)]
    return a + b


def _qr_penalty(m):
    size = len(m)
    p = 0
    # 规则 1：连续同色 5 个以上
    for r in range(size):
        run = 1
        for c in range(1, size):
            if m[r][c] == m[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    p += 3 + (run - 5)
                run = 1
        if run >= 5:
            p += 3 + (run - 5)
    for c in range(size):
        run = 1
        for r in range(1, size):
            if m[r][c] == m[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    p += 3 + (run - 5)
                run = 1
        if run >= 5:
            p += 3 + (run - 5)
    # 规则 2：2x2 同色块
    for r in range(size - 1):
        row0, row1 = m[r], m[r + 1]
        for c in range(size - 1):
            if row0[c] == row0[c + 1] == row1[c] == row1[c + 1]:
                p += 3
    # 规则 3：类似定位图形的 1011101 0000 / 0000 1011101
    pat_a = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    pat_b = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(size):
        row = m[r]
        for c in range(size - 10):
            seg = row[c:c + 11]
            if seg == pat_a or seg == pat_b:
                p += 40
    for c in range(size):
        for r in range(size - 10):
            seg = [m[r + k][c] for k in range(11)]
            if seg == pat_a or seg == pat_b:
                p += 40
    # 规则 4：黑白比例偏离
    dark = sum(sum(row) for row in m)
    total = size * size
    p += 10 * int(abs(dark * 100.0 / total - 50) // 5)
    return p


def qr_encode(data, ecl="M", min_version=1):
    """返回 (matrix, version, mask)。matrix 为 0/1 的二维列表。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    if ecl not in _QR_BLOCKS[1]:
        raise ValueError("ecl must be L/M/Q/H")

    version = None
    for v in range(max(1, min_version), 11):
        if len(data) <= _qr_byte_capacity(v, ecl):
            version = v
            break
    if version is None:
        raise ValueError(
            "内容过长（%d 字节），超出版本 10 / %s 级容量" % (len(data), ecl))

    groups = _QR_BLOCKS[version][ecl]
    total_bits = _qr_data_codewords(version, ecl) * 8

    # ---- 位流 ----
    bits = []

    def put(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)
    put(len(data), 8 if version <= 9 else 16)
    for b in data:
        put(b, 8)
    for _ in range(min(4, total_bits - len(bits))):
        bits.append(0)
    while len(bits) % 8:
        bits.append(0)
    cw = [int("".join(str(x) for x in bits[i:i + 8]), 2)
          for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(cw) < total_bits // 8:
        cw.append(pad[len(cw) % 2])

    # ---- 分块 + 纠错 ----
    blocks, idx = [], 0
    for nb, dlen, _ in groups:
        for _ in range(nb):
            blocks.append(cw[idx:idx + dlen])
            idx += dlen
    ecc_len = groups[0][2]
    eccs = [_rs_remainder(b, ecc_len) for b in blocks]

    # ---- 交织 ----
    final = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                final.append(b[i])
    for i in range(ecc_len):
        for e in eccs:
            final.append(e[i])

    codeword_bits = []
    for b in final:
        for i in range(7, -1, -1):
            codeword_bits.append((b >> i) & 1)
    codeword_bits += [0] * _QR_REMAINDER[version]

    # ---- 填充数据 ----
    base_mod, fn = _qr_build_function_patterns(version)
    size = len(base_mod)
    pos = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col = 5
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not fn[r][c]:
                    base_mod[r][c] = codeword_bits[pos] if pos < len(codeword_bits) else 0
                    pos += 1
        upward = not upward
        col -= 2

    # ---- 选掩码 ----
    best = None
    for mask in range(8):
        m = [row[:] for row in base_mod]
        for r in range(size):
            for c in range(size):
                if not fn[r][c] and _qr_mask_bit(mask, r, c):
                    m[r][c] ^= 1
        fb = _qr_format_bits(ecl, mask)
        for i, (r, c) in enumerate(_qr_format_pos_1()):
            m[r][c] = (fb >> i) & 1
        for i, (r, c) in enumerate(_qr_format_pos_2(size)):
            m[r][c] = (fb >> i) & 1
        if version >= 7:
            vb = _qr_version_bits(version)
            for i, (r, c) in enumerate(_qr_version_pos(size)):
                m[r][c] = (vb >> i) & 1
        score = _qr_penalty(m)
        if best is None or score < best[0]:
            best = (score, mask, m)
    return best[2], version, best[1]


def qr_choose(text):
    """为文本挑选 (纠错等级, 版本)。优先 M，不够再降 L；仍不够返回 None。"""
    data = text.encode("utf-8") if isinstance(text, str) else text
    for ecl in ("M", "L"):
        for v in range(1, 11):
            if len(data) <= _qr_byte_capacity(v, ecl):
                return ecl, v
    return None


def qr_svg(text, px=260, margin=4, dark="#0b0f19", light="#ffffff", ecl=None):
    """把文本编码为二维码并返回 SVG 字符串。ecl 为 None 时自动选等级。"""
    if ecl is None:
        picked = qr_choose(text)
        if picked is None:
            raise ValueError("内容过长，无法生成二维码")
        ecl = picked[0]
    matrix, _, _ = qr_encode(text, ecl=ecl)
    n = len(matrix)
    total = n + margin * 2
    parts = []
    for r in range(n):
        c = 0
        row = matrix[r]
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                x = start + margin
                y = r + margin
                w = c - start
                parts.append("M%d %dh%dv1h-%dz" % (x, y, w, w))
            else:
                c += 1
    path = "".join(parts)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" '
        'width="%d" height="%d" shape-rendering="crispEdges" role="img" '
        'aria-label="QR code"><rect width="100%%" height="100%%" fill="%s"/>'
        '<path d="%s" fill="%s"/></svg>'
        % (total, total, px, px, light, path, dark)
    )


# =============================================================================
#  X25519：从 Reality 私钥推导公钥（纯 Python，RFC 7748）
# =============================================================================

_P25519 = 2 ** 255 - 19
_A24 = 121665


def x25519_public(private_bytes):
    """输入 32 字节私钥，输出 32 字节公钥（字节点序为小端，与 RFC 7748 一致）。"""
    if len(private_bytes) != 32:
        raise ValueError("私钥必须是 32 字节")
    k = bytearray(private_bytes)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    scalar = int.from_bytes(k, "little")
    x1 = 9
    x2, z2 = 1, 0
    x3, z3 = x1, 1
    swap = 0
    for t in range(254, -1, -1):
        kt = (scalar >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % _P25519
        aa = a * a % _P25519
        b = (x2 - z2) % _P25519
        bb = b * b % _P25519
        e = (aa - bb) % _P25519
        c = (x3 + z3) % _P25519
        d = (x3 - z3) % _P25519
        da = d * a % _P25519
        cb = c * b % _P25519
        x3 = (da + cb) % _P25519
        x3 = x3 * x3 % _P25519
        z3 = (da - cb) % _P25519
        z3 = x1 * (z3 * z3 % _P25519) % _P25519
        x2 = aa * bb % _P25519
        z2 = e * (aa + _A24 * e) % _P25519
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    return (x2 * pow(z2, _P25519 - 2, _P25519) % _P25519).to_bytes(32, "little")


def b64u_decode(s):
    if not s:
        raise ValueError("空密钥")
    s = s.strip().replace("-", "+").replace("_", "/")
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s, validate=True)


def b64u_encode(b):
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


_PUBKEY_CACHE = {}


def reality_public_key(private_b64):
    """把 Reality 配置里的 privateKey(base64url) 转成客户端要的 pbk。"""
    if not private_b64:
        raise ValueError("配置里没有 privateKey")
    if private_b64 in _PUBKEY_CACHE:
        return _PUBKEY_CACHE[private_b64]
    raw = b64u_decode(private_b64)
    pub = b64u_encode(x25519_public(raw))
    _PUBKEY_CACHE[private_b64] = pub
    return pub


# =============================================================================
#  通用工具
# =============================================================================

def now_ts():
    return time.time()


def run_cmd(args, timeout=10):
    """执行命令，返回 (returncode, stdout, stderr)，不抛异常。"""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "command not found: %s" % args[0]
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def read_text(path, default=""):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return default


def human_bytes(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1024 or unit == "PB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f PB" % n


def parse_kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def system_info():
    """采集主机静态信息（带缓存，几乎不变）。"""
    info = {
        "hostname": socket.gethostname(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "python": platform.python_version(),
    }
    os_name = "Linux"
    try:
        rel = {}
        for line in read_text("/etc/os-release").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                rel[k] = v.strip().strip('"')
        os_name = rel.get("PRETTY_NAME") or rel.get("NAME") or "Linux"
    except Exception:  # noqa: BLE001
        pass
    info["os"] = os_name
    return info


def read_meminfo():
    data = {}
    for line in read_text("/proc/meminfo").splitlines():
        parts = line.split(":")
        if len(parts) == 2:
            key = parts[0].strip()
            val = parts[1].strip().split()
            if val:
                try:
                    data[key] = int(val[0]) * 1024
                except ValueError:
                    pass
    return data


def read_uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except Exception:  # noqa: BLE001
        return 0.0


def read_net_counters():
    rx = tx = 0
    for line in read_text("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        if name.strip() == "lo":
            continue
        f = rest.split()
        if len(f) >= 9:
            try:
                rx += int(f[0])
                tx += int(f[8])
            except ValueError:
                pass
    return rx, tx


# =============================================================================
#  指标采样线程（CPU / 网速）
# =============================================================================

class Sampler(threading.Thread):
    daemon = True

    def __init__(self, mock=False, interval=2.0):
        threading.Thread.__init__(self, name="sampler")
        self.mock = mock
        self.interval = interval
        self.lock = threading.Lock()
        self.cpu_pct = 0.0
        self.net_rx = 0
        self.net_tx = 0
        self.rx_rate = 0.0
        self.tx_rate = 0.0
        self._prev = None

    def _read_cpu(self):
        line = read_text("/proc/stat").splitlines()
        if not line:
            return None
        f = line[0].split()
        if len(f) < 8:
            return None
        vals = [int(x) for x in f[1:8]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        return total, idle

    def run(self):
        while True:
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(self.interval)

    def _tick(self):
        if self.mock:
            import random
            with self.lock:
                self.cpu_pct = round(random.uniform(0.4, 6.5), 1)
                self.rx_rate = random.uniform(20e3, 900e3)
                self.tx_rate = random.uniform(10e3, 400e3)
                self.net_rx += random.randint(1000, 900000)
                self.net_tx += random.randint(800, 400000)
            return
        cpu = self._read_cpu()
        rx, tx = read_net_counters()
        now = time.time()
        with self.lock:
            if self._prev:
                pt, pi, prx, ptx, pnow = self._prev
                dt = max(1e-6, now - pnow)
                if cpu and cpu[0] > pt:
                    busy = (cpu[0] - pt) - (cpu[1] - pi)
                    self.cpu_pct = round(100.0 * busy / (cpu[0] - pt), 1)
                self.rx_rate = max(0.0, (rx - prx) / dt)
                self.tx_rate = max(0.0, (tx - ptx) / dt)
            if cpu:
                self._prev = (cpu[0], cpu[1], rx, tx, now)
            self.net_rx = rx
            self.net_tx = tx

    def snapshot(self):
        with self.lock:
            return {
                "cpu_pct": self.cpu_pct,
                "rx_rate": self.rx_rate,
                "tx_rate": self.tx_rate,
                "net_rx": self.net_rx,
                "net_tx": self.net_tx,
            }


# =============================================================================
#  Xray 服务状态
# =============================================================================

class Controller(object):
    def __init__(self, unit="xray", config_path="/usr/local/etc/xray/config.json",
                 mock=False):
        self.unit = unit
        self.config_path = config_path
        self.mock = mock
        self.mock_active = True
        self.mock_started = time.time() - 3600 * 5 - 1234

    # ---- systemctl 封装 ----
    def status(self):
        if self.mock:
            up = time.time() - self.mock_started
            return {
                "active": self.mock_active,
                "state": "active" if self.mock_active else "inactive",
                "sub": "running" if self.mock_active else "dead",
                "enabled": True,
                "pid": 4321 if self.mock_active else 0,
                "uptime": up if self.mock_active else 0,
                "started": self.mock_started if self.mock_active else 0,
                "mem_bytes": 38 * 1024 * 1024 if self.mock_active else 0,
                "restarts": 0,
                "version": "24.9.30 (mock)",
            }

        _, out, _ = run_cmd(["systemctl", "is-active", self.unit])
        state = out.strip() if out else "unknown"
        _, enabled, _ = run_cmd(["systemctl", "is-enabled", self.unit])
        _, show, _ = run_cmd([
            "systemctl", "show", self.unit,
            "-p", "ActiveState", "-p", "SubState", "-p", "MainPID",
            "-p", "ExecMainStartTimestampMonotonic", "-p", "NRestarts",
            "-p", "MemoryCurrent",
        ])
        kv = parse_kv(show)
        pid = int(kv.get("MainPID", "0") or 0)
        uptime = 0.0
        mono = kv.get("ExecMainStartTimestampMonotonic", "")
        if mono.isdigit() and int(mono) > 0:
            uptime = max(0.0, read_uptime() - int(mono) / 1e6)
        mem = kv.get("MemoryCurrent", "")
        try:
            mem_bytes = int(mem) if mem.isdigit() else 0
        except ValueError:
            mem_bytes = 0
        if not mem_bytes and pid:
            stat = read_text("/proc/%d/status" % pid)
            for line in stat.splitlines():
                if line.startswith("VmRSS:"):
                    try:
                        mem_bytes = int(line.split()[1]) * 1024
                    except (ValueError, IndexError):
                        pass
        restarts = 0
        try:
            restarts = int(kv.get("NRestarts", "0") or 0)
        except ValueError:
            pass
        ts = time.time()
        return {
            "active": state == "active",
            "state": kv.get("ActiveState", state),
            "sub": kv.get("SubState", ""),
            "enabled": enabled.strip() == "enabled",
            "pid": pid,
            "uptime": uptime if state == "active" else 0,
            "started": (ts - uptime) if state == "active" else 0,
            "mem_bytes": mem_bytes,
            "restarts": restarts,
            "version": self.xray_version(),
        }

    _version_cache = None

    def xray_version(self):
        if self.mock:
            return "24.9.30 (mock)"
        if self._version_cache:
            return self._version_cache
        rc, out, _ = run_cmd(["xray", "version"], timeout=8)
        v = ""
        if rc == 0 and out:
            v = out.splitlines()[0].strip()
        self._version_cache = v or "未知"
        return self._version_cache

    def action(self, name):
        allowed = {"start": "start", "stop": "stop", "restart": "restart"}
        if name not in allowed:
            raise ValueError("不允许的操作")
        if self.mock:
            time.sleep(0.4)
            if name == "stop":
                self.mock_active = False
            elif name == "start":
                self.mock_active = True
                self.mock_started = time.time()
            elif name == "restart":
                self.mock_active = True
                self.mock_started = time.time()
            return "已执行（演示模式）"
        rc, out, err = run_cmd(["systemctl", allowed[name], self.unit], timeout=30)
        if rc != 0:
            raise RuntimeError(err or out or "systemctl 返回 %d" % rc)
        return out or "已执行"

    # ---- 日志 ----
    def logs(self, lines=200):
        if self.mock:
            return self._mock_logs(lines)
        rc, out, err = run_cmd([
            "journalctl", "-u", self.unit, "-n", str(lines),
            "--no-pager", "-o", "short-iso",
        ], timeout=12)
        if rc == 0 and out:
            return out.splitlines()
        # 回退到日志文件
        for path in ("/var/log/xray/error.log", "/var/log/xray/access.log"):
            txt = read_text(path)
            if txt:
                return txt.splitlines()[-lines:]
        return ["(无法读取日志: %s)" % (err or "journalctl 不可用")]

    def _mock_logs(self, lines):
        import random
        base = time.time() - 600
        msgs = [
            "Xray 24.9.30 started",
            "transport/internet/tcp: listening TCP on 0.0.0.0:443",
            "transport/internet/tls: creating TLS config for www.microsoft.com",
            "from tcp:203.0.113.77:52114 accepted tcp:www.google.com:443 [inbound-443 >> direct]",
            "from tcp:203.0.113.77:52118 accepted tcp:github.com:443 [inbound-443 >> direct]",
            "health check: direct dial ok in 42ms",
        ]
        out = []
        for i in range(min(lines, 120)):
            t = datetime.fromtimestamp(base + i * 4.7).strftime("%Y-%m-%dT%H:%M:%S%z")
            out.append("%s vps xray[4321]: %s" % (t, random.choice(msgs)))
        return out[-lines:]

    # ---- 端口监听 ----
    def listening_ports(self, ports):
        if self.mock:
            return [{"port": p, "listening": True} for p in ports]
        result = []
        raw = read_text("/proc/net/tcp") + read_text("/proc/net/tcp6")
        listening = set()
        for line in raw.splitlines()[1:]:
            f = line.split()
            if len(f) > 3 and f[3] == "0A":  # 0A = LISTEN
                try:
                    listening.add(int(f[1].split(":")[1], 16))
                except (ValueError, IndexError):
                    pass
        for p in ports:
            result.append({"port": p, "listening": p in listening})
        return result


# =============================================================================
#  读取 Xray 配置 -> 生成分享链接
# =============================================================================

def load_xray_config(path):
    txt = read_text(path)
    if not txt:
        raise IOError("读取不到配置文件: %s" % path)
    # 允许带注释的配置（Xray 支持 // 与 /* */）
    txt = re.sub(r"/\*.*?\*/", "", txt, flags=re.S)
    txt = re.sub(r"(?m)^\s*//.*$", "", txt)
    return json.loads(txt)


def build_nodes(cfg, address, config_path):
    """从配置生成可导入的分享链接列表。"""
    nodes = []
    for idx, inb in enumerate(cfg.get("inbounds", []) or []):
        proto = inb.get("protocol", "")
        port = inb.get("port")
        tag = inb.get("tag") or ""
        net = "tcp"
        ss = inb.get("streamSettings") or {}
        if not isinstance(ss, dict):
            ss = {}
        net = ss.get("network") or "tcp"
        security = ss.get("security") or "none"
        settings = inb.get("settings") or {}
        name_base = tag or ("%s-%s" % (proto, port or ""))

        try:
            if proto == "vless":
                clients = settings.get("clients") or []
                for ci, cl in enumerate(clients):
                    uid = cl.get("id") or ""
                    if not uid:
                        continue
                    flow = cl.get("flow") or ""
                    warn = ""
                    q = {"encryption": "none", "type": net, "security": security}
                    if flow:
                        q["flow"] = flow
                    if security == "reality":
                        rs = ss.get("realitySettings") or {}
                        sni = (rs.get("serverNames") or [""])[0] or \
                              (rs.get("dest") or "").split(":")[0]
                        sid = (rs.get("shortIds") or [""])[0]
                        try:
                            pbk = reality_public_key(rs.get("privateKey") or "")
                        except Exception as exc:  # noqa: BLE001
                            pbk = ""
                            warn = "无法从 privateKey 推导公钥：%s" % exc
                        q.update({"sni": sni, "fp": "chrome", "pbk": pbk, "sid": sid})
                    elif security == "tls":
                        ts = ss.get("tlsSettings") or {}
                        q.update({"sni": ts.get("serverName") or (ts.get("serverNames") or [""])[0],
                                  "fp": "chrome", "alpn": ""})
                    if net == "ws":
                        ws = ss.get("wsSettings") or {}
                        q.update({"path": ws.get("path") or "/", "host": (ws.get("headers") or {}).get("Host", "")})
                    elif net == "grpc":
                        gs = ss.get("grpcSettings") or {}
                        q.update({"serviceName": gs.get("serviceName") or ""})
                    elif net == "xhttp":
                        xs = ss.get("xhttpSettings") or {}
                        q.update({"path": xs.get("path") or "/", "host": xs.get("host") or ""})
                    label = name_base if len(clients) == 1 else "%s-%d" % (name_base, ci + 1)
                    link = "vless://%s@%s:%s?%s#%s" % (
                        uid, address, port, urllib.parse.urlencode(
                            {k: v for k, v in q.items() if v != ""}),
                        urllib.parse.quote(label))
                    nodes.append({
                        "index": idx, "name": label, "protocol": "vless",
                        "security": security, "network": net, "address": address,
                        "port": port, "sni": q.get("sni", ""), "link": link,
                        "flow": flow, "warn": warn,
                    })
            elif proto == "vmess":
                for ci, cl in enumerate(settings.get("clients") or []):
                    uid = cl.get("id") or ""
                    if not uid:
                        continue
                    label = name_base if len(settings.get("clients") or []) == 1 else "%s-%d" % (name_base, ci + 1)
                    obj = {
                        "v": "2", "ps": label, "add": address, "port": str(port),
                        "id": uid, "aid": str(cl.get("alterId") or 0), "scy": "auto",
                        "net": net, "type": "none", "host": "", "path": "",
                        "tls": "tls" if security == "tls" else "", "sni": "",
                    }
                    if net == "ws":
                        ws = ss.get("wsSettings") or {}
                        obj["path"] = ws.get("path") or "/"
                        obj["host"] = (ws.get("headers") or {}).get("Host", "")
                    # 去掉空字段：客户端会按默认值处理，但能显著缩短链接（二维码有 271 字节上限）
                    for k in ("host", "path", "sni"):
                        if not obj.get(k):
                            obj.pop(k, None)
                    link = "vmess://" + base64.b64encode(
                        json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")
                    nodes.append({
                        "index": idx, "name": label, "protocol": "vmess",
                        "security": security, "network": net, "address": address,
                        "port": port, "sni": "", "link": link, "flow": "",
                    })
            elif proto == "trojan":
                for ci, cl in enumerate(settings.get("clients") or []):
                    pwd = cl.get("password") or ""
                    if not pwd:
                        continue
                    label = name_base if len(settings.get("clients") or []) == 1 else "%s-%d" % (name_base, ci + 1)
                    ts = ss.get("tlsSettings") or {}
                    q = {"security": "tls", "type": net,
                         "sni": ts.get("serverName") or ""}
                    if net == "ws":
                        ws = ss.get("wsSettings") or {}
                        q.update({"path": ws.get("path") or "/",
                                  "host": (ws.get("headers") or {}).get("Host", "")})
                    link = "trojan://%s@%s:%s?%s#%s" % (
                        urllib.parse.quote(pwd, safe=""), address, port,
                        urllib.parse.urlencode({k: v for k, v in q.items() if v}),
                        urllib.parse.quote(label))
                    nodes.append({
                        "index": idx, "name": label, "protocol": "trojan",
                        "security": security, "network": net, "address": address,
                        "port": port, "sni": q.get("sni", ""), "link": link, "flow": "",
                    })
            elif proto == "shadowsocks":
                method = settings.get("method") or ""
                pwd = settings.get("password") or ""
                if method and pwd:
                    userinfo = base64.urlsafe_b64encode(
                        ("%s:%s" % (method, pwd)).encode("utf-8")).decode("ascii").rstrip("=")
                    link = "ss://%s@%s:%s#%s" % (
                        userinfo, address, port, urllib.parse.quote(name_base))
                    nodes.append({
                        "index": idx, "name": name_base, "protocol": "shadowsocks",
                        "security": "none", "network": "tcp", "address": address,
                        "port": port, "sni": "", "link": link, "flow": "",
                    })
        except Exception as exc:  # noqa: BLE001
            nodes.append({"error": "解析 inbound #%d 失败: %s" % (idx, exc), "index": idx})
    # 补充二维码可用性
    for n in nodes:
        if n.get("link"):
            picked = qr_choose(n["link"])
            n["qr"] = picked is not None
            n["qr_version"] = picked[1] if picked else 0
            n["qr_ecl"] = picked[0] if picked else ""
            n["link_len"] = len(n["link"].encode("utf-8"))
    return nodes


def detect_address(mock=False):
    """探测本机对外地址。云服务器的公网 IP 常常是 NAT 映射，
    网卡上只有私网地址，所以优先向外部服务询问，失败再退回本地路由探测。"""
    if mock:
        return "203.0.113.10"
    import urllib.request as _urlreq
    for endpoint in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            with _urlreq.urlopen(endpoint, timeout=3) as resp:
                ip = resp.read(64).decode("ascii", "ignore").strip()
            if re.match(r"^\d{1,3}(?:\.\d{1,3}){3}$", ip):
                return ip
        except Exception:  # noqa: BLE001
            continue
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def mock_config():
    """演示模式：造一份和真实 Reality 节点一样的配置。"""
    priv = b64u_encode(secrets.token_bytes(32))
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [{
            "tag": "reality-443",
            "listen": "0.0.0.0",
            "port": 443,
            "protocol": "vless",
            "settings": {
                "clients": [{
                    "id": "123e4567-e89b-12d3-a456-426614174000",
                    "flow": "xtls-rprx-vision",
                    "email": "me@example.com",
                }],
                "decryption": "none",
            },
            "streamSettings": {
                "network": "tcp",
                "security": "reality",
                "realitySettings": {
                    "show": False,
                    "dest": "www.microsoft.com:443",
                    "xver": 0,
                    "serverNames": ["www.microsoft.com"],
                    "privateKey": priv,
                    "shortIds": ["1a2b3c4d"],
                },
            },
        }],
        "outbounds": [{"protocol": "freedom", "tag": "direct"}],
    }


# =============================================================================
#  应用状态
# =============================================================================

class App(object):
    def __init__(self, opts):
        self.opts = opts
        self.mock = opts.mock
        self.ctrl = Controller(unit=opts.unit, config_path=opts.config, mock=opts.mock)
        self.sampler = Sampler(mock=opts.mock)
        self.address = opts.address or detect_address(opts.mock)
        self.info = system_info()
        self._cfg_cache = (0.0, None)
        self._fail_lock = threading.Lock()
        self._fails = {}
        self._action_lock = threading.Lock()
        self._mock_cfg = mock_config() if opts.mock else None
        self.token = self._load_token()
        self.session_value = hashlib.sha256(self.token.encode("utf-8")).hexdigest()

    def _load_token(self):
        """读取/生成自动登录令牌（供本地脚本免密码打开面板）。"""
        path = getattr(self.opts, "token_file", "") or ""
        if path:
            try:
                with io.open(path, "r", encoding="utf-8") as f:
                    tok = f.read().strip()
                if len(tok) >= 16:
                    return tok
            except OSError:
                pass
            tok = secrets.token_urlsafe(24)
            try:
                with io.open(path, "w", encoding="utf-8") as f:
                    f.write(tok + "\n")
                os.chmod(path, 0o600)
            except OSError:
                pass
            return tok
        return secrets.token_urlsafe(24)

    # ---- 配置读取（按 mtime 缓存） ----
    def config(self):
        if self.mock:
            return self._mock_cfg
        try:
            mtime = os.path.getmtime(self.opts.config)
        except OSError as exc:
            raise IOError("配置文件不存在: %s (%s)" % (self.opts.config, exc))
        if self._cfg_cache[1] is not None and self._cfg_cache[0] == mtime:
            return self._cfg_cache[1]
        cfg = load_xray_config(self.opts.config)
        self._cfg_cache = (mtime, cfg)
        return cfg

    def nodes(self):
        return build_nodes(self.config(), self.address, self.opts.config)

    def inbound_ports(self):
        try:
            return [i.get("port") for i in self.config().get("inbounds", [])
                    if isinstance(i.get("port"), int)]
        except Exception:  # noqa: BLE001
            return []

    # ---- 认证失败计数 ----
    def note_fail(self, ip):
        with self._fail_lock:
            now = time.time()
            lst = [t for t in self._fails.get(ip, []) if now - t < 60.0]
            lst.append(now)
            self._fails[ip] = lst
            if len(self._fails) > 5000:
                self._fails.clear()
            return len(lst)

    def locked(self, ip):
        with self._fail_lock:
            now = time.time()
            lst = [t for t in self._fails.get(ip, []) if now - t < 60.0]
            return len(lst) >= 8

    def do_action(self, name):
        with self._action_lock:
            return self.ctrl.action(name)

    # ---- 状态聚合 ----
    def status(self):
        st = self.ctrl.status()
        mem = read_meminfo()
        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", 0)
        used = max(0, total - avail)
        swap_total = mem.get("SwapTotal", 0)
        swap_free = mem.get("SwapFree", 0)
        try:
            du = shutil.disk_usage("/")
            disk = {"total": du.total, "used": du.used, "free": du.free}
        except OSError:
            disk = {"total": 0, "used": 0, "free": 0}
        try:
            load = list(os.getloadavg())
        except (OSError, AttributeError):
            load = [0.0, 0.0, 0.0]
        snap = self.sampler.snapshot()
        ports = self.ctrl.listening_ports(self.inbound_ports())
        return {
            "ok": True,
            "mock": self.mock,
            "service": st,
            "system": {
                "hostname": self.info["hostname"],
                "os": self.info["os"],
                "kernel": self.info["kernel"],
                "arch": self.info["arch"],
                "uptime": read_uptime(),
                "load": load,
                "cpu_pct": snap["cpu_pct"],
                "mem_total": total,
                "mem_used": used,
                "mem_avail": avail,
                "swap_total": swap_total,
                "swap_used": max(0, swap_total - swap_free),
                "disk": disk,
                "net_rx": snap["net_rx"],
                "net_tx": snap["net_tx"],
                "rx_rate": snap["rx_rate"],
                "tx_rate": snap["tx_rate"],
            },
            "ports": ports,
            "ts": time.time(),
        }


# =============================================================================
#  HTTP 服务
# =============================================================================

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "xray-panel/" + VERSION

    # ---- 基础响应 ----
    def log_message(self, fmt, *args):
        if getattr(APP.opts, "quiet", False):
            return
        try:
            sys.stderr.write("[%s] %s\n" % (
                datetime.now().strftime("%H:%M:%S"), fmt % args))
        except Exception:  # noqa: BLE001
            pass

    def _headers(self, code, length, ctype, csp=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if csp:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
                "form-action 'none'; frame-ancestors 'none'")
        self.end_headers()

    def _send(self, code, body, ctype="application/json; charset=utf-8", csp=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        try:
            self._headers(code, len(data), ctype, csp)
            if self.command != "HEAD":
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _deny(self, too_many=False):
        code = 429 if too_many else 401
        body = json.dumps({"ok": False, "error": "密码错误次数过多，请稍后再试"
                           if too_many else "需要登录"}, ensure_ascii=False)
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if not too_many:
            self.send_header("WWW-Authenticate", 'Basic realm="xray-panel", charset="UTF-8"')
        else:
            self.send_header("Retry-After", "60")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- 认证 ----
    def _cookie_ok(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() == "panel_auth":
                    return hmac.compare_digest(
                        v.strip().encode("utf-8"),
                        APP.session_value.encode("utf-8"))
        return False

    def _autologin(self, query):
        tok = (query.get("token") or [""])[0].strip()
        if not tok or not hmac.compare_digest(tok.encode("utf-8"), APP.token.encode("utf-8")):
            self._json({"ok": False, "error": "invalid token"}, 401)
            return
        cookie = ("panel_auth=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=86400"
                  % APP.session_value)
        try:
            self.send_response(302)
            self.send_header("Set-Cookie", cookie)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authorized(self):
        ip = self.client_address[0]
        if APP.locked(ip):
            return None  # 被限速
        if self._cookie_ok():
            return True
        hdr = self.headers.get("Authorization") or ""
        if not hdr.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(hdr[6:].strip()).decode("utf-8")
        except Exception:  # noqa: BLE001
            return False
        if ":" not in raw:
            return False
        user, pwd = raw.split(":", 1)
        ok = (hmac.compare_digest(user.encode("utf-8"), APP.opts.user.encode("utf-8"))
              and hmac.compare_digest(pwd.encode("utf-8"), APP.opts.password.encode("utf-8")))
        if not ok:
            APP.note_fail(ip)
            time.sleep(0.25)
        return ok

    def _gate(self):
        res = self._authorized()
        if res is True:
            return True
        self._deny(too_many=(res is None))
        return False

    # ---- 路由 ----
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/healthz":
            self._json({"ok": True, "version": VERSION})
            return
        if path == "/autologin":
            self._autologin(query)
            return
        if not self._gate():
            return
        try:
            if path in ("/", "/index.html"):
                self._send(200, PAGE_HTML, "text/html; charset=utf-8", csp=True)
            elif path == "/api/status":
                self._json(APP.status())
            elif path == "/api/meta":
                self._json({
                    "ok": True, "version": VERSION, "unit": APP.opts.unit,
                    "mock": APP.mock, "address": APP.address,
                    "config": APP.opts.config, "tls": bool(APP.opts.tls_cert),
                })
            elif path == "/api/logs":
                try:
                    n = int((query.get("n") or ["200"])[0])
                except ValueError:
                    n = 200
                n = max(20, min(2000, n))
                self._json({"ok": True, "lines": APP.ctrl.logs(n), "ts": time.time()})
            elif path == "/api/nodes":
                try:
                    nodes = APP.nodes()
                    self._json({"ok": True, "nodes": nodes, "address": APP.address})
                except Exception as exc:  # noqa: BLE001
                    self._json({"ok": False, "error": str(exc), "nodes": []}, 200)
            elif path == "/api/qr.svg":
                self._qr(query)
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": "内部错误: %s" % exc}, 500)

    def _qr(self, query):
        try:
            idx = int((query.get("i") or ["0"])[0])
        except ValueError:
            idx = 0
        try:
            nodes = [n for n in APP.nodes() if n.get("link")]
            if not nodes or idx < 0 or idx >= len(nodes):
                self._json({"ok": False, "error": "没有可用的节点"}, 404)
                return
            link = nodes[idx]["link"]
            svg = qr_svg(link, px=240, dark="#0b0f19", light="#ffffff")
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 200)
            return
        self._send(200, svg, "image/svg+xml; charset=utf-8")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/action":
            self._json({"ok": False, "error": "not found"}, 404)
            return
        if not self._gate():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 4096:
                self._json({"ok": False, "error": "请求体不合法"}, 400)
                return
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            action = str(req.get("action") or "")
            msg = APP.do_action(action)
            self._json({"ok": True, "message": msg})
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)

    def do_HEAD(self):
        self.do_GET()


# =============================================================================
#  前端页面（单文件内联，无任何外部资源）
# =============================================================================

PAGE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>Xray 控制台</title>
<style>
:root{
  --bg:#070a11; --card:rgba(19,24,37,.72); --line:rgba(255,255,255,.07);
  --txt:#e6ebf5; --mut:#8b97ad; --brand:#6366f1; --cyan:#22d3ee;
  --ok:#34d399; --warn:#fbbf24; --err:#f87171; --radius:16px;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  min-height:100vh; color:var(--txt);
  font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  background:
    radial-gradient(900px 520px at 10% -12%, rgba(99,102,241,.20), transparent 62%),
    radial-gradient(820px 520px at 102% -6%, rgba(34,211,238,.13), transparent 58%),
    var(--bg);
  -webkit-font-smoothing:antialiased;
}
.wrap{max-width:1240px;margin:0 auto;padding:22px 20px 40px}
h1,h2{margin:0;font-weight:600}
.muted{color:var(--mut);font-size:12px}
.card{
  background:var(--card); border:1px solid var(--line); border-radius:var(--radius);
  backdrop-filter:blur(14px); -webkit-backdrop-filter:blur(14px);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.045), 0 24px 48px -30px rgba(0,0,0,.9);
}
/* ---------- 顶部 ---------- */
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:20px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:12px}
.logo{width:38px;height:38px;border-radius:11px;display:grid;place-items:center;
  background:linear-gradient(135deg,rgba(99,102,241,.9),rgba(34,211,238,.75));
  box-shadow:0 10px 26px -12px rgba(99,102,241,.9)}
.brand h1{font-size:17px;letter-spacing:.2px}
.brand .sub{margin-top:1px}
.topright{display:flex;align-items:center;gap:10px}
.badge{font-size:11px;padding:3px 9px;border-radius:999px;color:#fcd34d;
  background:rgba(251,191,36,.1);border:1px solid rgba(251,191,36,.28)}
.pill{display:inline-flex;align-items:center;gap:8px;padding:6px 13px;border-radius:999px;
  font-size:12px;font-weight:600;letter-spacing:.2px;transition:.25s}
.pill.on{color:#6ee7b7;background:rgba(52,211,153,.1);border:1px solid rgba(52,211,153,.26)}
.pill.off{color:#fca5a5;background:rgba(248,113,113,.1);border:1px solid rgba(248,113,113,.26)}
.pill.idle{color:#cbd5e1;background:rgba(148,163,184,.1);border:1px solid rgba(148,163,184,.22)}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.on .dot{animation:pulse 2.1s infinite}
@keyframes pulse{
  0%{box-shadow:0 0 0 0 rgba(52,211,153,.55)}
  70%{box-shadow:0 0 0 7px rgba(52,211,153,0)}
  100%{box-shadow:0 0 0 0 rgba(52,211,153,0)}
}
/* ---------- 统计卡 ---------- */
.stats{display:grid;grid-template-columns:repeat(6,1fr);gap:13px;margin-bottom:14px}
.stat{padding:15px 16px;border-radius:14px;background:var(--card);
  border:1px solid var(--line);backdrop-filter:blur(12px);
  transition:transform .18s,border-color .18s}
.stat:hover{transform:translateY(-2px);border-color:rgba(255,255,255,.14)}
.stat .label{display:block;font-size:11px;letter-spacing:.6px;text-transform:uppercase;
  color:var(--mut);margin-bottom:7px}
.stat .val{font-size:23px;font-weight:600;letter-spacing:-.3px;
  font-variant-numeric:tabular-nums;line-height:1.2}
.stat .sub{margin-top:5px;font-size:11.5px;color:var(--mut);font-variant-numeric:tabular-nums}
.stat .val.small{font-size:18px}
/* ---------- 控制条 ---------- */
.ctrl{display:flex;align-items:center;justify-content:space-between;gap:14px;
  padding:13px 16px;margin-bottom:14px;flex-wrap:wrap}
.ctrl-left{display:flex;gap:9px;flex-wrap:wrap}
.ctrl-right{display:flex;align-items:center;gap:14px}
.btn{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--line);
  background:rgba(255,255,255,.04);color:var(--txt);padding:9px 15px;border-radius:10px;
  font-size:13px;font-weight:500;cursor:pointer;transition:.16s;white-space:nowrap;font-family:inherit}
.btn:hover:not(:disabled){background:rgba(255,255,255,.09);border-color:rgba(255,255,255,.17)}
.btn:active:not(:disabled){transform:translateY(1px)}
.btn:disabled{opacity:.4;cursor:not-allowed}
.btn.primary{background:linear-gradient(135deg,#6366f1,#4f46e5);border-color:transparent;
  color:#fff;box-shadow:0 10px 22px -10px rgba(99,102,241,.85)}
.btn.primary:hover:not(:disabled){filter:brightness(1.08)}
.btn.danger{color:#fca5a5;background:rgba(248,113,113,.08);border-color:rgba(248,113,113,.24)}
.btn.danger:hover:not(:disabled){background:rgba(248,113,113,.16)}
.btn.sm{padding:6px 11px;font-size:12px;border-radius:8px}
.btn.busy{position:relative;color:transparent!important}
.btn.busy::after{content:"";position:absolute;width:14px;height:14px;border-radius:50%;
  border:2px solid rgba(255,255,255,.35);border-top-color:#fff;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.switch{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;color:var(--mut);cursor:pointer}
.switch input{accent-color:var(--brand);width:15px;height:15px;cursor:pointer}
/* ---------- 两栏 ---------- */
.two{display:grid;grid-template-columns:1.15fr .85fr;gap:14px;margin-bottom:14px;align-items:start}
.cardhead{display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:14px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.cardhead h2{font-size:13.5px;letter-spacing:.3px}
.tools{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.input{background:rgba(255,255,255,.045);border:1px solid var(--line);color:var(--txt);
  border-radius:8px;padding:6px 10px;font-size:12px;font-family:inherit;outline:none;transition:.16s}
.input:focus{border-color:rgba(99,102,241,.6);background:rgba(99,102,241,.08)}
.input::placeholder{color:#5b677d}
select.input{cursor:pointer}
/* ---------- 节点 ---------- */
.nodes{padding:16px}
.node{display:grid;grid-template-columns:1fr 170px;gap:20px;align-items:start}
.node + .node{margin-top:18px;padding-top:18px;border-top:1px solid var(--line)}
.nodehead{display:flex;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap}
.proto{font-size:10.5px;font-weight:700;letter-spacing:.7px;padding:3px 8px;border-radius:6px;
  background:rgba(99,102,241,.16);color:#a5b4fc;border:1px solid rgba(99,102,241,.3)}
.tag{font-size:10.5px;padding:3px 8px;border-radius:6px;letter-spacing:.4px}
.tag.ok{color:#6ee7b7;background:rgba(52,211,153,.1);border:1px solid rgba(52,211,153,.24)}
.tag.warn{color:#fcd34d;background:rgba(251,191,36,.1);border:1px solid rgba(251,191,36,.24)}
.nodename{font-size:13.5px;font-weight:600}
.kv{display:grid;grid-template-columns:1fr 1fr;gap:9px 16px;margin:0 0 14px}
.kv>div{min-width:0}
.kv dt{font-size:10.5px;letter-spacing:.5px;text-transform:uppercase;color:var(--mut);margin-bottom:2px}
.kv dd{margin:0;font-size:12.5px;font-variant-numeric:tabular-nums;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.linkrow{display:flex;gap:7px;margin-bottom:12px}
.linkrow input{flex:1;min-width:0;background:#05080e;border:1px solid var(--line);
  color:#9fb0c9;border-radius:9px;padding:8px 11px;font-size:11.5px;outline:none;
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.linkrow input:focus{border-color:rgba(99,102,241,.55)}
.qrwrap{display:flex;flex-direction:column;align-items:center;gap:8px}
.qr{width:170px;height:170px;border-radius:12px;background:#fff;padding:8px;
  box-shadow:0 12px 30px -16px rgba(0,0,0,.9)}
.qrwrap .hint{font-size:11px;color:var(--mut);margin:0;text-align:center}
.noqr{width:170px;height:170px;border-radius:12px;border:1px dashed rgba(255,255,255,.16);
  display:grid;place-items:center;text-align:center;padding:12px;font-size:11.5px;color:var(--mut)}
/* ---------- 日志 ---------- */
.logbox{height:404px;overflow:auto;margin:0;padding:12px 14px;background:#05080e;
  font:12px/1.7 ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
  border-radius:0 0 var(--radius) var(--radius);scrollbar-width:thin}
.logbox::-webkit-scrollbar{width:8px;height:8px}
.logbox::-webkit-scrollbar-thumb{background:rgba(255,255,255,.12);border-radius:8px}
.logline{white-space:pre-wrap;word-break:break-all;color:#93a3bb}
.logline.err{color:#fca5a5}
.logline.warn{color:#fcd34d}
.logline.ok{color:#6ee7b7}
.logempty{color:#4b5768;font-style:italic}
/* ---------- 系统信息 ---------- */
.kv-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--line);
  border-radius:0 0 var(--radius) var(--radius);overflow:hidden}
.kv-grid>div{background:rgba(12,16,25,.6);padding:12px 16px}
.kv-grid dt{font-size:10.5px;letter-spacing:.5px;text-transform:uppercase;color:var(--mut);margin-bottom:3px}
.kv-grid dd{margin:0;font-size:12.5px;font-variant-numeric:tabular-nums;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
footer{display:flex;justify-content:space-between;gap:14px;margin-top:18px;
  color:#5b677d;font-size:11.5px;flex-wrap:wrap}
/* ---------- Toast ---------- */
#toast{position:fixed;right:20px;bottom:20px;display:flex;flex-direction:column;gap:9px;
  z-index:99;max-width:min(360px,90vw)}
.toast{background:#151b28;border:1px solid rgba(255,255,255,.1);border-left:3px solid var(--ok);
  padding:11px 15px;border-radius:10px;font-size:12.5px;line-height:1.45;
  box-shadow:0 16px 36px -14px rgba(0,0,0,.9);animation:tin .22s ease}
.toast.err{border-left-color:var(--err)}
.toast.out{animation:tout .2s ease forwards}
@keyframes tin{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
@keyframes tout{to{opacity:0;transform:translateY(6px)}}
/* ---------- 响应式 ---------- */
@media(max-width:1100px){.stats{grid-template-columns:repeat(3,1fr)}
  .two{grid-template-columns:1fr}}
@media(max-width:760px){
  .wrap{padding:16px 14px 32px}
  .stats{grid-template-columns:repeat(2,1fr)}
  .node{grid-template-columns:1fr}
  .kv-grid{grid-template-columns:repeat(2,1fr)}
  .logbox{height:320px}
}
</style>
</head>
<body>
<div class="wrap">

  <header class="top">
    <div class="brand">
      <div class="logo" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2"
             stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 2 4 6v6c0 5 3.4 8.6 8 10 4.6-1.4 8-5 8-10V6l-8-4z"/>
          <path d="m9 12 2 2 4-4"/>
        </svg>
      </div>
      <div>
        <h1>Xray 控制台</h1>
        <div class="sub muted" id="brand-sub">正在连接…</div>
      </div>
    </div>
    <div class="topright">
      <span class="badge" id="mock-badge" hidden>演示模式</span>
      <div class="pill idle" id="pill"><span class="dot"></span><span id="pill-text">连接中</span></div>
    </div>
  </header>

  <section class="stats">
    <div class="stat">
      <span class="label">服务状态</span>
      <div class="val small" id="st-state">—</div>
      <div class="sub" id="st-state-sub">—</div>
    </div>
    <div class="stat">
      <span class="label">运行时长</span>
      <div class="val small" id="st-uptime">—</div>
      <div class="sub" id="st-uptime-sub">—</div>
    </div>
    <div class="stat">
      <span class="label">CPU</span>
      <div class="val" id="st-cpu">—</div>
      <div class="sub" id="st-cpu-sub">—</div>
    </div>
    <div class="stat">
      <span class="label">内存</span>
      <div class="val" id="st-mem">—</div>
      <div class="sub" id="st-mem-sub">—</div>
    </div>
    <div class="stat">
      <span class="label">磁盘</span>
      <div class="val" id="st-disk">—</div>
      <div class="sub" id="st-disk-sub">—</div>
    </div>
    <div class="stat">
      <span class="label">实时网速</span>
      <div class="val small" id="st-net">—</div>
      <div class="sub" id="st-net-sub">—</div>
    </div>
  </section>

  <section class="card ctrl">
    <div class="ctrl-left">
      <button class="btn primary" id="btn-start">启动</button>
      <button class="btn danger" id="btn-stop">停止</button>
      <button class="btn" id="btn-restart">重启</button>
    </div>
    <div class="ctrl-right">
      <label class="switch"><input type="checkbox" id="auto" checked><span>自动刷新</span></label>
      <span class="muted" id="updated">—</span>
    </div>
  </section>

  <section class="two">
    <div class="card">
      <div class="cardhead">
        <h2>节点信息</h2>
        <span class="muted" id="node-count"></span>
      </div>
      <div id="nodes" class="nodes">
        <div class="muted">正在读取配置…</div>
      </div>
    </div>

    <div class="card">
      <div class="cardhead">
        <h2>运行日志</h2>
        <div class="tools">
          <input class="input" id="log-filter" placeholder="过滤关键字" style="width:110px">
          <select class="input" id="log-lines">
            <option value="200">200 行</option>
            <option value="500" selected>500 行</option>
            <option value="1000">1000 行</option>
          </select>
          <button class="btn sm" id="btn-pause">暂停</button>
          <button class="btn sm" id="btn-clear">清空</button>
        </div>
      </div>
      <div id="logbox" class="logbox"></div>
    </div>
  </section>

  <section class="card">
    <div class="cardhead"><h2>服务器信息</h2><span class="muted" id="sys-mock"></span></div>
    <dl class="kv-grid" id="sysinfo"></dl>
  </section>

  <footer>
    <span id="foot-left">xray-panel</span>
    <span>请勿将面板直接暴露在公网；推荐 SSH 隧道或 HTTPS 反代访问</span>
  </footer>
</div>
<div id="toast"></div>

<script>
(function () {
  "use strict";
  var $ = function (s) { return document.querySelector(s); };
  var esc = function (s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };
  var state = { status: null, nodes: [], paused: false, busy: false, timer: 0, logTimer: 0, nodeTimer: 0 };

  function api(path, opts) {
    var o = Object.assign({ credentials: "same-origin", cache: "no-store" }, opts || {});
    return fetch(path, o).then(function (r) {
      if (!r.ok) { throw new Error("HTTP " + r.status); }
      return r.json();
    });
  }
  function fmtBytes(n) {
    n = Number(n) || 0;
    var u = ["B", "KB", "MB", "GB", "TB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n.toFixed(0) : n.toFixed(n >= 100 ? 0 : 1)) + " " + u[i];
  }
  function fmtDur(sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    var d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600),
        m = Math.floor(sec % 3600 / 60), s = sec % 60;
    if (d > 0) { return d + " 天 " + h + " 小时"; }
    if (h > 0) { return h + " 小时 " + m + " 分"; }
    if (m > 0) { return m + " 分 " + s + " 秒"; }
    return s + " 秒";
  }
  function pct(a, b) { return b > 0 ? (100 * a / b) : 0; }

  function toast(msg, kind) {
    var el = document.createElement("div");
    el.className = "toast" + (kind === "err" ? " err" : "");
    el.textContent = msg;
    $("#toast").appendChild(el);
    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () { el.remove(); }, 220);
    }, 3600);
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy") ? resolve() : reject(new Error("复制失败")); }
      catch (e) { reject(e); }
      finally { ta.remove(); }
    });
  }

  /* ---------------- 状态渲染 ---------------- */
  function renderStatus(d) {
    var svc = d.service || {}, sys = d.system || {};
    var on = !!svc.active;
    var pill = $("#pill");
    pill.className = "pill " + (on ? "on" : "off");
    $("#pill-text").textContent = on ? "运行中" : "已停止";

    $("#st-state").textContent = on ? "运行中" : "已停止";
    $("#st-state").style.color = on ? "var(--ok)" : "var(--err)";
    var pidTxt = on ? ("PID " + (svc.pid || "-")) : (svc.enabled ? "开机自启已启用" : "未设置开机自启");
    $("#st-state-sub").textContent = pidTxt;

    $("#st-uptime").textContent = on ? fmtDur(svc.uptime) : "—";
    $("#st-uptime-sub").textContent = svc.restarts ? ("已重启 " + svc.restarts + " 次") : (svc.version || "—");

    $("#st-cpu").textContent = (sys.cpu_pct !== undefined ? Number(sys.cpu_pct).toFixed(1) : "0.0") + "%";
    var ld = (sys.load || [0, 0, 0]).map(function (x) { return Number(x).toFixed(2); }).join(" / ");
    $("#st-cpu-sub").textContent = "负载 " + ld;

    var memPct = pct(sys.mem_used || 0, sys.mem_total || 0);
    $("#st-mem").textContent = memPct.toFixed(0) + "%";
    $("#st-mem-sub").textContent = fmtBytes(sys.mem_used) + " / " + fmtBytes(sys.mem_total);

    var diskPct = pct((sys.disk || {}).used || 0, (sys.disk || {}).total || 0);
    $("#st-disk").textContent = diskPct.toFixed(0) + "%";
    $("#st-disk-sub").textContent = fmtBytes((sys.disk || {}).free) + " 可用";

    $("#st-net").innerHTML = "↓ " + fmtBytes(sys.rx_rate) + "/s";
    $("#st-net-sub").textContent = "↑ " + fmtBytes(sys.tx_rate) + "/s · 累计 "
      + fmtBytes(sys.net_rx) + " / " + fmtBytes(sys.net_tx);

    $("#btn-start").disabled = on;
    $("#btn-stop").disabled = !on;
    $("#btn-restart").disabled = !on;

    // 系统信息
    var info = [
      ["主机名", sys.hostname], ["操作系统", sys.os], ["内核", sys.kernel], ["架构", sys.arch],
      ["系统运行", fmtDur(sys.uptime)], ["当前负载", ld],
      ["监听端口", (d.ports || []).map(function (p) {
        return p.port + (p.listening ? "" : "(未监听)");
      }).join(", ") || "—"],
      ["Xray 版本", svc.version || "—"]
    ];
    $("#sysinfo").innerHTML = info.map(function (kv) {
      return "<div><dt>" + esc(kv[0]) + "</dt><dd title=\"" + esc(kv[1]) + "\">" + esc(kv[1]) + "</dd></div>";
    }).join("");
    $("#updated").textContent = "更新于 " + new Date().toLocaleTimeString("zh-CN", { hour12: false });
  }

  /* ---------------- 节点渲染 ---------------- */
  var PROTO_LABEL = { vless: "VLESS", vmess: "VMess", trojan: "Trojan", shadowsocks: "SS" };

  function renderNodes(nodes) {
    var box = $("#nodes");
    if (!nodes || !nodes.length) {
      box.innerHTML = '<div class="muted">配置里没有找到可用的 inbound，请检查 Xray 配置文件。</div>';
      $("#node-count").textContent = "";
      return;
    }
    var real = nodes.filter(function (n) { return n.link; });
    $("#node-count").textContent = real.length + " 个节点";
    var vi = 0;
    box.innerHTML = nodes.map(function (n) {
      if (!n.link) {
        return '<div class="node"><div><div class="nodehead"><span class="tag warn">异常</span>' +
          esc(n.error || "未知错误") + "</div></div></div>";
      }
      var idx = vi++;
      var sec = (n.security || "none").toUpperCase();
      var qr = n.qr
        ? '<div class="qrwrap"><img class="qr" src="/api/qr.svg?i=' + idx + '" alt="节点二维码">' +
          '<p class="hint">手机扫码导入</p></div>'
        : '<div class="qrwrap"><div class="noqr">链接过长<br>无法放进二维码<br>' +
          '<br>手机端请复制链接<br>粘贴到客户端导入</div></div>';
      return '<div class="node">' +
        '<div>' +
          '<div class="nodehead">' +
            '<span class="proto">' + esc(PROTO_LABEL[n.protocol] || n.protocol) + "</span>" +
            '<span class="nodename">' + esc(n.name) + "</span>" +
            (sec !== "NONE" ? '<span class="tag ok">' + esc(sec) + "</span>" : "") +
            (n.network && n.network !== "tcp" ? '<span class="tag ok">' + esc(n.network.toUpperCase()) + "</span>" : "") +
            (n.warn ? '<span class="tag warn" title="' + esc(n.warn) + '">公钥未知</span>' : "") +
          "</div>" +
          (n.warn ? '<p class="muted" style="margin:-6px 0 10px">' + esc(n.warn) + "</p>" : "") +
          '<dl class="kv">' +
            "<div><dt>地址</dt><dd>" + esc(n.address) + "</dd></div>" +
            "<div><dt>端口</dt><dd>" + esc(n.port) + "</dd></div>" +
            "<div><dt>SNI / 伪装域名</dt><dd>" + esc(n.sni || "—") + "</dd></div>" +
            "<div><dt>链接长度</dt><dd>" + esc(n.link_len || 0) + " 字节</dd></div>" +
          "</dl>" +
          '<div class="linkrow">' +
            '<input readonly value="' + esc(n.link) + '" onclick="this.select()">' +
            '<button class="btn sm" data-copy="' + esc(n.link) + '">复制</button>' +
          "</div>" +
        "</div>" + qr +
      "</div>";
    }).join("");
  }

  /* ---------------- 日志 ---------------- */
  function lineClass(s) {
    if (/error|fail|refused|timeout|panic|fatal|reset by peer/i.test(s)) { return "err"; }
    if (/warn/i.test(s)) { return "warn"; }
    if (/started|listening|accepted/i.test(s)) { return "ok"; }
    return "";
  }
  function renderLogs(lines) {
    var box = $("#logbox");
    state.lastLines = lines || [];
    var filter = ($("#log-filter").value || "").trim().toLowerCase();
    var nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    var shown = (lines || []).filter(function (l) {
      return !filter || l.toLowerCase().indexOf(filter) !== -1;
    });
    if (!shown.length) {
      box.innerHTML = '<span class="logempty">暂无日志' + (filter ? "（已过滤）" : "") + "</span>";
      return;
    }
    box.innerHTML = shown.map(function (l) {
      var c = lineClass(l);
      return '<div class="logline' + (c ? " " + c : "") + '">' + esc(l) + "</div>";
    }).join("");
    if (nearBottom) { box.scrollTop = box.scrollHeight; }
  }

  /* ---------------- 轮询 ---------------- */
  function pollStatus() {
    return api("/api/status").then(function (d) {
      state.status = d;
      renderStatus(d);
      var sub = (d.system && d.system.hostname ? d.system.hostname + " · " : "") + "服务 " + (d.service || {}).state;
      $("#brand-sub").textContent = sub;
    }).catch(function (e) {
      $("#pill").className = "pill off";
      $("#pill-text").textContent = "连接失败";
      $("#brand-sub").textContent = "无法连接面板服务：" + e.message;
    });
  }
  function pollLogs() {
    if (state.paused || document.hidden) { return Promise.resolve(); }
    var n = $("#log-lines").value || "500";
    return api("/api/logs?n=" + encodeURIComponent(n)).then(function (d) {
      renderLogs(d.lines || []);
    }).catch(function () {});
  }
  function pollNodes() {
    return api("/api/nodes").then(function (d) {
      state.nodes = d.nodes || [];
      renderNodes(state.nodes);
      if (!d.ok && d.error) { toast("读取节点失败：" + d.error, "err"); }
    }).catch(function (e) {
      $("#nodes").innerHTML = '<div class="muted">读取节点失败：' + esc(e.message) + "</div>";
    });
  }

  /* ---------------- 操作 ---------------- */
  var LABELS = { start: "启动", stop: "停止", restart: "重启" };
  function act(name) {
    if (state.busy) { return; }
    if (name === "stop" && !window.confirm("确定要停止 Xray 服务吗？停止后所有代理连接都会中断。")) { return; }
    state.busy = true;
    var btn = $("#btn-" + name);
    btn.classList.add("busy");
    var all = [$("#btn-start"), $("#btn-stop"), $("#btn-restart")];
    all.forEach(function (b) { b.disabled = true; });
    api("/api/action", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: name })
    }).then(function (d) {
      if (d.ok) { toast(LABELS[name] + "成功"); } else { toast(LABELS[name] + "失败：" + d.error, "err"); }
    }).catch(function (e) {
      toast(LABELS[name] + "失败：" + e.message, "err");
    }).then(function () {
      setTimeout(function () {
        state.busy = false;
        btn.classList.remove("busy");
        pollStatus().then(pollLogs);
      }, 700);
    });
  }

  function startTimers() {
    clearInterval(state.timer); clearInterval(state.logTimer); clearInterval(state.nodeTimer);
    if (!$("#auto").checked) { return; }
    state.timer = setInterval(pollStatus, 3000);
    state.logTimer = setInterval(pollLogs, 4000);
    state.nodeTimer = setInterval(pollNodes, 30000);
  }

  /* ---------------- 事件绑定 ---------------- */
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-copy]");
    if (b) {
      copyText(b.getAttribute("data-copy")).then(function () {
        var old = b.textContent;
        b.textContent = "已复制";
        setTimeout(function () { b.textContent = old; }, 1400);
      }).catch(function () { toast("复制失败，请手动选中复制", "err"); });
    }
  });
  $("#btn-start").addEventListener("click", function () { act("start"); });
  $("#btn-stop").addEventListener("click", function () { act("stop"); });
  $("#btn-restart").addEventListener("click", function () { act("restart"); });
  $("#btn-pause").addEventListener("click", function () {
    state.paused = !state.paused;
    this.textContent = state.paused ? "继续" : "暂停";
    if (!state.paused) { pollLogs(); }
  });
  $("#btn-clear").addEventListener("click", function () {
    $("#logbox").innerHTML = '<span class="logempty">已清空</span>';
  });
  $("#auto").addEventListener("change", startTimers);
  $("#log-lines").addEventListener("change", pollLogs);
  $("#log-filter").addEventListener("input", function () {
    if (state.lastLines) { renderLogs(state.lastLines); }
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) { pollStatus(); pollLogs(); }
  });

  /* ---------------- 启动 ---------------- */
  api("/api/meta").then(function (m) {
    $("#foot-left").textContent = "xray-panel v" + m.version + " · 服务单元 " + m.unit;
    if (m.mock) { $("#mock-badge").hidden = false; $("#sys-mock").textContent = "演示数据，未连接真实服务"; }
  }).catch(function () {});
  pollStatus();
  pollNodes();
  pollLogs();
  startTimers();
})();
</script>
</body>
</html>
"""


# =============================================================================
#  入口
# =============================================================================

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Xray 控制面板（单文件、零依赖）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python3 xray-panel.py --port 8080 --password '你的密码'\n"
               "  python3 xray-panel.py --mock --port 8080 --password demo\n")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    p.add_argument("--user", default=os.environ.get("XRAY_PANEL_USER", "admin"),
                   help="登录用户名（默认 admin）")
    p.add_argument("--password", default=os.environ.get("XRAY_PANEL_PASSWORD", ""),
                   help="登录密码（留空则随机生成并打印）")
    p.add_argument("--password-file", default=os.environ.get("XRAY_PANEL_PASSWORD_FILE", ""),
                   help="从文件读取密码（取首行），可避免密码出现在 ps 中")
    p.add_argument("--token-file", default=os.environ.get("XRAY_PANEL_TOKEN_FILE", "/etc/xray-panel/token"),
                   help="自动登录令牌文件（首次启动自动生成）")
    p.add_argument("--unit", default=os.environ.get("XRAY_PANEL_UNIT", "xray"),
                   help="systemd 服务名（默认 xray）")
    p.add_argument("--config", default=os.environ.get(
        "XRAY_PANEL_CONFIG", "/usr/local/etc/xray/config.json"),
        help="Xray 配置文件路径")
    p.add_argument("--address", default="",
                   help="节点对外地址（默认自动探测本机出口 IP）")
    p.add_argument("--tls-cert", default="", help="HTTPS 证书路径（可选）")
    p.add_argument("--tls-key", default="", help="HTTPS 私钥路径（可选）")
    p.add_argument("--mock", action="store_true", help="演示模式：不调用 systemctl，用假数据")
    p.add_argument("--quiet", action="store_true", help="关闭访问日志")
    return p.parse_args(argv)


APP = None


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    global APP
    opts = parse_args(argv)

    if opts.password_file:
        try:
            with io.open(opts.password_file, "r", encoding="utf-8") as f:
                opts.password = f.readline().strip()
        except OSError as exc:
            sys.stderr.write("无法读取密码文件 %s: %s\n" % (opts.password_file, exc))
            sys.exit(2)
        if not opts.password:
            sys.stderr.write("密码文件为空: %s\n" % opts.password_file)
            sys.exit(2)

    if not opts.password:
        opts.password = secrets.token_urlsafe(12)
        generated = True
    else:
        generated = False

    if len(opts.password) < 8:
        sys.stderr.write("警告：密码较短（建议 12 位以上）\n")

    APP = App(opts)

    server_cls = PanelServer
    if ":" in opts.host:
        class PanelServerV6(PanelServer):
            address_family = socket.AF_INET6
        server_cls = PanelServerV6
    httpd = server_cls((opts.host, opts.port), Handler)

    scheme = "http"
    if opts.tls_cert and opts.tls_key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(opts.tls_cert, opts.tls_key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"

    APP.sampler.start()

    shown_host = opts.host
    if shown_host in ("0.0.0.0", "::"):
        shown_host = "127.0.0.1"

    print("=" * 62)
    print("  Xray 控制面板 v%s%s" % (VERSION, "  [演示模式]" if opts.mock else ""))
    print("=" * 62)
    print("  访问地址 : %s://%s:%d" % (scheme, shown_host, opts.port))
    print("  用户名   : %s" % opts.user)
    if generated:
        print("  密  码   : %s   <-- 随机生成，仅显示这一次" % opts.password)
    else:
        print("  密  码   : (你指定的密码)")
    print("  服务单元 : %s" % opts.unit)
    print("  配置文件 : %s" % opts.config)
    if opts.host in ("0.0.0.0", "::"):
        print("  " + "-" * 56)
        print("  注意：正在监听所有网卡。若必须公网访问，请务必：")
        print("        1) 使用长密码  2) 前置 Caddy/Nginx 做 HTTPS")
        print("        更安全的做法是保持 127.0.0.1 并用 SSH 隧道：")
        print("        ssh -L 8080:127.0.0.1:8080 root@你的服务器")
    print("=" * 62)
    print("  Ctrl+C 停止")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

