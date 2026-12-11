#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
zw-summary v1.3.0 — 统一视频/播客内容提取与总结工具
支持平台：B站 / YouTube / X(Twitter) / 抖音 / 小宇宙，以及本地字幕/文字稿文件。

流程：
  1. 链接/ID 识别（自动清理手机端分享口令，支持 b23.tv / v.douyin.com / xyzfm.link 短链）
  2. 元数据抓取 + 试看/截断预检 + 多P合集检测
  3. 字幕优先（B站 / YouTube / X）→ 无字幕自动探测本地 ASR（faster-whisper 优先，兼容 openai-whisper）
  4. 无外部 api_key（默认）：保存缓存文字稿并生成占位文件，由 WorkBuddy 主对话完成深度整理与核验
     有 api_key（可选）：双 Pass 清洗纠错 + AI 中文总结

常用命令：
  python scripts/zw_summary.py --check-env
  python scripts/zw_summary.py <视频或播客链接 / ID>
  python scripts/zw_summary.py --transcript <本地字幕或文字稿文件> [--title 标题]
  python scripts/zw_summary.py --slice <长文字稿缓存路径> [--chunk-size 1600]
"""

import ctypes
import glob
import hashlib
import html
import json
import os
import platform as py_platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 重定向到文件或管道时保持行缓冲，实时输出进度
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass


# ──────────────────────────────────────────────
# 路径、配置与跨平台环境工具
# ──────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
USER_HOME_DATA_DIR = Path.home() / ".zw-summary"


def _resolve_config_file():
    """配置查找顺序：技能 scripts/zw_config.json → ~/.zw-summary/zw_config.json"""
    local_cfg = SCRIPT_DIR / "zw_config.json"
    if local_cfg.exists():
        return local_cfg
    home_cfg = USER_HOME_DATA_DIR / "zw_config.json"
    if home_cfg.exists():
        return home_cfg
    return local_cfg


def _resolve_audio_dir():
    """优先使用技能目录下 scripts/audio；若安装目录只读则自动回退到 ~/.zw-summary/cache 或系统临时目录"""
    candidates = [
        SCRIPT_DIR / "audio",
        USER_HOME_DATA_DIR / "cache",
        Path(tempfile.gettempdir()) / "zw-summary-cache",
    ]
    for d in candidates:
        try:
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            try:
                probe.unlink()
            except OSError:
                pass
            return d
        except (FileExistsError, PermissionError, OSError):
            continue
    return Path(tempfile.gettempdir())


CONFIG_FILE = _resolve_config_file()
AUDIO_DIR = _resolve_audio_dir()

DEFAULT_CONFIG = {
    "bilibili": {"cookie": {"SESSDATA": "", "bili_jct": "", "buvid3": ""}},
    "ai": {
        "api_key": "",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    "whisper": {
        "backend": "auto",
        "model": "base",
        "python": "",
        "parallel_workers": 0,
    },
    "error_correction": "dual",
    "proxy": "",
    "output": {"dir": ""},
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            for k, v in loaded.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except Exception as e:
            print(f"⚠️  配置文件读取失败（{CONFIG_FILE}）：{e}，将使用默认配置")
    return cfg


CFG = load_config()


def get_output_dir(cfg=None):
    """总结文件输出目录：优先 config 的 output.dir（支持 ~），未配置则用当前工作目录"""
    raw = str(((cfg or CFG).get("output") or {}).get("dir") or "").strip()
    if raw:
        try:
            path = Path(raw).expanduser()
            path.mkdir(parents=True, exist_ok=True)
            return path
        except (PermissionError, OSError):
            pass
    return Path.cwd()


def _venv_python_path(venv_dir):
    venv_dir = Path(venv_dir)
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python3"


def _find_ffmpeg():
    """查找 ffmpeg 可执行文件（系统 PATH 优先，其次 imageio-ffmpeg）"""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return None


def _find_ffprobe():
    return shutil.which("ffprobe")


def _require_yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError:
        raise RuntimeError(
            "缺少依赖 yt-dlp。\n"
            f"   安装命令：{sys.executable} -m pip install -U yt-dlp\n"
            "   若你已有外部导出的字幕/文字稿，可直接用 --transcript <文件路径> 跳过下载步骤。"
        )


_ASR_BACKEND_CACHE = None


def _probe_asr_in_python(py_exe, prefer="auto"):
    """探测指定 Python 解释器是否安装了 faster_whisper 或 openai-whisper"""
    if not py_exe:
        return None
    py_path = Path(py_exe)
    if not py_path.exists() and not shutil.which(str(py_exe)):
        return None
    probe_code = (
        "import importlib.util, json\n"
        "out = {\n"
        "  'faster_whisper': importlib.util.find_spec('faster_whisper') is not None,\n"
        "  'whisper': importlib.util.find_spec('whisper') is not None,\n"
        "}\n"
        "print(json.dumps(out))\n"
    )
    try:
        r = subprocess.run(
            [str(py_exe), "-c", probe_code],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            return None
        info = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception:
        return None

    if prefer == "faster-whisper":
        return ("faster-whisper", str(py_exe)) if info.get("faster_whisper") else None
    if prefer == "openai-whisper":
        return ("openai-whisper", str(py_exe)) if info.get("whisper") else None
    # auto: 优先轻量无 PyTorch 的 faster-whisper
    if info.get("faster_whisper"):
        return ("faster-whisper", str(py_exe))
    if info.get("whisper"):
        return ("openai-whisper", str(py_exe))
    return None


def detect_asr_backend(cfg=None, force=False):
    """跨平台自动探测可用的本地语音识别后端。返回 (backend, python_exe) 或 (None, None)"""
    global _ASR_BACKEND_CACHE
    if _ASR_BACKEND_CACHE is not None and not force:
        return _ASR_BACKEND_CACHE

    wcfg = ((cfg or CFG).get("whisper") or {})
    prefer = (wcfg.get("backend") or "auto").strip().lower()
    explicit_py = (wcfg.get("python") or "").strip()

    candidates = []
    if explicit_py:
        candidates.append(str(Path(explicit_py).expanduser()))
    candidates.extend([
        str(_venv_python_path(SKILL_DIR / "whisper_venv")),
        str(_venv_python_path(USER_HOME_DATA_DIR / "whisper_venv")),
        sys.executable,
    ])
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    seen = set()
    for py_exe in candidates:
        if not py_exe:
            continue
        norm = os.path.normcase(os.path.abspath(py_exe)) if os.path.exists(py_exe) else py_exe
        if norm in seen:
            continue
        seen.add(norm)
        hit = _probe_asr_in_python(py_exe, prefer=prefer)
        if hit:
            _ASR_BACKEND_CACHE = hit
            return hit

    _ASR_BACKEND_CACHE = (None, None)
    return (None, None)


def _asr_missing_help():
    py = sys.executable or "python3"
    return (
        "未检测到本地语音识别引擎（faster-whisper 或 openai-whisper）。\n"
        "   可选方案（任选其一）：\n"
        f"   1. 轻量安装（推荐，无需 PyTorch）：{py} -m pip install faster-whisper\n"
        "   2. 或在 ~/.zw-summary/whisper_venv 中单独安装 faster-whisper / openai-whisper\n"
        "   3. 零安装兜底：用通义听悟/飞书妙记/小宇宙等导出文字稿或字幕后，执行：\n"
        f"      {py} \"{SCRIPT_DIR / 'zw_summary.py'}\" --transcript <文字稿路径>"
    )


def _total_ram_gb():
    """跨平台读取物理内存（GB）"""
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullTotalPhys / (1024 ** 3)
        except Exception:
            pass
    else:
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3)
        except (OSError, ValueError, AttributeError):
            pass
    return 16.0


# ──────────────────────────────────────────────
# 代理检测（跨平台：配置 → 环境变量 → macOS scutil / Windows winreg）
# ──────────────────────────────────────────────
def _detect_windows_proxy():
    if os.name != "nt":
        return None
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            server = (server or "").strip()
            if not server:
                return None
            if "=" in server:
                parts = dict(
                    item.split("=", 1) for item in server.split(";") if "=" in item
                )
                server = parts.get("https") or parts.get("http") or next(iter(parts.values()), "")
            if server and not server.startswith(("http://", "https://", "socks")):
                server = "http://" + server
            return server or None
    except Exception:
        return None


def _detect_macos_proxy():
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["scutil", "--proxy"], capture_output=True, text=True, timeout=5
        ).stdout
        if "HTTPSEnable : 1" in out:
            m = re.search(r"HTTPSPort\s*:\s*(\d+)", out)
            if m:
                return f"http://127.0.0.1:{m.group(1)}"
        if "HTTPEnable : 1" in out:
            m = re.search(r"HTTPPort\s*:\s*(\d+)", out)
            if m:
                return f"http://127.0.0.1:{m.group(1)}"
    except Exception:
        pass
    return None


def detect_proxy():
    """返回代理字符串（http://host:port）或 None。
    优先级：配置文件显式 proxy → 环境变量 → 系统代理（macOS scutil / Windows winreg）"""
    p = (CFG.get("proxy") or "").strip()
    if p:
        return p
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        v = (os.environ.get(var) or "").strip()
        if v:
            return v
    return _detect_macos_proxy() or _detect_windows_proxy()


def resolve_redirect_url(url, ua=None):
    """跟随或抓取短链 302 跳转后的最终 URL"""
    headers = {
        "User-Agent": ua or (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=20) as resp:
            return resp.geturl()
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location", "")
        if loc:
            return urllib.parse.urljoin(url, loc)
    except Exception:
        pass
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.geturl()


def _extract_first_url(text):
    """从移动端分享口令（如 '复制打开抖音… https://v.douyin.com/xxx/'）中提取首个 URL"""
    m = re.search(r"https?://[^\s<>\"'，。！？；、）】》]+", text)
    return m.group(0).rstrip(".,;:!?/\\") if m else ""


# ──────────────────────────────────────────────
# 平台识别
# ──────────────────────────────────────────────
def detect_platform(arg):
    """从输入（链接/ID/移动端分享口令）判断平台，返回 (platform, id_or_raw)"""
    raw = arg.strip()
    extracted = _extract_first_url(raw)
    target = extracted or raw

    # 1. B站（含 b23.tv 手机端短链）
    if "b23.tv" in target.lower():
        final_url = resolve_redirect_url(target)
        m = re.search(r"BV[A-Za-z0-9]+", final_url)
        if m:
            return "bilibili", m.group(0)
        raise ValueError(f"无法从 b23.tv 短链解析 BV 号: {final_url}")
    if "BV" in target or "bilibili" in target.lower():
        m = re.search(r"BV[A-Za-z0-9]+", target)
        if m:
            return "bilibili", m.group(0)

    # 2. 小宇宙（含 xyzfm.link 手机端短链）
    if re.search(r"xiaoyuzhoufm\.com|xyzfm\.link", target, re.I):
        m = re.search(r"/episode/([0-9a-fA-F]{24})", target)
        if m:
            return "xyz", m.group(1)
        final_url = resolve_redirect_url(target)
        m2 = re.search(r"/episode/([0-9a-fA-F]{24})", final_url)
        if m2:
            return "xyz", m2.group(1)
        raise ValueError(f"无法从小宇宙链接解析 episode ID: {final_url}")
    if re.match(r"^[0-9a-f]{24}$", target):
        return "xyz", target

    # 3. 抖音（短链 / 完整链 / modal_id 桌面分享链 / 15+位数字 ID）
    if re.search(r"(?:v\.douyin\.com|iesdouyin\.com|www\.douyin\.com|douyin\.com)", target, re.I):
        m = re.search(r"/video/(\d{15,})", target)
        if m:
            return "douyin", m.group(1)
        m2 = re.search(r"[?&]modal_id=(\d{15,})", target)
        if m2:
            return "douyin", m2.group(1)
        return "douyin", target

    # 4. YouTube
    if re.search(r"youtu\.?be|youtube\.com", target, re.I):
        m = re.search(
            r"(?:youtu\.be/|youtube\.com/(?:watch\?.*?v=|shorts/|embed/|live/|v/))"
            r"([A-Za-z0-9_-]{11})",
            target,
        )
        if m:
            return "youtube", m.group(1)
        raise ValueError(f"无法从 YouTube 链接解析 video_id: {target}")

    # 5. X / Twitter
    if re.search(r"\b(?:x|twitter)\.com", target, re.I):
        m = re.search(r"/status/(\d+)", target)
        if m:
            return "x", m.group(1)
        raise ValueError(f"无法从 X 链接解析 status ID: {target}")

    # 6. 纯 ID
    if re.match(r"^[A-Za-z0-9_-]{11}$", target):
        return "youtube", target
    if re.match(r"^\d{15,}$", target):
        return "douyin", target

    raise ValueError(f"无法识别视频/播客链接或 ID: {arg}")


def download_text_url(url, proxy=None):
    """带代理下载文本内容"""
    opener = None
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    if opener:
        with opener.open(req, timeout=30) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


# ──────────────────────────────────────────────
# B站 API（含 wbi 签名、试看预检、多P检测）
# ──────────────────────────────────────────────
def make_bili_headers(sessdata=""):
    h = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.bilibili.com",
    }
    if sessdata:
        h["Cookie"] = f"SESSDATA={sessdata}"
    return h


def http_get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


_WBI_PERM = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
    5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
    24, 55, 40, 61, 26, 17, 0, 1, 57, 22, 25, 34, 46, 52, 11, 44, 54, 36,
    4, 21, 56, 59, 6, 60, 20, 51, 30, 62, 63,
]


def _wbi_mixin_key(orig):
    return "".join(orig[i] for i in _WBI_PERM)[:32]


def _wbi_sign(params, sessdata=""):
    nav = http_get_json(
        "https://api.bilibili.com/x/web-interface/nav", make_bili_headers(sessdata)
    )
    img = re.search(r"([0-9a-f]+)\.png", nav["data"]["wbi_img"]["img_url"]).group(1)
    sub = re.search(r"([0-9a-f]+)\.png", nav["data"]["wbi_img"]["sub_url"]).group(1)
    mixin = _wbi_mixin_key(img + sub)
    params["wts"] = int(time.time())
    s = "".join(f"{k}={params[k]}" for k in sorted(params))
    params["w_rid"] = hashlib.md5((s + mixin).encode()).hexdigest()
    return params


def get_bilibili_meta(bvid, sessdata=""):
    try:
        data = http_get_json(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
            make_bili_headers(sessdata),
        )
    except urllib.error.HTTPError as e:
        if e.code == 412:
            raise RuntimeError(
                "B站接口返回 HTTP 412（触发临时频率/风控限制）。\n"
                "   建议：① 稍等片刻重试；② 在 zw_config.json 配置有效 B站 Cookie；\n"
                "   ③ 若该内容有同源播客/YouTube 版本，可换用对应链接，或直接用 --transcript 导入文字稿。"
            ) from e
        raise
    if data.get("code") != 0:
        raise RuntimeError(f"B站元数据获取失败：code={data.get('code')} {data.get('message')}")
    info = data["data"]
    return {
        "platform": "bilibili",
        "id": bvid,
        "title": info.get("title", "未知"),
        "uploader": (info.get("owner") or {}).get("name", ""),
        "duration": int(info.get("duration") or 0),
        "view": int((info.get("stat") or {}).get("view") or 0),
        "desc": (info.get("desc") or "").strip(),
        "cid": info.get("cid"),
        "url": f"https://www.bilibili.com/video/{bvid}/",
        "_pages": info.get("pages") or [],
    }


def detect_multipart(bvid, meta=None, proxy=None):
    """检测 B站多P合集。优先直接用 view 接口返回的 pages，避免额外请求"""
    pages = (meta or {}).get("_pages") or []
    if len(pages) > 1:
        return len(pages), [(i + 1, int(p.get("duration") or 0)) for i, p in enumerate(pages)]
    try:
        yt_dlp = _require_yt_dlp()
        opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": False}
        if proxy:
            opts["proxy"] = proxy
        opts["http_headers"] = {
            "Referer": "https://www.bilibili.com/",
            "User-Agent": "Mozilla/5.0",
        }
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(f"https://www.bilibili.com/video/{bvid}", download=False)
        entries = info.get("entries") or []
        if len(entries) > 1:
            return len(entries), [(i + 1, int(e.get("duration") or 0)) for i, e in enumerate(entries)]
    except Exception:
        pass
    return 0, []


def _dur_cn(seconds):
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return "未知"
    h, m = divmod(s // 60, 60)
    if h:
        return f"{h}小时{m}分" if m else f"{h}小时"
    return f"{m or 1}分"


def content_warnings(meta):
    return [meta[k] for k in ("_paywall_warn", "_short_audio_warn") if meta.get(k)]


def content_warnings_md(meta):
    out = ""
    for w in content_warnings(meta):
        for line in w.split("\n"):
            out += f"> {line}\n"
        out += ">\n"
    return out


def check_bilibili_paywall(bvid, cid, sessdata=""):
    """检测 B站充电专属/付费试看，避免把试看片段当完整视频总结"""
    try:
        data = http_get_json(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
            make_bili_headers(sessdata),
        )
        info = (data or {}).get("data") or {}
        exclusive = bool(info.get("is_upower_exclusive"))
        can_play = bool(info.get("is_upower_play"))
        total = int(info.get("duration") or 0)
        pages = info.get("pages") or []
        if len(pages) > 1:
            total = int(pages[0].get("duration") or total)
        playable = 0
        for _fnval in (0, 4048):
            if playable:
                break
            try:
                params = _wbi_sign(
                    {
                        "bvid": bvid,
                        "cid": cid,
                        "qn": 64 if _fnval else 32,
                        "fnval": _fnval,
                        "fourk": 1 if _fnval else 0,
                    },
                    sessdata,
                )
                q = "&".join(f"{k}={urllib.parse.quote(str(params[k]))}" for k in params)
                p = http_get_json(
                    f"https://api.bilibili.com/x/player/wbi/playurl?{q}",
                    make_bili_headers(sessdata),
                )
                pd = (p or {}).get("data") or {}
                durl = pd.get("durl") or []
                if durl:
                    playable = int((durl[0].get("length") or 0) / 1000)
                if not total:
                    total = int((pd.get("timelength") or 0) / 1000)
            except Exception:
                continue

        lines = []
        if exclusive and not can_play:
            lines.append(
                "⚠️  这是【充电专属】视频，当前账号未充电"
                "（is_upower_exclusive=True / is_upower_play=False）"
            )
        if playable and total and playable < total * 0.95 and (total - playable) > 60:
            lines.append(
                f"⚠️  只能取到 {_dur_cn(playable)} 的试看片段，完整视频为 {_dur_cn(total)}"
            )
        if lines:
            lines.append("⚠️  转写结果只覆盖试看片段，**不能当作完整内容总结**。")
            lines.append(
                "💡 建议：优先找同一内容在其他平台的公开完整版（播客 / YouTube），"
                "或改用已充电/大会员账号的 Cookie 重跑。"
            )
        return ("\n".join(lines), playable, total)
    except Exception:
        return ("", 0, 0)


def get_bilibili_subtitles(bvid, cid, sessdata=""):
    """优先 wbi 接口，失败回退普通 player/v2 接口"""
    try:
        params = _wbi_sign({"bvid": bvid, "cid": cid}, sessdata)
        q = "&".join(f"{k}={urllib.parse.quote(str(params[k]))}" for k in params)
        data = http_get_json(
            f"https://api.bilibili.com/x/player/wbi/v2?{q}", make_bili_headers(sessdata)
        )
        if data.get("code") == 0:
            subs = data.get("data", {}).get("subtitle", {}).get("subtitles", [])
            if subs:
                return subs
    except Exception:
        pass
    try:
        data = http_get_json(
            f"https://api.bilibili.com/x/player/v2?bvid={bvid}&cid={cid}",
            make_bili_headers(sessdata),
        )
        if data.get("code") == 0:
            return data.get("data", {}).get("subtitle", {}).get("subtitles", [])
    except Exception as e:
        print(f"⚠️  B站字幕接口不可用（{type(e).__name__}: {e}）")
    if not sessdata:
        print("ℹ️  当前未配置 B站 Cookie（SESSDATA），未登录态通常无法获取 B站 AI 字幕。")
    return []


def bilibili_subtitle_to_text(url):
    if url.startswith("//"):
        url = "https:" + url
    body = http_get_json(
        url, {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com"}
    ).get("body", [])
    return "\n".join(
        item.get("content", "").strip() for item in body if item.get("content", "").strip()
    )


# ──────────────────────────────────────────────
# YouTube / X（yt-dlp 元数据 + 字幕）
# ──────────────────────────────────────────────
YT_SUB_LANG_PRIORITY = [
    "zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK",
    "en", "en-US", "en-GB", "en-orig",
]


def get_stream_meta(video_id, url, platform, proxy=None):
    yt_dlp = _require_yt_dlp()
    ydl_opts = {"quiet": True, "noplaylist": True, "skip_download": True}
    if proxy:
        ydl_opts["proxy"] = proxy
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "platform": platform,
        "id": video_id,
        "title": info.get("title", "未知"),
        "uploader": info.get("uploader") or info.get("channel", ""),
        "duration": int(info.get("duration") or 0),
        "view": int(info.get("view_count") or 0),
        "desc": (info.get("description") or "").strip(),
        "cid": None,
        "url": url,
        "_info": info,
    }


def vtt_to_text(vtt):
    """把 VTT/SRT 字幕解析为纯文本（自动去时间戳、序号和标签）"""
    out = []
    for line in vtt.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.upper().startswith(("WEBVTT", "NOTE", "KIND:", "LANGUAGE:")):
            continue
        if "-->" in line or re.match(r"^\d{2}:\d{2}:\d{2}", line):
            continue
        if re.match(r"^\d+$", line) or re.match(r"^[0-9a-f-]{8,}$", line):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = html.unescape(line).strip()
        if line and not re.match(r"^\[.*\]$", line):
            if not out or out[-1] != line:
                out.append(line)
    return "\n".join(out)


def youtube_subtitle_to_text(raw):
    raw = raw.strip()
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            lines = []
            for event in data.get("events", []):
                seg_text = "".join(
                    (seg.get("utf8") or "") for seg in event.get("segs", [])
                ).strip()
                if seg_text and re.search(r"[\u4e00-\u9fffA-Za-z0-9]", seg_text):
                    lines.append(seg_text)
            if lines:
                return "\n".join(lines)
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass
    return vtt_to_text(raw)


def get_youtube_subtitle(meta, proxy=None):
    info = meta.get("_info") or {}
    for pool, src in (
        (info.get("subtitles") or {}, "youtube_subtitle"),
        (info.get("automatic_captions") or {}, "youtube_autosub"),
    ):
        for lang in YT_SUB_LANG_PRIORITY:
            entries = pool.get(lang) or []
            if not entries:
                continue
            url = entries[0].get("url")
            if not url:
                continue
            try:
                raw = download_text_url(url, proxy)
                text = youtube_subtitle_to_text(raw)
                if len(text) > 100:
                    print(f"✅ YouTube 字幕可用（{lang}，{len(text)} 字）")
                    return text, src
            except Exception as e:
                print(f"⚠️  YouTube 字幕 {lang} 下载失败（{e}）")
    return "", "none"


def get_x_subtitle(meta, proxy=None):
    tmpdir = tempfile.mkdtemp(prefix="xsub_")
    try:
        yt_dlp = _require_yt_dlp()
        ydl_opts = {
            "skip_download": True,
            "writesubtitles": True,
            "subtitleslangs": ["en", "zh", "zh-Hans", "zh-CN", "zh-Hant"],
            "subtitlesformat": "vtt",
            "outtmpl": os.path.join(tmpdir, "%(id)s.%(ext)s"),
            "proxy": proxy,
            "quiet": True,
            "noplaylist": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([meta["url"]])
        vtt_files = glob.glob(os.path.join(tmpdir, "*.vtt"))
        if vtt_files:
            text = vtt_to_text(Path(vtt_files[0]).read_text(encoding="utf-8", errors="ignore"))
            if len(text) > 100:
                print(f"✅ X 字幕可用（{len(text)} 字）")
                return text, "x_subtitle"
            print(f"⚠️  X 字幕内容过短（{len(text)} 字），切换到本地语音识别")
    except Exception as e:
        print(f"⚠️  X 字幕下载失败（{e}），切换到本地语音识别")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return "", "none"


# ──────────────────────────────────────────────
# 抖音（短链 302 → ttwid 注册 → iesdouyin SSR → 并发分片下载）
# ──────────────────────────────────────────────
_DOUYIN_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def resolve_douyin_short(url):
    final = resolve_redirect_url(url, ua=_DOUYIN_MOBILE_UA)
    m = re.search(r"/video/(\d{15,})", final)
    if not m:
        m = re.search(r"[?&]modal_id=(\d{15,})", final)
    if not m:
        raise ValueError(f"无法从抖音短链解析视频 ID: {final}")
    return m.group(1), final


def register_ttwid():
    body = json.dumps({
        "region": "cn",
        "aid": 1768,
        "needFid": False,
        "service": "www.ixigua.com",
        "migrate_info": {"ticket": "", "source": "node"},
        "cbUrlProtocol": "https",
        "union": True,
    }).encode()
    req = urllib.request.Request(
        "https://ttwid.bytedance.com/ttwid/union/register/",
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    redirect = data.get("redirect_url", "")
    if not redirect:
        raise RuntimeError("ttwid 注册失败：未返回 redirect_url")
    req2 = urllib.request.Request(
        redirect,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
        },
    )
    with urllib.request.urlopen(req2, timeout=30) as resp2:
        for c in resp2.headers.get_all("Set-Cookie") or []:
            m = re.match(r"ttwid=([^;]+)", c)
            if m:
                return urllib.parse.unquote(m.group(1))
    raise RuntimeError("ttwid 注册回调未返回 ttwid cookie")


def get_douyin_meta(raw_arg):
    target = _extract_first_url(raw_arg) or raw_arg.strip()
    vid = None
    if target.startswith("http"):
        m = re.search(r"/video/(\d{15,})", target)
        if m:
            vid = m.group(1)
        else:
            m2 = re.search(r"[?&]modal_id=(\d{15,})", target)
            if m2:
                vid = m2.group(1)
            else:
                vid, _ = resolve_douyin_short(target)
    elif re.match(r"^\d{15,}$", target):
        vid = target
    if not vid:
        raise ValueError(f"无法从抖音输入解析视频 ID: {raw_arg}")

    ttwid = register_ttwid()
    share_url = f"https://www.iesdouyin.com/share/video/{vid}/"
    req = urllib.request.Request(
        share_url,
        headers={
            "User-Agent": _DOUYIN_MOBILE_UA,
            "Cookie": f"ttwid={ttwid}",
            "Accept": "text/html",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        page_html = resp.read().decode("utf-8", errors="ignore")
    m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", page_html, re.S)
    if not m:
        raise RuntimeError("抖音分享页未返回 _ROUTER_DATA（可重试）")
    data = json.loads(m.group(1))

    def find_video(obj, depth=0):
        if depth > 12 or obj is None:
            return None
        if isinstance(obj, dict):
            v = obj.get("video")
            if isinstance(v, dict) and ("play_addr" in v or "playAddr" in v):
                return obj
            for vv in obj.values():
                r = find_video(vv, depth + 1)
                if r:
                    return r
        elif isinstance(obj, list):
            for vv in obj:
                r = find_video(vv, depth + 1)
                if r:
                    return r
        return None

    item = find_video(data)
    if not item:
        raise RuntimeError("抖音分享页中未找到视频条目（视频可能已被删除或设为私密）")
    video = item.get("video", {}) or {}
    pa = video.get("play_addr", {}) or video.get("playAddr", {}) or {}
    url_list = list(pa.get("url_list") or [])
    play_uri = pa.get("uri", "")
    play_url = ""
    for u in url_list:
        if "playwm" in u:
            play_url = u.replace("/playwm/", "/play/")
            break
    if not play_url and url_list:
        play_url = url_list[0]
    if not play_url and play_uri:
        play_url = f"https://aweme.snssdk.com/aweme/v1/play/?line=0&ratio=720p&video_id={play_uri}"

    stats = item.get("statistics") or {}
    # aweme 接口的 video.duration 为毫秒，统一转换为秒
    raw_dur = int(video.get("duration", 0) or 0)
    dur_sec = raw_dur // 1000 if raw_dur >= 1000 else raw_dur
    return {
        "platform": "douyin",
        "id": vid,
        "title": (item.get("desc") or "抖音视频").strip() or "抖音视频",
        "uploader": (item.get("author") or {}).get("nickname", ""),
        "duration": dur_sec,
        "view": int(stats.get("play_count", 0) or 0),
        "desc": (item.get("desc") or "").strip(),
        "cid": None,
        "url": f"https://www.douyin.com/video/{vid}",
        "play_url": play_url,
        "play_uri": play_uri,
    }


def _douyin_fetch_range(url, start, end, dest_path, retries=3):
    got = 0
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            s = start + got
            if s > end:
                return got
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": _DOUYIN_MOBILE_UA,
                    "Referer": "https://www.douyin.com/",
                    "Accept": "*/*",
                    "Range": f"bytes={s}-{end}",
                },
            )
            with urllib.request.urlopen(req, timeout=60) as resp, open(dest_path, "ab") as f:
                while True:
                    buf = resp.read(256 * 1024)
                    if not buf:
                        break
                    f.write(buf)
                    got += len(buf)
            if start + got == end + 1:
                return got
            last_err = RuntimeError(f"Range 分片提前结束: got {got}/{end - start + 1}")
        except Exception as e:
            last_err = e
        time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"Range 分片下载失败（重试 {retries} 次）: {last_err}")


def _douyin_probe_size(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _DOUYIN_MOBILE_UA,
            "Referer": "https://www.douyin.com/",
            "Accept": "*/*",
            "Range": "bytes=0-0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            cr = resp.headers.get("Content-Range", "")
            m = re.search(r"/(\d+)$", cr)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return 0


def _download_douyin_parallel(url, out_mp4, total, workers=16):
    bounds = []
    chunk = total // workers
    for i in range(workers):
        s = i * chunk
        e = total - 1 if i == workers - 1 else s + chunk - 1
        if s <= e:
            bounds.append((i, s, e))
    parts = [out_mp4.parent / f"{out_mp4.name}.part{i}" for i, _, _ in bounds]
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                pool.submit(_douyin_fetch_range, url, s, e, str(p))
                for (i, s, e), p in zip(bounds, parts)
            ]
            for f in futs:
                f.result()
        with open(out_mp4, "wb") as out:
            for p in parts:
                with open(p, "rb") as f:
                    shutil.copyfileobj(f, out)
        if out_mp4.stat().st_size != total:
            raise RuntimeError(f"分片拼接后大小不符: {out_mp4.stat().st_size} != {total}")
    finally:
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass


def download_douyin_audio(meta, cfg):
    vid = meta["id"]
    out_wav = AUDIO_DIR / f"{vid}.wav"
    if out_wav.exists() and out_wav.stat().st_size > 1024:
        print(f"📂 复用抖音音频: {out_wav}")
        return str(out_wav)
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法从抖音视频中提取音频（请安装 ffmpeg 或 pip install imageio-ffmpeg）")

    play_url = meta.get("play_url") or (
        f"https://aweme.snssdk.com/aweme/v1/play/?line=0&ratio=720p&video_id={meta.get('play_uri', '')}"
    )
    out_mp4 = AUDIO_DIR / f"{vid}.mp4"
    print("⬇️  下载抖音视频...")
    total = _douyin_probe_size(play_url)
    if total > 8 * 1024 * 1024:
        print(f"  🧩 文件 {total / 1024 / 1024:.1f} MB，启用 16 线程 Range 分片下载...")
        _download_douyin_parallel(play_url, out_mp4, total, workers=16)
    else:
        req = urllib.request.Request(
            play_url,
            headers={
                "User-Agent": _DOUYIN_MOBILE_UA,
                "Referer": "https://www.douyin.com/",
                "Accept": "*/*",
            },
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            out_mp4.write_bytes(resp.read())
    print(f"  ✅ 视频下载完成（{out_mp4.stat().st_size / 1024 / 1024:.1f} MB）")
    print("🎞  提取 16k 单声道 wav...")
    try:
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(out_mp4),
             "-vn", "-ac", "1", "-ar", "16000", str(out_wav)],
            check=True,
        )
    finally:
        try:
            out_mp4.unlink()
        except OSError:
            pass
    return str(out_wav)


# ──────────────────────────────────────────────
# 小宇宙（SSR 页面提取音频直链）
# ──────────────────────────────────────────────
_XYZ_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_XYZ_REFERER = "https://www.xiaoyuzhoufm.com/"
_XYZ_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)


def get_xyz_meta(eid):
    url = f"https://www.xiaoyuzhoufm.com/episode/{eid}"
    print("🔎 抓取小宇宙单集页面...")
    req = urllib.request.Request(url, headers={"User-Agent": _XYZ_UA, "Referer": _XYZ_REFERER})
    with urllib.request.urlopen(req, timeout=30) as resp:
        page_html = resp.read().decode("utf-8", errors="ignore")
    m = _XYZ_NEXT_DATA.search(page_html)
    if not m:
        raise RuntimeError("小宇宙页面解析失败：未找到 __NEXT_DATA__")
    page = (json.loads(m.group(1)).get("props") or {}).get("pageProps") or {}
    ep = page.get("episode") or {}
    if not ep:
        raise RuntimeError("小宇宙页面解析失败：无 episode 数据（单集可能已下架）")

    audio_url = ((ep.get("enclosure") or {}).get("url") or "").strip()
    if not audio_url:
        raise RuntimeError("未取到小宇宙音频直链（可能是付费或私密单集）")

    desc = re.sub(r"<[^>]+>", " ", ep.get("description") or "")
    desc = re.sub(r"[ \t]+", " ", desc).strip()
    title = ep.get("title") or f"小宇宙单集 {eid}"
    podcast = (ep.get("podcast") or {}).get("title", "")
    return {
        "id": eid,
        "platform": "xyz",
        "title": title,
        "url": url,
        "audio_url": audio_url,
        "duration": int(ep.get("duration") or 0),
        "uploader": podcast,
        "view": int(ep.get("playCount") or 0),
        "desc": desc[:600] + ("…（完整 shownotes 见原页面）" if len(desc) > 600 else ""),
        "pubdate": (ep.get("pubDate") or "")[:10],
    }


def download_xyz_audio(meta, cfg):
    vid = meta["id"]
    cached = find_audio_cache(vid)
    if cached:
        print(f"📂 复用已有音频: {cached}")
        return cached
    url = meta.get("audio_url")
    if not url:
        raise RuntimeError("无音频直链")
    out = AUDIO_DIR / f"{vid}.m4a"
    print("⬇️  下载小宇宙音频中（长节目可能上百 MB，请稍候）...")
    req = urllib.request.Request(url, headers={"User-Agent": _XYZ_UA, "Referer": _XYZ_REFERER})
    last_mb = 0
    with urllib.request.urlopen(req, timeout=60) as resp, open(out, "wb") as f:
        total = int(resp.headers.get("content-length") or 0)
        while True:
            buf = resp.read(1024 * 256)
            if not buf:
                break
            f.write(buf)
            done_mb = f.tell() // (1024 * 1024)
            if done_mb >= last_mb + 8:
                last_mb = done_mb
                print(
                    f"   … 已下载 {done_mb} MB"
                    + (f" / {total // (1024 * 1024)} MB" if total else ""),
                    flush=True,
                )
    if out.stat().st_size < 1024 * 100:
        raise RuntimeError("下载文件过小，疑似音频直链失效")
    print(f"✅ 音频下载完成（{out.stat().st_size // (1024 * 1024)} MB）")
    return str(out)


# ──────────────────────────────────────────────
# 字幕校验（含 4 字连续汉字组合判定，避免书面标题误杀）
# ──────────────────────────────────────────────
def validate_subtitle(candidate, title):
    if len(candidate) <= 100:
        return False
    cn_title = set(re.sub(r"[^\u4e00-\u9fff]", " ", title).split())
    cn_sub = set(re.sub(r"[^\u4e00-\u9fff]", " ", candidate[:500]).split())
    if cn_title & cn_sub:
        return True
    en_title = set(w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", title))
    en_sub = set(w.lower() for w in re.findall(r"[a-zA-Z0-9]{3,}", candidate[:500]))
    if en_title & en_sub:
        return True
    cjk_title = "".join(c for c in title if "\u4e00" <= c <= "\u9fff")
    if len(cjk_title) >= 4:
        head = candidate[:5000]
        grams = {cjk_title[i : i + 4] for i in range(len(cjk_title) - 3)}
        if any(g in head for g in grams):
            return True
    return False


# ──────────────────────────────────────────────
# 音频下载 + 多后端本地 Whisper 转写（faster-whisper 优先）
# ──────────────────────────────────────────────
COOKIE_FILE = AUDIO_DIR / "bili_cookies.txt"
AUDIO_EXTS = (".m4a", ".wav", ".mp3", ".aac", ".opus", ".webm")


def cleanup_audio_files(vid):
    removed = []
    for f in glob.glob(str(AUDIO_DIR / f"{vid}.*")):
        if f.lower().endswith(AUDIO_EXTS):
            try:
                os.remove(f)
                removed.append(Path(f).name)
            except OSError:
                pass
    if removed:
        print(f"🧹 音频文件已清理: {', '.join(removed)}")


def generate_cookie_file(cfg):
    cookie = (cfg.get("bilibili") or {}).get("cookie", {})
    sessdata = cookie.get("SESSDATA", "")
    if not sessdata:
        return False
    expiry = int(time.time()) + 86400 * 365
    lines = [
        "# Netscape HTTP Cookie File",
        ".bilibili.com\tTRUE\t/\tTRUE\t" + str(expiry) + "\tSESSDATA\t" + sessdata,
        ".bilibili.com\tTRUE\t/\tTRUE\t" + str(expiry) + "\tbili_jct\t" + cookie.get("bili_jct", ""),
        ".bilibili.com\tTRUE\t/\tFALSE\t" + str(expiry) + "\tbuvid3\t" + cookie.get("buvid3", ""),
    ]
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return True


def get_cookie_file(cfg):
    if COOKIE_FILE.exists():
        return str(COOKIE_FILE)
    if generate_cookie_file(cfg):
        return str(COOKIE_FILE)
    return None


def find_audio_cache(vid):
    for f in glob.glob(str(AUDIO_DIR / f"{vid}.*")):
        if f.lower().endswith(AUDIO_EXTS):
            return f
    return None


def download_audio(vid, url, cfg, proxy=None):
    yt_dlp = _require_yt_dlp()

    cached = find_audio_cache(vid)
    if cached:
        print(f"📂 复用已有音频: {cached}")
        return cached

    print("⬇️  下载音频中...")
    if "x.com" in url or "twitter.com" in url:
        referer = "https://x.com/"
    elif "bilibili" in url:
        referer = "https://www.bilibili.com"
    else:
        referer = "https://www.youtube.com/"
    ydl_opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": str(AUDIO_DIR / f"{vid}.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": referer,
        },
    }
    if proxy:
        ydl_opts["proxy"] = proxy
        print("🛰  使用代理下载")
    cookie_path = get_cookie_file(cfg)
    if cookie_path and "bilibili" in url:
        ydl_opts["cookiefile"] = cookie_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    cached = find_audio_cache(vid)
    if not cached:
        raise RuntimeError("音频下载失败，未找到输出文件")
    return cached


_CHUNK_CODE_OPENAI = (
    "import sys, json, whisper\n"
    "wav, model_name, lang, out_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
    "model = whisper.load_model(model_name)\n"
    "kwargs = {'verbose': False, 'fp16': False}\n"
    "if lang != 'auto':\n"
    "    kwargs['language'] = lang\n"
    "r = model.transcribe(wav, **kwargs)\n"
    "json.dump([{'s': round(s['start'], 1), 't': s['text'].strip()} for s in r.get('segments', [])],\n"
    "          open(out_json, 'w', encoding='utf-8'), ensure_ascii=False)\n"
)

_CHUNK_CODE_FASTER = (
    "import sys, json\n"
    "from faster_whisper import WhisperModel\n"
    "wav, model_name, lang, out_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
    "model = WhisperModel(model_name, device='cpu', compute_type='int8', cpu_threads=1)\n"
    "kwargs = {'vad_filter': True}\n"
    "if lang != 'auto':\n"
    "    kwargs['language'] = lang\n"
    "segs, _ = model.transcribe(wav, **kwargs)\n"
    "out = [{'s': round(s.start, 1), 't': s.text.strip()} for s in segs if s.text.strip()]\n"
    "json.dump(out, open(out_json, 'w', encoding='utf-8'), ensure_ascii=False)\n"
)

_SINGLE_CODE_OPENAI = (
    "import sys, whisper\n"
    "audio_path, model_name, lang, out_txt = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
    "model = whisper.load_model(model_name)\n"
    "kwargs = {'fp16': False}\n"
    "if lang != 'auto':\n"
    "    kwargs['language'] = lang\n"
    "r = model.transcribe(audio_path, **kwargs)\n"
    "open(out_txt, 'w', encoding='utf-8').write((r.get('text') or '').strip())\n"
)

_SINGLE_CODE_FASTER = (
    "import sys\n"
    "from faster_whisper import WhisperModel\n"
    "audio_path, model_name, lang, out_txt = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
    "model = WhisperModel(model_name, device='cpu', compute_type='int8')\n"
    "kwargs = {'vad_filter': True}\n"
    "if lang != 'auto':\n"
    "    kwargs['language'] = lang\n"
    "segs, _ = model.transcribe(audio_path, **kwargs)\n"
    "text = ''.join(s.text for s in segs).strip()\n"
    "open(out_txt, 'w', encoding='utf-8').write(text)\n"
)

_PARALLEL_MIN_SECONDS = 1500
_CHUNK_TARGET_SECONDS = 1080
_CHUNK_OVERLAP = 12


def probe_duration(path):
    ffprobe = _find_ffprobe()
    if ffprobe:
        try:
            out = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, text=True, timeout=60,
            )
            val = (out.stdout or "").strip()
            if val:
                return float(val)
        except Exception:
            pass
    ffmpeg = _find_ffmpeg()
    if ffmpeg:
        try:
            r = subprocess.run(
                [ffmpeg, "-i", str(path)],
                capture_output=True, text=True, timeout=30,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            pass
    return 0.0


def merge_chunk_segments(chunks):
    parts = []
    for nominal_begin, nominal_end, extract_start, segs in chunks:
        for s in segs:
            abs_t = extract_start + float(s.get("s", 0))
            if nominal_begin - 0.5 <= abs_t < nominal_end:
                t = (s.get("t") or "").strip()
                if t:
                    parts.append(t)
    out = ""
    for p in parts:
        if out and (out[-1].isascii() and out[-1].isalnum()) and (p[:1].isascii() and p[:1].isalnum()):
            out += " " + p
        else:
            out += p
    return out


def transcribe_parallel(audio_path, model_name, language, workers, backend, py_exe):
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法分片并行转写")
    duration = probe_duration(audio_path)
    if duration <= 0:
        raise RuntimeError("无法读取音频时长")
    workers = max(2, int(workers))
    span = duration / workers
    tmpd = Path(tempfile.mkdtemp(prefix="zw_chunks_"))
    chunk_code = _CHUNK_CODE_FASTER if backend == "faster-whisper" else _CHUNK_CODE_OPENAI
    procs = []
    try:
        for i in range(workers):
            nominal_begin = i * span
            nominal_end = duration if i == workers - 1 else (i + 1) * span
            extract_start = max(0.0, nominal_begin - (_CHUNK_OVERLAP if i else 0))
            extract_end = min(duration, nominal_end + (_CHUNK_OVERLAP if i < workers - 1 else 0))
            wav = tmpd / f"c{i:02d}.wav"
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-ss", f"{extract_start:.3f}",
                 "-t", f"{extract_end - extract_start:.3f}", "-i", str(audio_path),
                 "-ar", "16000", "-ac", "1", str(wav)],
                check=True, timeout=1800,
            )
            script = tmpd / f"asr{i:02d}.py"
            script.write_text(chunk_code, encoding="utf-8")
            out_json = tmpd / f"c{i:02d}.json"
            env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
            log = open(tmpd / f"c{i:02d}.log", "w", encoding="utf-8")
            p = subprocess.Popen(
                [str(py_exe), str(script), str(wav), model_name, language, str(out_json)],
                env=env, stdout=log, stderr=log,
            )
            procs.append((i, nominal_begin, nominal_end, extract_start, p, out_json, log))

        chunks = []
        failed = []
        for i, nb, ne, es, p, out_json, log in procs:
            rc = p.wait()
            log.close()
            if rc != 0 or not Path(out_json).exists():
                failed.append(i)
                continue
            segs = json.loads(Path(out_json).read_text(encoding="utf-8"))
            chunks.append((nb, ne, es, segs))
            print(f"   ✔ 分片 {i + 1}/{workers} 完成（{len(segs)} 段）")
        if failed:
            raise RuntimeError(f"分片 {failed} 转写失败，改用单进程模式")
        chunks.sort(key=lambda c: c[0])
        return merge_chunk_segments(chunks)
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def _whisper_workers(workers_cfg, duration, model_name="base", backend="faster-whisper"):
    try:
        n = int(workers_cfg or 0)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return n
    cores = os.cpu_count() or 4
    total_gb = _total_ram_gb()
    if backend == "faster-whisper":
        per_worker_gb = 1.2 if model_name in ("small", "medium") else 0.7
    else:
        per_worker_gb = 2.5 if model_name in ("small", "medium") else 1.5
    mem_cap = max(2, int(total_gb * 0.6 / per_worker_gb))
    by_len = max(1, int(-(-duration // _CHUNK_TARGET_SECONDS)))
    return max(1, min(cores, mem_cap, 8, by_len))


def transcribe_with_whisper(audio_path, model_name="base", language="auto"):
    backend, py_exe = detect_asr_backend(CFG)
    if not backend:
        raise RuntimeError(_asr_missing_help())

    duration = probe_duration(audio_path)
    workers = _whisper_workers(
        (CFG.get("whisper") or {}).get("parallel_workers"),
        duration,
        model_name,
        backend,
    )
    if duration > _PARALLEL_MIN_SECONDS and workers > 1 and _find_ffmpeg():
        print(
            f"⚡ 长音频并行转写: {duration / 60:.0f} 分钟 → {workers} 片并行"
            f"（{backend} / {model_name}，每片约 {duration / workers / 60:.0f} 分钟）"
        )
        try:
            text = transcribe_parallel(audio_path, model_name, language, workers, backend, py_exe)
            if len(text) > 50:
                return text
            print("⚠️  并行转写结果过短，回退单进程模式")
        except Exception as e:
            print(f"⚠️  并行转写失败（{e}），回退单进程模式")

    tmpd = Path(tempfile.mkdtemp(prefix="zw_asr_"))
    try:
        script_path = tmpd / "run_asr.py"
        out_txt = tmpd / "out.txt"
        code = _SINGLE_CODE_FASTER if backend == "faster-whisper" else _SINGLE_CODE_OPENAI
        script_path.write_text(code, encoding="utf-8")
        print(f"🔊 加载本地语音识别 {backend}（model={model_name}, language={language}）...")
        proc = subprocess.run(
            [str(py_exe), str(script_path), str(audio_path), model_name, language, str(out_txt)],
            capture_output=True, text=True, timeout=7200,
        )
        if proc.returncode != 0 or not out_txt.exists():
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"语音识别子进程失败（{backend}）: {err_tail}")
        return out_txt.read_text(encoding="utf-8").strip()
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


# ──────────────────────────────────────────────
# 文字稿获取（字幕优先 → 本地 ASR 兜底）
# 返回 (text, source, cache_path)
# ──────────────────────────────────────────────
_SUBTITLE_SOURCE = {
    "bilibili": "bilibili_subtitle",
    "x": "x_subtitle",
    "youtube": "youtube_subtitle",
}
_NEED_CLEAN_SOURCES = {"whisper", "youtube_autosub", "bilibili_subtitle"}


def get_transcript(meta, cfg, proxy=None):
    vid = meta["id"]
    platform = meta["platform"]

    sub_cache = AUDIO_DIR / f"{vid}.subtitle.txt"
    if sub_cache.exists():
        cached = sub_cache.read_text(encoding="utf-8", errors="ignore")
        if len(cached) > 100 and validate_subtitle(cached, meta["title"]):
            print(f"📂 复用已缓存字幕: {sub_cache}")
            return cached, _SUBTITLE_SOURCE.get(platform, "subtitle"), sub_cache

    # 1. 字幕优先
    text = ""
    source = "none"
    if platform == "bilibili":
        subs = get_bilibili_subtitles(
            vid, meta.get("cid"), (cfg.get("bilibili") or {}).get("cookie", {}).get("SESSDATA", "")
        )
        if subs:
            try:
                text = bilibili_subtitle_to_text(subs[0].get("subtitle_url", ""))
                source = "bilibili_subtitle"
            except Exception as e:
                print(f"⚠️  字幕下载失败（{e}），切换到本地语音识别")
        if text and not validate_subtitle(text, meta["title"]):
            print("⚠️  B站字幕与标题不匹配，切换到本地语音识别")
            text = ""
    elif platform == "x":
        text, source = get_x_subtitle(meta, proxy)
    elif platform in ("xyz", "douyin"):
        text, source = "", "none"
    else:
        text, source = get_youtube_subtitle(meta, proxy)

    if text and source != "none":
        try:
            sub_cache.write_text(text, encoding="utf-8")
        except OSError:
            pass
        return text, source, sub_cache

    # 2. 本地 ASR 兜底
    whisper_model = (cfg.get("whisper") or {}).get("model", "base")
    lang = "zh" if platform in ("bilibili", "douyin", "xyz") else "auto"
    return get_whisper_transcript(meta, cfg, whisper_model, lang, proxy)


def get_whisper_transcript(meta, cfg, whisper_model, language, proxy=None):
    vid = meta["id"]
    cache = AUDIO_DIR / f"{vid}.transcript.txt"
    if cache.exists():
        text = cache.read_text(encoding="utf-8", errors="ignore")
        if len(text) > 50:
            print(f"📂 复用已识别文字稿: {cache}")
            return text, "whisper", cache

    # 提前检查 ASR 引擎，缺失时先报错，避免白下几百 MB 音频
    backend, _ = detect_asr_backend(cfg)
    if not backend:
        print(f"❌ 无法进行语音识别：\n{_asr_missing_help()}")
        return "", "none", None

    print(f"🎙  使用本地语音识别（{backend}）...")
    try:
        if meta.get("platform") == "douyin":
            audio_path = download_douyin_audio(meta, cfg)
        elif meta.get("platform") == "xyz":
            audio_path = download_xyz_audio(meta, cfg)
        else:
            audio_path = download_audio(vid, meta["url"], cfg, proxy)

        real_dur = probe_duration(audio_path)
        expect_dur = float(meta.get("duration") or 0)
        if real_dur > 60 and expect_dur > 0 and real_dur < expect_dur * 0.9 and (expect_dur - real_dur) > 90:
            warn = (
                f"⚠️  音频实际时长 {_dur_cn(real_dur)}，视频标称时长 {_dur_cn(expect_dur)}"
                f"（只拿到前 {real_dur / 60:.0f} 分钟），疑似试看/付费片段或下载被截断。"
            )
            print(warn)
            meta["_short_audio_warn"] = warn

        transcript = transcribe_with_whisper(audio_path, whisper_model, language)
        try:
            cache.write_text(transcript, encoding="utf-8")
        except OSError:
            pass
        print(f"✅ 本地语音识别完成（{len(transcript)} 字）")
        cleanup_audio_files(vid)
        return transcript, "whisper", cache
    except Exception as e:
        print(f"❌ 语音识别失败: {e}")
        return "", "none", None


# ──────────────────────────────────────────────
# 本地字幕/文字稿直接导入（零网络、零 ASR 依赖）
# ──────────────────────────────────────────────
def load_local_transcript(file_path, custom_title=""):
    p = Path(file_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"找不到文字稿文件: {p}")
    raw = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix.lower() in (".vtt", ".srt"):
        text = vtt_to_text(raw)
    else:
        text = raw.strip()
    if len(text) < 20:
        raise ValueError(f"文字稿内容过短（{len(text)} 字）: {p}")
    vid = "local_" + hashlib.md5(str(p).encode("utf-8")).hexdigest()[:10]
    cache = AUDIO_DIR / f"{vid}.transcript.txt"
    try:
        cache.write_text(text, encoding="utf-8")
    except OSError:
        cache = p
    meta = {
        "platform": "local",
        "id": vid,
        "title": custom_title.strip() or p.stem,
        "uploader": "本地导入",
        "duration": 0,
        "view": 0,
        "desc": f"来源文件：{p.name}",
        "url": str(p),
    }
    return meta, text, "local_transcript", cache


# ──────────────────────────────────────────────
# 长文字稿安全切片（跨平台，供并行 Read）
# ──────────────────────────────────────────────
def slice_text_file(file_path, chunk_size=1600):
    p = Path(file_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"找不到待切片文件: {p}")
    text = p.read_text(encoding="utf-8", errors="ignore")
    out_dir = Path(tempfile.gettempdir()) / f"zw_slices_{p.stem}"
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 先按每段不超过 chunk_size 字符切分，优先落在句末或换行处
    n = len(text)
    idx = 0
    pos = 0
    files = []
    while pos < n:
        end = min(pos + chunk_size, n)
        if end < n:
            cut = -1
            for i in range(end, max(pos + chunk_size // 2, pos + 1), -1):
                if text[i] in "。！？\n.!?":
                    cut = i + 1
                    break
            if cut > pos:
                end = cut
        idx += 1
        chunk_file = out_dir / f"part_{idx:03d}.txt"
        chunk_file.write_text(text[pos:end], encoding="utf-8")
        files.append(str(chunk_file))
        pos = end

    print(f"✂️  切片完成：{len(text)} 字 → {len(files)} 片（目录：{out_dir}）")
    for f in files:
        print(f)
    return files


# ──────────────────────────────────────────────
# 环境自检（--check-env）
# ──────────────────────────────────────────────
def run_env_check():
    print("🔍 zw-summary v1.3.0 环境自检")
    print("=" * 56)
    print(f"系统平台      : {py_platform.system()} {py_platform.release()} ({py_platform.machine()})")
    print(f"Python        : {sys.executable} ({py_platform.python_version()})")
    print(f"物理内存      : ~{_total_ram_gb():.1f} GB（CPU {os.cpu_count() or 1} 核）")
    print(f"配置文件      : {CONFIG_FILE}（{'已存在' if CONFIG_FILE.exists() else '未创建，使用内置默认'}）")
    print(f"缓存目录      : {AUDIO_DIR}")
    print(f"输出目录      : {get_output_dir()}")

    try:
        import yt_dlp
        print(f"yt-dlp        : ✅ 已安装 ({getattr(yt_dlp.version, '__version__', 'unknown')})")
    except ImportError:
        print(f"yt-dlp        : ❌ 未安装（可执行：{sys.executable} -m pip install -U yt-dlp）")

    ffmpeg = _find_ffmpeg()
    ffprobe = _find_ffprobe()
    print(f"ffmpeg        : {'✅ ' + ffmpeg if ffmpeg else '⚠️ 未安装（无字幕视频/抖音/长音频分片需要）'}")
    print(f"ffprobe       : {'✅ ' + ffprobe if ffprobe else 'ℹ️ 未安装（将回退用 ffmpeg 探测时长）'}")

    backend, py_exe = detect_asr_backend(CFG, force=True)
    if backend:
        print(f"本地 ASR      : ✅ {backend}（{py_exe}）")
    else:
        print(f"本地 ASR      : ⚠️ 未安装（仅影响无字幕视频/抖音/小宇宙；轻量安装：{sys.executable} -m pip install faster-whisper）")

    proxy = detect_proxy()
    print(f"网络代理      : {proxy or '未检测到（国内平台无需代理；YouTube/X 需代理）'}")
    has_cookie = bool((CFG.get("bilibili") or {}).get("cookie", {}).get("SESSDATA"))
    print(f"B站 Cookie    : {'✅ 已配置' if has_cookie else 'ℹ️ 未配置（未登录时 B站 AI 字幕可能为空）'}")
    has_ai = bool((CFG.get("ai") or {}).get("api_key"))
    print(f"外部 AI API   : {'✅ 已配置（自动总结模式）' if has_ai else 'ℹ️ 未配置（默认：WorkBuddy 对话直接整理，无需额外 API 费用）'}")
    print("=" * 56)


# ──────────────────────────────────────────────
# 可选外部 AI 总结（仅当用户主动填写 api_key 时启用）
# ──────────────────────────────────────────────
def _call_ai(messages, cfg, max_tokens):
    api_key = cfg["ai"]["api_key"]
    base_url = cfg["ai"]["base_url"].rstrip("/")
    model = cfg["ai"]["model"]
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": max_tokens,
    }
    url = f"{base_url}/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    last_err = None
    for attempt in range(4):
        wait = (2 ** attempt) * 5
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                result = json.loads(resp.read())
            content = result["choices"][0]["message"]["content"].strip()
            if content:
                return content
            print(f"⚠️  AI 返回空内容，{wait}s 后重试 ({attempt + 1}/4)...")
            time.sleep(wait)
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429 or e.code >= 500:
                print(f"⚠️  AI 接口返回 {e.code}，{wait}s 后重试 ({attempt + 1}/4)...")
                time.sleep(wait)
            else:
                raise
        except Exception as e:
            last_err = e
            print(f"⚠️  AI 调用异常({e})，{wait}s 后重试 ({attempt + 1}/4)...")
            time.sleep(wait)
    raise last_err or RuntimeError("AI 多次返回空内容，已放弃")


def _split_into_chunks(text, max_chars=12000, overlap=300):
    if len(text) <= max_chars:
        return [text]
    chunks = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + max_chars, n)
        if end < n:
            cut = -1
            for i in range(end, max(start + max_chars // 2, start + 1), -1):
                if text[i] in "。！？\n.!?":
                    cut = i + 1
                    break
            if cut > start:
                end = cut
        chunks.append(text[start:end])
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


_CLEAN_SYS = (
    "你是一名严谨的字幕/语音识别纠错助手。下面是一段视频转写文本，可能含有同音/近音错别字、"
    "英文术语误听、人名/公司名/产品名混淆等识别错误。"
    "请仅做最小必要修正：结合上下文语义纠正明显误听，保持原句结构、分段与直接引述不变，"
    "不确定则保留原词，严禁臆造。直接输出纠错后的文本。"
)

_SUMMARY_SYS = (
    "你是专业的视频内容分析师，擅长将视频或播客原文整理成详尽、可追溯的简体中文总结报告。"
    "无论原文是中文还是英文，最终总结一律使用通顺的简体中文输出，仅保留必要专有名词、术语与精确数字。"
    "忠于原文，不遗漏关键案例、数据与前提条件，不确定之处如实标明，严禁臆造。"
    "直接输出总结正文，不要客套语。"
)

_SUMMARY_REQ = """请根据以上内容，生成一份详尽、完整的中文总结，包含：
1. **核心主题**（2-3 句话概括主旨与论证链）
2. **内容详解**（按讲述顺序展开所有主要话题，保留具体数据、案例、原话与前提条件）
3. **重要细节与干货**（方法、步骤、人名、机构、工具与关键数字）
4. **关键结论**（明确区分事实、嘉宾观点与预测）"""


def clean_transcript(text, meta, cfg):
    if cfg.get("error_correction", "dual") != "dual" or not text:
        return text
    vid = meta["id"]
    cc = AUDIO_DIR / f"{vid}.clean.txt"
    if cc.exists():
        cached = cc.read_text(encoding="utf-8", errors="ignore")
        if len(cached) > 50:
            print("📂 复用已清洗文字稿")
            return cached

    clean_chunk = 9000
    if len(text) <= clean_chunk:
        cleaned = _call_ai(
            [{"role": "system", "content": _CLEAN_SYS},
             {"role": "user", "content": "待纠错文本：\n" + text}],
            cfg, 16000,
        )
    else:
        chunks = _split_into_chunks(text, max_chars=clean_chunk, overlap=0)
        print(f"🧹 双 Pass：清洗分 {len(chunks)} 块...")
        parts = []
        for i, ch in enumerate(chunks, 1):
            c = _call_ai(
                [{"role": "system", "content": _CLEAN_SYS},
                 {"role": "user", "content": f"第 {i}/{len(chunks)} 段，待纠错文本：\n{ch}"}],
                cfg, 16000,
            )
            parts.append(c)
            print(f"  ✅ 清洗 {i}/{len(chunks)} 完成")
        cleaned = "\n".join(parts)

    try:
        cc.write_text(cleaned, encoding="utf-8")
    except OSError:
        pass
    return cleaned


def summarize_with_ai(transcript, meta, cfg, source="whisper"):
    title = meta.get("title", "")
    uploader = meta.get("uploader", "")
    desc = meta.get("desc", "")
    duration = meta.get("duration", 0)
    m, s = divmod(duration, 60)

    header = f"标题：{title}\n作者：{uploader}\n时长：{m}分{s}秒"
    if desc:
        header += f"\n简介：{desc[:200]}"

    if (
        transcript
        and cfg.get("error_correction", "dual") == "dual"
        and source in _NEED_CLEAN_SOURCES
    ):
        transcript = clean_transcript(transcript, meta, cfg)

    if not transcript:
        user_msg = f"{header}\n\n（无字幕与转写，请仅基于标题和简介说明并提示内容不足）\n\n{_SUMMARY_REQ}"
        return _call_ai(
            [{"role": "system", "content": _SUMMARY_SYS}, {"role": "user", "content": user_msg}],
            cfg, 8000,
        )

    if len(transcript) <= 14000:
        user_msg = f"{header}\n\n原文：\n{transcript}\n\n{_SUMMARY_REQ}"
        return _call_ai(
            [{"role": "system", "content": _SUMMARY_SYS}, {"role": "user", "content": user_msg}],
            cfg, 10000,
        )

    chunks = _split_into_chunks(transcript, max_chars=12000, overlap=300)
    print(f"📚 长文本分 {len(chunks)} 块整理中...")
    parts = []
    for i, ch in enumerate(chunks, 1):
        prompt = (
            f"{header}\n\n第 {i}/{len(chunks)} 段原文，请详细整理本段的核心论点、数据、案例与前提条件：\n\n{ch}"
        )
        part = _call_ai(
            [{"role": "system", "content": _SUMMARY_SYS}, {"role": "user", "content": prompt}],
            cfg, 8000,
        )
        parts.append(f"【第{i}段要点】\n{part}")
        print(f"  ✅ 第 {i}/{len(chunks)} 块完成")

    integrate = (
        f"{header}\n\n请将以下各段要点整合为一份完整连贯的中文总结：\n\n"
        + "\n\n".join(parts)
        + f"\n\n{_SUMMARY_REQ}"
    )
    print("🔗 整合各块要点...")
    return _call_ai(
        [{"role": "system", "content": _SUMMARY_SYS}, {"role": "user", "content": integrate}],
        cfg, 16000,
    )


# ──────────────────────────────────────────────
# 输出保存
# ──────────────────────────────────────────────
PLATFORM_LABEL = {
    "bilibili": "B站",
    "youtube": "YouTube",
    "x": "X/Twitter",
    "douyin": "抖音",
    "xyz": "小宇宙",
    "local": "本地文字稿",
}

STUB_MARK = "<!-- ZW_SUMMARY_STUB -->"


def _safe_filename(title, fallback_id):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (title or "").strip()).strip(". ")
    if not cleaned:
        cleaned = f"{fallback_id}_视频总结"
    return cleaned[:100]


def save_summary_file(meta, source, summary):
    m, s = divmod(meta.get("duration", 0), 60)
    dur_str = f"{m:02d}:{s:02d}" if meta.get("duration") else "未知"
    view_str = f"{meta.get('view', 0):,}" if meta.get("view") else "未知"
    header = f"""## 视频总结报告

