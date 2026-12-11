#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video-distill 关键帧提取 — 固化「截图并分析」的使用习惯

流程：
  1. 下载视频（yt-dlp，可指定格式）或直接使用本地视频
  2. 场景检测抽帧（select=gt(scene,阈值)）
  3. 若抽帧数 < 阈值（静态信息图/课件风），自动降级为按固定间隔抽帧
  4. 生成原编号帧 frame_01.jpg… + 联系表 contact_sheet.jpg（供对话看画面）
  5. 语义命名「不硬编码」：脚本输出候选清单 + 联系表，由对话看画面后按
     「分钟_年份_事件.jpg」复制副本；原编号帧一律保留

用法：
  python keyframes.py "<视频链接>" [--out 目录] [--format 137] [--interval 60] [--proxy http://127.0.0.1:7897]
  python keyframes.py --video 本地视频.mp4 [--out 目录] [--interval 60]

输出目录结构：
  <out>/
    frame_01.jpg ...          原编号帧（保留）
    contact_sheet.jpg         联系表（看画面用）
    frames_meta.json          帧数/时长/抽帧模式/时间戳清单（供语义命名参考）
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ytdlp():
    exe = shutil.which("yt-dlp")
    if exe:
        return exe
    try:
        import yt_dlp
        return [sys.executable, "-m", "yt_dlp"]
    except Exception:
        return None


def run(cmd, **kw):
    if isinstance(cmd, str):
        cmd = [cmd]
    return subprocess.run([str(c) for c in cmd], **kw)


def video_duration(ffmpeg, video):
    r = run([ffmpeg, "-i", str(video)], capture_output=True, text=True)
    import re
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", r.stderr or "")
    if m:
        h, mi, s = m.groups()
        return int(h) * 3600 + int(mi) * 60 + float(s)
    return None


def download(url, fmt, proxy, out_dir):
    ytdlp = find_ytdlp()
    if not ytdlp:
        print("❌ 未找到 yt-dlp，请先运行 bootstrap 安装依赖")
        sys.exit(1)
    cmd = list(ytdlp) if isinstance(ytdlp, list) else [ytdlp]
    if proxy:
        cmd += ["--proxy", proxy]
    if fmt:
        cmd += ["-f", fmt]
    target = out_dir / "source_video.%(ext)s"
    cmd += ["-o", str(target), url]
    print(f"→ 下载视频（格式 {fmt or '默认'}）…")
    r = run(cmd)
    if r.returncode != 0:
        print("❌ 视频下载失败，可试试 --format 指定纯视频流（如 137/135）或检查代理")
        sys.exit(1)
    files = sorted(out_dir.glob("source_video.*"))
    if not files:
        print("❌ 下载完成但未找到视频文件")
        sys.exit(1)
    return files[0]


def scene_extract(ffmpeg, video, out_dir, threshold):
    """场景检测抽帧，返回抽帧数"""
    for f in out_dir.glob("scene_*.jpg"):
        f.unlink()
    vf = f"select='gt(scene,{threshold})',scale=640:-1"
    # pix_fmt rgb24 规避 mjpeg 对 non-full-range YUV 的编码报错
    r = run([ffmpeg, "-v", "error", "-i", str(video), "-vf", vf,
             "-fps_mode", "vfr", "-pix_fmt", "rgb24", "-q:v", "4",
             str(out_dir / "scene_%03d.jpg")])
    return len(list(out_dir.glob("scene_*.jpg")))


def interval_extract(ffmpeg, video, out_dir, interval):
    """按固定间隔抽帧到 frame_XX.jpg，返回帧数"""
    for f in out_dir.glob("frame_*.jpg"):
        f.unlink()
    vf = f"fps=1/{interval}"
    r = run([ffmpeg, "-v", "error", "-i", str(video), "-vf", vf,
             "-q:v", "2", str(out_dir / "frame_%02d.jpg")])
    return len(list(out_dir.glob("frame_*.jpg")))


def make_contact_sheet(ffmpeg, out_dir, cols=5):
    """生成联系表（每帧缩到 320 宽，网格平铺）"""
    frames = sorted(out_dir.glob("frame_*.jpg"))
    if not frames:
        return None
    n = len(frames)
    rows = (n + cols - 1) // cols
    vf = f"scale=320:-1,tile={cols}x{rows}:padding=4:margin=4:color=white"
    sheet = out_dir / "contact_sheet.jpg"
    r = run([ffmpeg, "-v", "error", "-pattern_type", "glob", "-i",
             str(out_dir / "frame_*.jpg"), "-vf", vf, "-frames:v", "1",
             str(sheet), "-y"])
    return sheet if r.returncode == 0 and sheet.exists() else None


def main():
    ap = argparse.ArgumentParser(description="video-distill 关键帧提取")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("url", nargs="?", help="视频链接")
    src.add_argument("--video", help="本地视频文件路径")
    ap.add_argument("--out", help="输出目录（默认 ./keyframes/<视频标识>）")
    ap.add_argument("--format", help="yt-dlp 视频格式（如 137=1080p，135=480p）")
    ap.add_argument("--interval", type=int, default=60, help="降级抽帧间隔秒数（默认 60）")
    ap.add_argument("--scene-threshold", type=float, default=0.35, help="场景检测阈值（默认 0.35）")
    ap.add_argument("--min-scenes", type=int, default=5, help="场景帧少于此数则降级按间隔抽（默认 5）")
    ap.add_argument("--proxy", help="代理地址（如 http://127.0.0.1:7897）")
    args = ap.parse_args()

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("❌ 未找到 ffmpeg，请先运行 bootstrap 或系统安装")
        sys.exit(1)

    ident = "local"
    if args.video:
        video = Path(args.video).expanduser().resolve()
        if not video.exists():
            print(f"❌ 本地视频不存在：{video}")
            sys.exit(1)
        ident = video.stem
    else:
        import re
        m = re.search(r"(?:v=|/)([\w-]{11})(?:\?|&|/|$)", args.url)
        ident = m.group(1) if m else "video"
        out_root = Path(args.out).expanduser() if args.out else Path("keyframes")
        out_dir = out_root / ident
        out_dir.mkdir(parents=True, exist_ok=True)
        video = download(args.url, args.format, args.proxy, out_dir)

    if args.out:
        out_dir = Path(args.out).expanduser().resolve()
    elif not args.video:
        pass  # 上面已建
    else:
        out_dir = (Path("keyframes") / ident).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    duration = video_duration(ffmpeg, video)
    print(f"✓ 视频时长：{duration}s" if duration else "⚠️ 无法读取时长")

    # 先试场景检测
    print(f"→ 场景检测抽帧（阈值 {args.scene_threshold}）…")
    scene_n = scene_extract(ffmpeg, video, out_dir, args.scene_threshold)
    mode = "scene"
    if scene_n < args.min_scenes:
        print(f"  场景帧仅 {scene_n} 张（静态信息图风），降级为每 {args.interval} 秒抽帧")
        mode = f"interval_{args.interval}s"
        n = interval_extract(ffmpeg, video, out_dir, args.interval)
        # 兜底：短于间隔的视频会抽 0 帧，改为按 1 帧/秒 抽
        if n == 0:
            eff_interval = 1
            print(f"  按 {args.interval}s 抽到 0 帧（视频过短），改为每 1 秒抽帧")
            mode = "interval_1s"
            n = interval_extract(ffmpeg, video, out_dir, eff_interval)
    else:
        print(f"  场景帧 {scene_n} 张，改名为 frame_XX…")
        # 场景帧统一命名为 frame_XX，供联系表与语义命名使用
        scenes = sorted(out_dir.glob("scene_*.jpg"))
        for i, f in enumerate(scenes, 1):
            f.rename(out_dir / f"frame_{i:02d}.jpg")
        n = scene_n

    sheet = make_contact_sheet(ffmpeg, out_dir)
    frames = sorted(out_dir.glob("frame_*.jpg"))

    meta = {
        "video": str(video),
        "duration_sec": duration,
        "mode": mode,
        "frame_count": n,
        "interval_sec": args.interval if mode.startswith("interval") else None,
        "frames": [f.name for f in frames],
        "contact_sheet": str(sheet) if sheet else None,
        "naming_hint": "请先看 contact_sheet.jpg 画面，再按「分钟_年份_事件.jpg」复制语义命名副本；原 frame_XX.jpg 保留不动。",
    }
    (out_dir / "frames_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 清理源视频（保留帧，省空间）
    if video.parent == out_dir and video.name.startswith("source_video"):
        video.unlink(missing_ok=True)

    print("=== 完成 ===")
    print(f"  输出目录：{out_dir}")
    print(f"  抽帧数：{n}（模式 {mode}）")
    print(f"  联系表：{sheet}")
    print(f"  元数据：{out_dir / 'frames_meta.json'}")
    print("  下一步：看联系表画面 → 语义命名副本（保留原编号帧）")


if __name__ == "__main__":
    main()
