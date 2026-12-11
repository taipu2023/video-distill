#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B站多P合集：指定分P整段转写（跨平台分片并行，支持 faster-whisper 与 openai-whisper）。

用法:
    python transcribe_part.py <BV号> <P1> [P2] [P3] ... [--cache]
例:
    python transcribe_part.py BV17Q4y1P7Ym 6 7 8 9 --cache

默认产物写到系统临时目录 <tempdir>/zw_mpvs_out_<BV>/p{N}.txt（已存在会自动跳过）。
加 --cache 参数会同时写入 zw-summary 复用缓存目录，命名为 {BV号}_p{N}.transcript.txt。
"""

import glob
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from zw_summary import (  # noqa: E402
    AUDIO_DIR,
    CFG,
    _asr_missing_help,
    _find_ffmpeg,
    detect_asr_backend,
    detect_proxy,
    transcribe_with_whisper,
)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    to_cache = "--cache" in sys.argv
    if len(args) < 2:
        print(__doc__)
        sys.exit(1)

    bv = args[0]
    parts = [int(x) for x in args[1:]]

    backend, _ = detect_asr_backend(CFG)
    if not backend:
        print(f"❌ 无法转写：\n{_asr_missing_help()}")
        sys.exit(1)

    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        print("❌ 未找到 ffmpeg，请先安装 ffmpeg（或 pip install imageio-ffmpeg）")
        sys.exit(1)

    proxy = detect_proxy()
    model_name = (CFG.get("whisper") or {}).get("model", "base")
    work = Path(tempfile.gettempdir()) / f"zw_mpvs_out_{bv}"
    work.mkdir(parents=True, exist_ok=True)

    for p in parts:
        out_txt = work / f"p{p}.txt"
        if out_txt.exists():
            text = out_txt.read_text(encoding="utf-8", errors="ignore")
            print(f"p{p}: 复用缓存 ({len(text)} 字) -> {out_txt}")
            if to_cache:
                dest = AUDIO_DIR / f"{bv}_p{p}.transcript.txt"
                dest.write_text(text, encoding="utf-8")
                print(f"p{p}: 已同步至缓存 -> {dest}")
            continue

        part_dir = work / f"part{p}"
        part_dir.mkdir(parents=True, exist_ok=True)
        wav = part_dir / "full.wav"
        print(f"p{p}: 正在下载音频...", flush=True)
        ok = False
        for attempt in range(3):
            cmd = [sys.executable, "-m", "yt_dlp"]
            if proxy:
                cmd += ["--proxy", proxy]
            cmd += [
                "-f", "ba/b",
                "-o", str(part_dir / "a.%(ext)s"),
                "--no-playlist", "--quiet", "--no-warnings",
                f"https://www.bilibili.com/video/{bv}?p={p}",
            ]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0 and glob.glob(str(part_dir / "a.*")):
                ok = True
                break
            print(f"p{p}: 下载重试 {attempt + 1}/3", flush=True)
        if not ok:
            print(f"p{p}: 下载失败，跳过", flush=True)
            continue

        src = glob.glob(str(part_dir / "a.*"))[0]
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", src, "-ac", "1", "-ar", "16000", str(wav)],
            check=True,
        )
        try:
            os.remove(src)
        except OSError:
            pass

        text = transcribe_with_whisper(str(wav), model_name=model_name, language="zh")
        out_txt.write_text(text, encoding="utf-8")
        print(f"p{p}: 转写完成（{len(text)} 字）-> {out_txt}", flush=True)

        if to_cache:
            dest = AUDIO_DIR / f"{bv}_p{p}.transcript.txt"
            dest.write_text(text, encoding="utf-8")
            print(f"p{p}: 已写入复用缓存 -> {dest}", flush=True)

        shutil.rmtree(part_dir, ignore_errors=True)

    print("ALL DONE")


if __name__ == "__main__":
    main()