| 项目 | 内容 |
|------|------|
| **平台** | {PLATFORM_LABEL.get(meta.get('platform'), meta.get('platform'))} |
| **视频ID** | {meta.get('id')} |
| **原链接** | {meta.get('url', '')} |
| **标题** | {meta.get('title')} |
| **作者** | {meta.get('uploader')} |
| **时长** | {dur_str} |
| **播放量** | {view_str} |
| **来源** | {source} |

"""
    desc = meta.get("desc", "")
    if desc:
        quoted = "\n".join(f"> {line}" for line in desc.splitlines())
        header += f"{quoted}\n\n---\n\n"
    else:
        header += "---\n\n"

    content = header + summary
    out_dir = get_output_dir()
    safe_title = _safe_filename(meta.get("title", ""), meta.get("id", "video"))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{safe_title}.md"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write(content)
    except (PermissionError, OSError):
        out_file = Path.cwd() / f"{meta['id']}_视频总结.md"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write(content)
    return str(out_file)


# ──────────────────────────────────────────────
# 主程序
# ──────────────────────────────────────────────
def main():
    args = sys.argv[1:]

    if "--check-env" in args or "-c" in args:
        run_env_check()
        return

    if "--slice" in args:
        idx = args.index("--slice")
        if idx + 1 >= len(args):
            print("用法: python zw_summary.py --slice <文字稿路径> [--chunk-size 1600]")
            sys.exit(1)
        chunk_size = 1600
        if "--chunk-size" in args:
            ci = args.index("--chunk-size")
            if ci + 1 < len(args):
                chunk_size = int(args[ci + 1])
        slice_text_file(args[idx + 1], chunk_size=chunk_size)
        return

    local_transcript_path = None
    custom_title = ""
    if "--transcript" in args:
        ti = args.index("--transcript")
        if ti + 1 >= len(args):
            print("用法: python zw_summary.py --transcript <本地文字稿或字幕路径> [--title 标题]")
            sys.exit(1)
        local_transcript_path = args[ti + 1]
    if "--title" in args:
        tli = args.index("--title")
        if tli + 1 < len(args):
            custom_title = args[tli + 1]

    if local_transcript_path:
        meta, transcript, source, cache_path = load_local_transcript(local_transcript_path, custom_title)
        print(f"\n📡 平台: local | ID: {meta['id']}")
        print(f"🎬 {meta['title']}（{len(transcript)} 字）")
    else:
        raw = next((a for a in args if a.strip() and not a.startswith("-")), None)
        if not raw:
            print("\n🎬 zw-summary v1.3.0 视频/播客总结工具")
            print("用法:")
            print("  python zw_summary.py <链接或ID>           # B站/YouTube/X/抖音/小宇宙")
            print("  python zw_summary.py --transcript <文件>  # 直接整理本地字幕/文字稿")
            print("  python zw_summary.py --check-env          # 检查当前运行环境")
            return

        platform, vid = detect_platform(raw)
        proxy = detect_proxy()
        if proxy:
            print(f"\n🛰  检测到代理: {proxy}")

        if platform == "douyin":
            meta = get_douyin_meta(raw)
        elif platform == "xyz":
            meta = get_xyz_meta(vid)
        elif platform == "bilibili":
            sessdata = (CFG.get("bilibili") or {}).get("cookie", {}).get("SESSDATA", "")
            meta = get_bilibili_meta(vid, sessdata)
        else:
            url = (
                f"https://www.youtube.com/watch?v={vid}"
                if platform == "youtube"
                else f"https://x.com/i/status/{vid}"
            )
            meta = get_stream_meta(vid, url, platform, proxy)

        print(f"\n📡 平台: {platform} | ID: {meta['id']}")
        print(f"🎬 {meta['title']}")

        if platform == "bilibili":
            sessdata = (CFG.get("bilibili") or {}).get("cookie", {}).get("SESSDATA", "")
            paywall_msg, _pay_sec, _pay_total = check_bilibili_paywall(vid, meta.get("cid"), sessdata)
            if paywall_msg:
                print()
                print(paywall_msg)
                meta["_paywall_warn"] = paywall_msg

            n_parts, parts_info = detect_multipart(vid, meta=meta, proxy=proxy)
            if n_parts > 1:
                total = sum(d for _, d in parts_info)
                print(f"\n⚠️  多P合集：共 {n_parts} 个分P，总时长约 {_dur_cn(total)}")
                print("⚠️  主脚本默认仅处理【第一个分P】，其余分P不会自动转写。")
                parts_txt = "、".join(f"P{i}({_dur_cn(d)})" for i, d in parts_info)
                print(f"    分P清单：{parts_txt}")
                print("    需要其他分P：① 先抽样 probe_part.py；② 再批量 transcribe_part.py")

        transcript, source, cache_path = get_transcript(meta, CFG, proxy)

    # AI 总结（默认 api_key 为空 → 交由 WorkBuddy 主对话深度整理）
    api_key = (CFG.get("ai") or {}).get("api_key", "")
    ai_failed = False
    if not api_key:
        print("\n📝 默认对话整理模式（未配置外部 api_key）：已备妥文字稿缓存，交由 AI 对话整理")
        ai_failed = True
    else:
        print("\n🤖 调用外部 AI 接口生成总结中...")
        try:
            summary = summarize_with_ai(transcript, meta, CFG, source)
            _ws = content_warnings_md(meta)
            if _ws:
                summary = _ws + "\n" + summary
        except Exception as e:
            print(f"❌ 外部 AI 总结失败: {e}")
            ai_failed = True

    if ai_failed:
        cache_display = str(cache_path) if cache_path else "无"
        if transcript:
            print(f"📝 文字稿已就绪（{len(transcript)} 字，来源：{source}），缓存路径：\n   {cache_display}")
        else:
            print("📝 未取到文字稿（字幕与本地语音识别均不可用）")
        warn_block = content_warnings_md(meta)
        if warn_block:
            warn_block += "> 在拿到完整内容之前，**不要**把这段文字稿当作完整内容来总结。\n\n"
        fallback = (
            f"{STUB_MARK}\n"
            + warn_block
            + "⚠️ **待对话整理占位稿**（脚本已完成素材提取，正文将由 AI 对话整理写入）。\n\n"
            + f"原始文字稿不写入正文档，缓存路径：`{cache_display}`"
            + (f"（{len(transcript)} 字，来源：{source}）。" if transcript else "（未获取到可用文字稿）。")
            + "\n"
        )
        summary = fallback

        # 保护已有正式总结，绝不覆盖
        out_dir = get_output_dir()
        safe_title = _safe_filename(meta.get("title", ""), meta.get("id", "video"))
        existing = out_dir / f"{safe_title}.md"
        try:
            if existing.exists():
                head = existing.read_text(encoding="utf-8", errors="ignore")[:2000]
                if "ZW_SUMMARY_STUB" not in head and "原始文字稿" not in head:
                    print(f"📄 已有整理好的总结文件，保留不覆盖: {existing}")
                    cleanup_audio_files(meta["id"])
                    print(f"\n📄 总结已保存: {existing}")
                    return
        except OSError:
            pass

    output_path = save_summary_file(meta, source, summary)
    cleanup_audio_files(meta["id"])

    sep = "=" * 60
    print(f"\n{sep}")
    print(f"📹 {meta['title']}")
    print(f"👤 {meta['uploader']}  |  📝 来源: {source}")
    for _w in content_warnings(meta):
        print(_w)
    print(sep)
    print(summary)
    print(sep)
    print(f"\n📄 总结已保存: {output_path}")


if __name__ == "__main__":
    main()
