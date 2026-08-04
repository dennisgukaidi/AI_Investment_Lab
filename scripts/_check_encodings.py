# -*- coding: utf-8 -*-
"""检查一键脚本当前编码状态。"""
from pathlib import Path

names = [
    "一键打开今日决策.bat",
    "一键策略扫描.bat",
    "一键更新并扫描.bat",
    "一键更新并扫描.ps1",
]


def detect(raw: bytes) -> str:
    # UTF-8 严格解码
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        if raw[:3] == b"\xef\xbb\xbf":
            return "UTF-8（带 BOM）"
        return "UTF-8（无 BOM）"
    # GBK
    try:
        raw.decode("gbk")
        return "GBK/ANSI"
    except UnicodeDecodeError:
        return "未知编码"


for n in names:
    p = Path(n)
    if not p.is_file():
        print(f"{n}: 不存在")
        continue
    raw = p.read_bytes()
    print(f"{n}: {detect(raw)}  size={len(raw)}B")
    text = raw.decode("gbk", errors="replace")
    if "PYTHONIOENCODING" in text:
        print("    含 PYTHONIOENCODING=gbk ✓")
    else:
        print("    缺 PYTHONIOENCODING 行")