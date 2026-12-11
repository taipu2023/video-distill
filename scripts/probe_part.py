#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抽样识别 B站多P合集每个分P的内容（跨平台版，支持 faster-whisper 与 openai-whisper）。

用法:
    python probe_part.py <BV号> [起始P] [结束P]
例:
    python probe_part.py BV17Q4y1P7Ym 2 9

对每个 P 仅下载开头 90 秒音频并转写前 400 字，快速判断每一 P 的主题与年份。
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from zw_summary import (  # noqa: E402
    CFG,
    _asr_missing_help,
    _find_ffmpeg,
    detect_asr_backend,
    detect_proxy,
)

SAMPLE_SECONDS = 90

_PROBE_FASTER = (
    "import sys\n"
    "from faster_whisper import WhisperModel\n"
    "model = WhisperModel(sys.argv[2], device='cpu', compute_type='int8')\n"
    "segs, _ = model.transcribe(sys.argv[1], language='zh', vad_filter=True)\n"
    "print(''.join(s.text for s in segs)[:400])\n"
)

_PROBE_OPENAI = (
    "import sys, whisper\n"
    "model = whisper.load_model(sys.argv[2])\n"
    "r = model.transcribe(sys.argv[1], language='zh', fp16=False)\n"
    "print((r.get('text') or '')[:400])\n"
)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    bv = sys.argv[1]
    start = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    end = int(sys.argv[3]) if len(sys.argv) > 3 else start

    backend, py_exe = detect_asr_backend(CFG)
    if not backend:
        print(f"❌ 无法抽样转写：\n{_asr_missing_help()}")
        sys.exit(1)

    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        print("❌ 未找到 ffmpeg，请先安装 ffmpeg（或 pip install imageio-ffmpeg）")
        sys.exit(1)

    proxy = detect_proxy()
    model_name = (CFG.get("whisper") or {}).get("model", "base")
    work = Path(tempfile.gettempdir()) / f"zw_mpvs_probe_{bv}"
    work.mkdir(parents=True, exist_ok=True)

    probe_script = work / "_whisper_probe.py"
    probe_script.write_text(
        _PROBE_FASTER if backend == "faster-whisper" else _PROBE_OPENAI,
        encoding="utf-8",
    )

    for p in range(start, end + 1):
        raw = work / f"p{p}.m4a"
        wav = work / f"p{p}.wav"
        if not wav.exists():
            url = f"https://www.bilibili.com/video/{bv}?p={p}"
            cmd = [sys.executable, "-m", "yt_dlp"]
            if proxy:
                cmd += ["--proxy", proxy]
            cmd += [
                "--download-sections", f"*0-{SAMPLE_SECONDS}",
                "--force-keyframes-at-cuts",
                "-f", "ba/b", "-o", str(raw),
                "--no-playlist", "--quiet", "--no-warnings", url,
            ]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"\n===== p{p} =====\nDOWNLOAD FAIL: {(r.stderr or '').strip()[-200:]}")
                continue
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-i", str(raw), "-ac", "1", "-ar", "16000", str(wav)],
                check=True,
            )
            try:
                raw.unlink()
            except OSError:
                pass
        r = subprocess.run(
            [str(py_exe), str(probe_script), str(wav), model_name],
            capture_output=True, text=True,
        )
        print(f"\n===== p{p} =====")
        print(((r.stdout or r.stderr) or "").strip()[:400])
        sys.stdout.flush()


if __name__ == "__main__":
    main()
