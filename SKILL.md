---
name: video-distill
display_name: 视频知识榨取
display_name_en: Video Knowledge Distill
description: 把视频/播客链接转成结构化中文知识笔记，并可抽取关键帧。B站视频只给 BV 号即可；支持 B站/YouTube/X(Twitter)/抖音/小宇宙链接与本地字幕/转写稿。字幕优先、无字幕自动 Whisper 兜底，输出元数据+简介原文+一句话总览+分段详解+核心观点+金句+事实对照表的七块笔记，专名联网核验、转录稿不进正文。当用户要求总结视频、提炼播客要点、转写字幕、截图关键帧、核验视频中事实说法时触发。一键安装依赖，可整包分发到新机器。
version: 1.0.0
author: taipu
allowed-tools: Bash, Read, Write, Edit, WebFetch, WebSearch
---

# video-distill（视频知识榨取 · 全链路）

把视频/播客链接变成「可追溯、高信息密度、经过核验」的简体中文知识笔记，并按需抽取关键帧。**这是把「视频抓取 → 转写 → 核验 → 七块笔记 → 关键帧」整条工作流固化的自包含 skill**，可整包拷到任意新机器，跑一次安装脚本即用。

> 动笔前先读 `@references/handoff.md`（观点归属/前提/核验状态）和 `@references/habits.md`（12 条固化习惯）。

---

## 零、新机器安装（只需一次）

```bash
# macOS / Linux
bash <包目录>/install.sh
# Windows
install.bat

# 自检（任何平台）
python <包目录>/bootstrap/bootstrap.py --check
```

安装器做三件事：建**包专属 venv**（`~/.video-distill/venv`，升级 skill 不丢环境）→ 装 `yt-dlp` + `faster-whisper` + `imageio-ffmpeg` → 写包内 `scripts/zw_config.json`（ASR 指向专属 venv，代理留空自动读系统）。首次需联网，**之后离线可用**。任何一步失败都如实报错，不伪造结果。

---

## 一、完整工作流（六步，全链路）

### 第 1 步：提取文本素材

```bash
python <skill目录>/scripts/zw_summary.py "<BV号 或 视频/播客链接>"
```
- 只给 BV 号即可；自动解析短链（b23.tv / v.douyin.com / xyzfm.link）、抓元数据、试看/多P预检、字幕优先、无字幕自动探测 ASR 转写。
- 默认模式：文字稿存缓存（`.subtitle.txt` / `.transcript.txt`），输出目录生成含 `<!-- ZW_SUMMARY_STUB -->` 的占位 Markdown，不消耗外部 API。
- 本地已有文字稿（零依赖）：
  ```bash
  python <skill目录>/scripts/zw_summary.py --transcript "<文字稿路径>" --title "<标题>"
  ```
- **注意**：脚本提示的缓存文件名可能写 `transcript.txt`，实际 X 平台落盘为 `.subtitle.txt`。找不到时用 `find <audio目录> -name "*<视频ID>*"` 确认真实文件名——这是已知的小不一致。

### 第 2 步：完整性检查（动笔前必看）

- 输出 `⚠️ 充电专属 / 音频时长显著短于标称` → 只覆盖试看片段，**禁止包装成完整总结**。
- 多P合集默认只处理第 1 个分P；探测其余分P用 `probe_part.py`，整段并行转写用 `transcribe_part.py --cache`。

### 第 3 步：读取长文字稿（防截断）

超 2000 字符的稿子直接 Read 会单行截断。用内置切片：
```bash
python <skill目录>/scripts/zw_summary.py --slice "<缓存文件路径>" --chunk-size 1600
```
并行批量读完所有分片（每轮 6–8 片），完整通读后再下笔；完成后清理临时切片，**保留缓存原文供复核**。

### 第 4 步：专名核验与事实核查（本 skill 的灵魂）

1. **专名必核验**：转录稿的同音错字、英文术语、人名项目名，结合上下文 + `WebSearch` 确认后再在正文修正。禁止盲目全局替换，**严禁修改缓存原始转写文件**。无法确证的当场标注「（转录不清）」。
   - 真实教训：Cloud→Claude、Germany→Gemini、祖父衍→主父偃、鬼屋子→鬼谷子、百合→捭阖、batch→bash、八官→八观、食人术→识人术。
2. **断言核验**：「某公司发布某模型」「某指标达某倍率」「某融资数字」联网核实；倍率核对口径，未证实的保留原话并在事实对照表标 ⚠️。
3. **播客时间轴**：访谈类先搜「节目名+嘉宾名」找官方 shownotes 原生章节，搜不到按逻辑分段，**不编造精确时间戳**。

