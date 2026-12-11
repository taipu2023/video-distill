#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video-distill bootstrap — 跨平台一键安装/自检
在 macOS / Linux / Windows 上把视频知识榨取所需的依赖装到「包专属 venv」，
并写入包内 zw_config.json，使主脚本无需任何手工配置即可识别 ASR 与 ffmpeg。

用法：
    python bootstrap/bootstrap.py            # 安装（幂等，可重复跑）
    python bootstrap/bootstrap.py --check    # 只自检，不安装
    python bootstrap/bootstrap.py --uninstall # 删除包专属 venv（保留其他数据）

设计原则：
  - 只写「本包目录」和「~/.video-distill/」，绝不碰系统 Python/其他 skill。
  - venv 放 ~/.video-distill/venv，升级/重装 skill 不丢运行环境。
  - ASR 用 faster-whisper（无需 PyTorch，~100MB），失败再退 openai-whisper。
  - ffmpeg 优先用系统安装的；否则 pip 装 imageio-ffmpeg 自带静态二进制。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_WIN = os.name == "nt"
PKG_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PKG_DIR / "scripts"
VENV_DIR = Path.home() / ".video-distill" / "venv"
CONFIG_PATH = SCRIPTS_DIR / "zw_config.json"
REQ_PATH = Path(__file__).resolve().parent / "requirements.txt"

PY_IN_VENV = VENV_DIR / ("Scripts/python.exe" if IS_WIN else "bin/python3")
PIP_IN_VENV = VENV_DIR / ("Scripts/python.exe" if IS_WIN else "bin/pip")


def _venv_py() -> Path:
    return PY_IN_VENV


def _run(cmd, **kw):
    return subprocess.run([str(c) for c in cmd], **kw)


def _pip(args):
    """用 venv 内的 pip 安装包"""
    return _run([PIP_IN_VENV, "install", *args])


def _check_python():
    v = sys.version_info
    if v < (3, 10):
        print(f"❌ 需要 Python 3.10+，当前 {v.major}.{v.minor}.{v.micro}")
        sys.exit(1)
    print(f"✓ Python {v.major}.{v.minor}.{v.micro}")


def ensure_venv():
    if PY_IN_VENV.exists():
        print(f"✓ 已存在专属 venv：{VENV_DIR}")
        return
    print(f"→ 创建专属 venv：{VENV_DIR}")
    VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
    r = _run([sys.executable, "-m", "venv", str(VENV_DIR)])
    if r.returncode != 0:
        print("❌ 创建 venv 失败")
        sys.exit(1)
    # 老版本 venv 可能没带 pip，兜底 ensurepip
    if not PIP_IN_VENV.exists():
        _run([PY_IN_VENV, "-m", "ensurepip", "--upgrade"])


def install_deps():
    print("→ 安装 Python 依赖（yt-dlp / faster-whisper / imageio-ffmpeg）…")
    # 国内网络失败时提示换源，但不强制（尊重用户代理配置）
    r = _pip(["-r", str(REQ_PATH)])
    if r.returncode != 0:
        print("⚠️ 默认源安装失败，尝试清华镜像…")
        r = _pip(["-r", str(REQ_PATH), "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"])
        if r.returncode != 0:
            print("❌ 依赖安装失败，请检查网络/代理后重跑：python bootstrap/bootstrap.py")
            sys.exit(1)
    print("✓ Python 依赖安装完成")


def ensure_ffmpeg():
    if shutil.which("ffmpeg"):
        print(f"✓ 系统 ffmpeg：{shutil.which('ffmpeg')}")
        return True
    # 尝试 imageio-ffmpeg 自带的静态二进制
    code = (
        "import imageio_ffmpeg,sys;sys.stdout.write(imageio_ffmpeg.get_ffmpeg_exe())"
    )
    try:
        r = subprocess.run(
            [str(PY_IN_VENV), "-c", code], capture_output=True, text=True, timeout=30
        )
        exe = (r.stdout or "").strip()
        if r.returncode == 0 and exe and Path(exe).exists():
            print(f"✓ imageio-ffmpeg 静态二进制：{exe}")
            return True
    except Exception:
        pass
    print("⚠️ 未找到 ffmpeg：抽音频/关键帧需要它。已装 imageio-ffmpeg 通常可自动兜底；"
          "若仍失败请系统安装 ffmpeg 后重跑 --check。")
    return False


def write_config():
    """写包内 zw_config.json：把 ASR 指向本包 venv，其余留默认（代理自动读系统）"""
    cfg = {
        "whisper": {
            "backend": "auto",
            "model": "base",
            "python": str(PY_IN_VENV),
            "parallel_workers": 0,
        },
        "proxy": "",
        "output": {"dir": ""},
    }
    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"✓ 配置已写入：{CONFIG_PATH}")


def check_env():
    print("=== video-distill 环境自检 ===")
    _check_python()
    ok = True
    # 主脚本可运行
    main_py = SCRIPTS_DIR / "zw_summary.py"
    if main_py.exists():
        print(f"✓ 主脚本：{main_py}")
    else:
        print(f"❌ 主脚本缺失：{main_py}")
        ok = False
    # ASR 后端
    if PY_IN_VENV.exists():
        probe = (
            "import importlib.util as u;print('faster_whisper=',bool(u.find_spec('faster_whisper')),"
            "'whisper=',bool(u.find_spec('whisper')))"
        )
        r = subprocess.run([str(PY_IN_VENV), "-c", probe], capture_output=True, text=True)
        print(f"  ASR：{(r.stdout or r.stderr or '').strip()}")
    else:
        print("⚠️ 专属 venv 不存在，运行 bootstrap 安装后再用无字幕视频")
    # yt-dlp
    if PY_IN_VENV.exists():
        r = subprocess.run(
            [str(PY_IN_VENV), "-m", "yt_dlp", "--version"], capture_output=True, text=True
        )
        if r.returncode == 0:
            print(f"✓ yt-dlp：{(r.stdout or '').strip()}")
        else:
            print("⚠️ yt-dlp 未就绪")
    # ffmpeg
    if not ensure_ffmpeg():
        ok = False
    print("=== 自检完成 ===")
    return ok


def uninstall():
    if VENV_DIR.exists():
        print(f"→ 删除专属 venv：{VENV_DIR}")
        shutil.rmtree(VENV_DIR, ignore_errors=True)
    if CONFIG_PATH.exists():
        print(f"→ 删除本包配置：{CONFIG_PATH}")
        CONFIG_PATH.unlink(missing_ok=True)
    print("✓ 卸载完成（包脚本未动，可手动删除整个 skill 目录）")


def main():
    ap = argparse.ArgumentParser(description="video-distill bootstrap")
    ap.add_argument("--check", action="store_true", help="只自检")
    ap.add_argument("--uninstall", action="store_true", help="删除专属 venv 与配置")
    args = ap.parse_args()

    if args.uninstall:
        uninstall()
        return
    if args.check:
        check_env()
        return

    print("=== video-distill 一键安装 ===")
    _check_python()
    ensure_venv()
    install_deps()
    ensure_ffmpeg()
    write_config()
    check_env()
    print("=== 安装完成：现在把链接丢给 WorkBuddy 即可 ===")


if __name__ == "__main__":
    main()
