<div align="center">

# 🎬 video-distill（视频知识榨取）

**把视频 / 播客链接，变成可追溯、经过核验的简体中文结构化笔记，并按需抽取关键帧。**

> 整包可拷到任意新机器，跑一次安装脚本即用。字幕优先、无字幕自动 ASR 兜底。

![系统架构](docs/images/architecture.png)

</div>

## ✨ 特性

| 能力 | 说明 |
|---|---|
| 🌐 **多平台** | B 站（只给 BV 号即可）、YouTube、X/Twitter、抖音、小宇宙、本地字幕/转写稿 |
| 📝 **字幕优先** | 官方/自动字幕直接抓；无字幕自动走 Whisper 兜底转写 |
| 🔍 **专名核验** | 同音错字逐条联网校正，断言与数字核实，杜绝「凭听写编造」 |
| 📊 **七块定式** | 元数据 · 简介原文 · 一句话总览 · 分段详解 · 核心观点 · 金句 · ✅/⚠️ 事实对照表 |
| 🖼️ **关键帧** | 场景检测优先、静态图自动降级抽帧，原帧 + 联系表 + 语义命名副本 |
| 📦 **一键安装** | 跨平台 bootstrap 建专属 venv、装依赖、写配置、自检；首次联网，之后离线可用 |
| 🛡️ **安全习惯** | 写入前备份、不删旧文件、转写稿不进正文、只在 STUB 标记时覆盖 |

---

## 🏗️ 系统架构

四层结构：**输入 → 核心引擎 → 依赖底座 → 交付产物**。核心引擎基于 `zw-summary` v1.3.0 二次封装，依赖层全部由 bootstrap 自动安装。

![系统架构四层图](docs/images/architecture.png)

---

## 🚀 新机器安装（三步）

![安装三步图](docs/images/install.png)

### 前置：Python 3.10+

```bash
python3 --version   # 需 ≥ 3.10
```

