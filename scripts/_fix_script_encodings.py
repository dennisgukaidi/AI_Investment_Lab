# -*- coding: utf-8 -*-
"""一次性修复一键脚本编码：bat→GBK，ps1→UTF-8 with BOM。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BAT_FILES = [
    "一键打开今日决策.bat",
    "一键策略扫描.bat",
    "一键更新并扫描.bat",
]
PS1_FILES = [
    "一键更新并扫描.ps1",
]

def read_text_any(path: Path) -> str:
    """优先按 GBK 读取（bat 已是 GBK），失败回退 UTF-8。"""
    raw = path.read_bytes()
    for enc in ("gbk", "utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", errors="replace")

def to_crlf(text: str) -> str:
    """统一为 CRLF 行尾（Windows cmd 硬性要求，LF-only 会解析错乱）。"""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")

def write_gbk(path: Path, text: str) -> None:
    path.write_bytes(to_crlf(text).encode("gbk", errors="replace"))

def write_utf8_bom(path: Path, text: str) -> None:
    path.write_bytes(b"\xef\xbb\xbf" + to_crlf(text).encode("utf-8"))

for name in BAT_FILES:
    p = ROOT / name
    if not p.is_file():
        print(f"[SKIP] {name} 不存在")
        continue
    text = read_text_any(p)
    # 移除 chcp 65001（GBK 模式不能再切 UTF-8，否则中文 echo 乱码）
    text = text.replace("chcp 65001 >nul\r\n", "")
    text = text.replace("chcp 65001 >nul\n", "")
    # 让 python 子进程按 GBK 输出，与控制台一致（兼容 CRLF / LF 两种行尾）
    if "PYTHONIOENCODING" not in text:
        text = text.replace(
            'setlocal EnableExtensions\r\n',
            'setlocal EnableExtensions\r\nset "PYTHONIOENCODING=gbk"\r\n',
        )
        text = text.replace(
            'setlocal EnableExtensions\n',
            'setlocal EnableExtensions\nset "PYTHONIOENCODING=gbk"\n',
        )
    write_gbk(p, text)
    print(f"[OK] {name} → GBK 编码已写入")

for name in PS1_FILES:
    p = ROOT / name
    if not p.is_file():
        print(f"[SKIP] {name} 不存在")
        continue
    text = read_text_any(p)
    write_utf8_bom(p, text)
    print(f"[OK] {name} → UTF-8 BOM 已写入")

print("完成。")