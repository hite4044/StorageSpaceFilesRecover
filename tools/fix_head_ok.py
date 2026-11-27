# -*- coding: utf-8 -*-
"""修复 tools/extract_session.py 中 head_ok 的非法原始字节。

文件里 b"..." 字面量中含有原始字节 ff d8 ff（jpg 魔数）和 1a 45 df a3
（mkv 魔数）中的高位字节，导致:
    SyntaxError: bytes can only contain ASCII literal characters

本脚本把这些原始字节替换为等价的"源码转义文本"（反斜杠+x+两位十六进制），
使字面量可编译。所有字节全部用数值构造，源码中不含任何反斜杠转义，
避免 shell/转义层干扰。
"""
import os
import py_compile
import sys

P = os.path.join("tools", "extract_session.py")

BACKSLASH = 0x5C
QUOTE = 0x22


def textraw(raw):
    """原始字节序列 -> 源码转义文本。如 ff -> 5c 78 66 66（即文本 \xff 四个 ASCII 字符）。"""
    out = bytearray()
    for b in raw:
        out += bytes((BACKSLASH, 0x78))            # 反斜杠 + 'x'
        out += ("%02x" % b).encode("ascii")
    return bytes(out)


def pattern_with_context(raw):
    """匹配  == b"<raw>"  的完整字节模式。"""
    return bytes((0x3D, 0x3D, 0x20, 0x62, QUOTE)) + raw + bytes((QUOTE,))


def replacement_with_context(raw):
    return bytes((0x3D, 0x3D, 0x20, 0x62, QUOTE)) + textraw(raw) + bytes((QUOTE,))


JPG = bytes((0xFF, 0xD8, 0xFF))
MKV = bytes((0x1A, 0x45, 0xDF, 0xA3))

data = open(P, "rb").read()
print("size:", len(data))
print("raw JPG seq (ff d8 ff) count:", data.count(JPG))
print("raw MKV seq (1a 45 df a3) count:", data.count(MKV))

changed = False
for raw in (JPG, MKV):
    pat = pattern_with_context(raw)
    n = data.count(pat)
    print(f"pattern  == b\"...\"  for {raw.hex()}: matched {n}")
    if n:
        data = data.replace(pat, replacement_with_context(raw))
        changed = True

if not changed:
    print("[!] 带上下文的模式未命中，退化为裸序列替换")
    for raw in (JPG, MKV):
        n = data.count(raw)
        print(f"bare {raw.hex()}: {n}")
        if n:
            data = data.replace(raw, textraw(raw))
            changed = True

tmp = P + ".fix"
with open(tmp, "wb") as f:
    f.write(data)
    f.flush()
os.replace(tmp, P)
print("[+] 已写回（原子替换）")

data2 = open(P, "rb").read()
print("size after:", len(data2))
print("raw JPG seq after:", data2.count(JPG))
print("raw MKV seq after:", data2.count(MKV))

# 剩余高位字节报告（可能是合法 UTF-8 中文注释，仅提示）
pos = [i for i, b in enumerate(data2) if b >= 0x80]
print(f"bytes >= 0x80 remaining: {len(pos)}")
for i in pos[:8]:
    print("   ctx:", repr(data2[max(0, i - 40):i + 12]))

try:
    py_compile.compile(P, doraise=True)
    print("PY_COMPILE OK")
except py_compile.PyCompileError as e:
    print("PY_COMPILE FAIL:", e)
    sys.exit(1)