未安装：macOS `brew install python@3.11`；Ubuntu/Debian `sudo apt install python3 python3-venv python3-pip`；Windows 从 [python.org](https://www.python.org/) 下载安装（勾选 Add to PATH）。

### 第 1 步：把整个 `video-distill` 文件夹拷到新机器

任意位置都行，比如 `~/Downloads/video-distill`。

### 第 2 步：跑安装脚本

```bash
# macOS / Linux
cd ~/Downloads/video-distill && bash install.sh

# Windows（双击或命令行）
install.bat
```

安装器自动：建包专属 venv（`~/.video-distill/venv`，升级不丢环境）→ 装 `yt-dlp` + `faster-whisper` + `imageio-ffmpeg` → 写配置 → 自检。**首次需联网**；国内 pip 慢会自动切清华镜像，YouTube/X 自动读系统代理。

> 装到自定义位置：`bash install.sh /path/to/skills`。

### 第 3 步：自检

```bash
python3 bootstrap/bootstrap.py --check
```

看到 yt-dlp 版本、ASR 状态、ffmpeg 路径都正常即可。

---

## 🔄 全链路工作流（六步）

![全链路工作流六步图](docs/images/workflow.png)

1. **提取文本素材** — 字幕优先，无字幕 ASR 兜底；BV 号/短链/本地稿均可
2. **完整性检查** — 试看片段识别，禁包装成全片；多 P 默认只处理第 1 个
3. **切片读取** — 长稿按字符切片防截断，并行读完，保留缓存原文
4. **专名核验 ★灵魂** — 同音错字逐条联网校正，断言/数字核实，严禁改缓存原始稿
5. **七块定式笔记** — 结构固定，转写稿不进正文，✅/⚠️ 标注可信状态
6. **关键帧（可选）** — 场景检测优先、静态图降级抽帧，先看画面再语义命名

---

## 💬 使用方式

### 在 WorkBuddy 里

把本目录放进 `~/.workbuddy/skills/` 后，直接说：

- 「总结这个视频并核验关键数据：`<链接>`」
- 「把这期播客整理成带时间轴的笔记：`<链接>`」
- 「提取这个视频的关键帧：`<链接>`」
- 「我导出了一份 transcript.txt，帮我整理成结构化总结」

### 也可以直接命令行

```bash
PY=~/.video-distill/venv/bin/python3      # Win: %USERPROFILE%\.video-distill\venv\Scripts\python.exe

# 抓取（生成占位稿 + 缓存文字稿）
$PY scripts/zw_summary.py "https://www.youtube.com/watch?v=xxxx"

# 本地文字稿零依赖整理
$PY scripts/zw_summary.py --transcript transcript.txt --title "标题"

# 切长稿 / 抽关键帧
$PY scripts/zw_summary.py --slice "<缓存路径>" --chunk-size 1600
$PY scripts/keyframes.py "<视频链接>" --format 137 --interval 60
```

---

## 🛡️ 固化的 12 条使用习惯

![12条使用习惯图](docs/images/habits.png)

从实战沉淀的硬规则，写在 `SKILL.md` 与 `references/habits.md`：

1. 写入前必备份到 `.backup-YYYY-MM-DD/`
2. 绝不删旧文件，新版本加版本号
3. 转写稿只存缓存、不进正文
4. 专名必联网核验（Cloud→Claude、鬼屋子→鬼谷子、batch→bash…）
5. 七块定式输出
6. ✅/⚠️ 事实对照，不把存疑说成事实
7. 代理与 Whisper 自动探测，不依赖固定路径
8. 长稿切片并行读，防单行截断
9. 只在含 `<!-- ZW_SUMMARY_STUB -->` 时覆盖占位稿
10. 关键帧场景优先，静态图降级按分钟抽
11. 语义命名先看画面、不凭直觉，保留原帧 + 联系表
12. 先 spec 后生成，不凭直觉改已沉淀文件

---

## 📁 目录结构

```
video-distill/
├── SKILL.md                    # skill 主文档：全链路 SOP + 12 条固化习惯
├── README.md                   # 本文件（GitHub 首页）
├── LICENSE                     # MIT 许可
├── .gitignore                  # 忽略缓存/venv/本机配置/备份
├── install.sh / install.bat    # 一键安装入口（目标已存在先备份）
├── bootstrap/
│   ├── bootstrap.py            # 跨平台依赖安装与自检核心
│   ├── requirements.txt        # yt-dlp + faster-whisper + imageio-ffmpeg
│   └── win_exclude.txt         # Windows 复制排除清单
├── scripts/
│   ├── zw_summary.py           # 主抓取脚本（官方 v1.3.0）
│   ├── probe_part.py           # 多 P 探测
│   ├── transcribe_part.py      # 多 P 并行转写
│   ├── keyframes.py            # 关键帧提取 + 联系表 + 语义命名辅助
│   └── zw_config.example.json  # 配置模板（安装时生成实际 json）
├── references/
│   ├── handoff.md              # 整理与证据状态规范（官方原版）
│   ├── habits.md               # 12 条固化使用习惯 + 实战错字库
│   └── douyin.md               # 抖音平台说明
├── templates/
│   └── note-template.md        # 七块定式笔记模板
└── docs/
    ├── README.zh-CN.md         # 图文并茂的中文说明文档
    ├── FILELIST.md             # GitHub 上传文件清单
    └── images/                 # 4 张 SVG 配图（矢量，可缩放）
        ├── workflow.svg
        ├── architecture.svg
        ├── install.svg
        └── habits.svg
```

---

## ❓ 常见问题

**无字幕视频转写失败？** 跑 `--check` 看 ASR 状态。faster-whisper 首次转写会自动下 `base` 模型（约 75MB）。零安装兜底：用通义听悟/飞书妙记导出文字稿走 `--transcript`。

**YouTube/X 超时？** 检查系统代理，或在 `scripts/zw_config.json` 的 `proxy` 填 `http://127.0.0.1:7897`。

**B站 412 / 无字幕？** 平台风控或未配登录态；稍后重试、补 Cookie，或导出字幕走 `--transcript`。

**缓存文件名对不上？** 脚本提示可能写 `transcript.txt`，X 平台实际落盘为 `.subtitle.txt`。用 `find scripts/audio -name "*<视频ID>*"` 确认真实文件名。

**升级/卸载？** 重装会先备份目标目录。卸载：`python bootstrap/bootstrap.py --uninstall`（只删专属 venv 与配置）。

---

## 🧠 为什么 Whisper 不做成单一 exe

Whisper 依赖 PyTorch（几百 MB~1GB），打成单文件体积大且跨机器易失败。本方案用 `faster-whisper`（CTranslate2 后端、无需 PyTorch，约 100MB + 模型按需下载），轻量且跨平台；yt-dlp 与 ffmpeg 都有静态二进制兜底，整体做到「装一次、之后离线可用」。

---

<p align="center">版本 1.0.0 · 作者 taipu · 基于 zw-summary v1.3.0 二次封装 · MIT License</p>