### 第 5 步：按七块定式写入与交付

先 `Read` 输出文件：**仅当含 `<!-- ZW_SUMMARY_STUB -->` 时才覆盖**；已是正式总结则未经授权不覆盖。写入前按习惯①备份。正文统一简体中文，**不粘贴原始转写稿全文**，结构固定：

1. **元数据表**：平台、ID 与链接、标题、作者/嘉宾、时长、发布与整理日期、播放量、转录来源与覆盖范围（未知留缺，不补造）。
2. **简介原文**：引用块照抄原简介，与演讲者正片原话区分。
3. **一句话总览**：一段话交代核心问题与论证主线。
4. **分段详解**：按时间轴/逻辑主题分 `###`，保留数字、案例、原话、反问、前提；存疑点紧邻标明。
5. **核心观点**：8–12 条，每条可独立理解，保留归属与限定条件。
6. **金句摘录**：说话人原话，中文全角标点，标明归属。
7. **与公开资料对照**：两列「说法 | 核实结果」，每条以 ✅/⚠️ 开头；文末注整理日期、转录来源、原始字数、缓存路径。

写完读回检查，交付 Markdown 路径 + 要点概览；不得把占位稿报为完成。模板见 `@templates/note-template.md`。

### 第 6 步（可选）：关键帧截图

```bash
python <skill目录>/scripts/keyframes.py "<视频链接>" --format 137 --interval 60 --proxy http://127.0.0.1:7897
# 本地视频
python <skill目录>/scripts/keyframes.py --video "<本地视频>" --interval 60
```
- 先场景检测；静态信息图（帧数<5）自动降级为按分钟抽帧。
- 产出：`frame_XX.jpg`（原编号帧，**一律保留**）+ `contact_sheet.jpg`（联系表）+ `frames_meta.json`。
- **语义命名不硬编码**：先 `Read` 联系表看画面，再按 `分钟_年份_事件.jpg` 复制语义命名副本；绝不凭直觉猜年份/事件。详见 `@references/habits.md` 习惯⑪。

---

## 二、固化的 12 条使用习惯（摘要，详见 habits.md）

1. 写入前必备份到 `.backup-YYYY-MM-DD/`　2. 绝不删旧文件、新版本加版本号　3. 转录稿只存缓存不进正文　4. 专名必联网核验　5. 七块定式输出　6. ✅/⚠️ 事实对照、不把存疑说成事实　7. 代理/Whisper 自动探测不依赖固定路径　8. 长稿切片并行读防截断　9. 只在含 STUB 标记时覆盖占位稿　10. 关键帧场景优先、静态图降级按分钟抽　11. 语义命名先看画面不凭直觉、保留原帧+联系表　12. 先 spec 后生成、不凭直觉改已沉淀文件。

---

## 三、环境依赖

| 依赖 | 作用 | 安装 |
|---|---|---|
| Python 3.10+ | 运行全部脚本 | 系统安装，安装器会检测 |
| yt-dlp | 抓元数据/字幕、下载视频音频 | bootstrap 自动装 |
| faster-whisper | 无字幕视频 ASR 兜底（无需 PyTorch） | bootstrap 自动装，模型按需下载 |
| imageio-ffmpeg | ffmpeg 静态二进制兜底（抽音频/关键帧） | bootstrap 自动装 |
| ffmpeg（系统） | 同上，有则优先 | 可选，Homebrew/apt/系统安装 |

一切依赖状态用 `python bootstrap/bootstrap.py --check` 查看；无字幕视频失败时用零安装兜底：导出文字稿走 `--transcript`。

## 四、配置（可选）

`scripts/zw_config.json`（bootstrap 已自动生成，一般无需手改）：
- `whisper.python`：ASR 解释器绝对路径（指向专属 venv）
- `whisper.model`：`base`（均衡）/ `small`（中文专名更准、约翻倍耗时）
- `whisper.backend`：`auto` / `faster-whisper` / `openai-whisper`
- `proxy`：留空自动读系统与环境变量；仅访问 YouTube/X 用
- `output.dir`：笔记输出目录，留空为当前目录

## 五、边界与排错

- B站 412 / 无字幕：平台风控或未配登录态；稍后重试、补 Cookie、找同源播客，或走 `--transcript`。
- YouTube/X 超时：检查系统代理或配置 `proxy`。
- 缓存与清理：音频转写后自动删，仅留纯文本缓存；安装目录只读时回退 `~/.zw-summary/cache` 或临时目录。
- 卸载：`python bootstrap/bootstrap.py --uninstall`（只删专属 venv 与配置，包脚本需手动删整目录）。
