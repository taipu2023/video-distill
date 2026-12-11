# GitHub 上传文件清单

> 上传前对照本清单，确保「该传的齐全、不该传的一个不带」。

## ✅ 应上传文件（19 个）

### 根目录（6 个）

| 文件 | 作用 |
|---|---|
| `README.md` | GitHub 首页，含全部配图引用 |
| `SKILL.md` | skill 主文档：触发条件 + 全链路 SOP + 12 条习惯 |
| `LICENSE` | MIT 许可声明 |
| `.gitignore` | 忽略缓存/venv/本机配置/备份 |
| `install.sh` | macOS / Linux 一键安装入口 |
| `install.bat` | Windows 一键安装入口 |

### bootstrap/（3 个）

| 文件 | 作用 |
|---|---|
| `bootstrap.py` | 跨平台安装核心：探测→建 venv→装依赖→写配置→自检 |
| `requirements.txt` | 依赖清单：yt-dlp + faster-whisper + imageio-ffmpeg |
| `win_exclude.txt` | Windows 复制排除清单 |

### scripts/（5 个）

| 文件 | 作用 |
|---|---|
| `zw_summary.py` | 主抓取脚本（官方 v1.3.0，82KB） |
| `probe_part.py` | 多 P 合集探测 |
| `transcribe_part.py` | 多 P 并行转写 |
| `keyframes.py` | 关键帧提取 + 联系表 + 语义命名辅助 |
| `zw_config.example.json` | 配置模板（**不含**本机绝对路径与密钥） |

### references/（3 个）

| 文件 | 作用 |
|---|---|
| `handoff.md` | 整理与证据状态规范（官方原版） |
| `habits.md` | 12 条固化习惯 + 实战错字库 |
| `douyin.md` | 抖音平台说明 |

### templates/（1 个）

| 文件 | 作用 |
|---|---|
| `note-template.md` | 七块定式笔记模板 |

### docs/（1 个 + images/）

| 文件 | 作用 |
|---|---|
| `docs/README.zh-CN.md` | 图文并茂的中文说明文档（本仓库导览） |
| `docs/FILELIST.md` | 本文件 |
| `docs/images/architecture.svg` | 系统架构配图（矢量） |
| `docs/images/workflow.svg` | 六步工作流配图（矢量） |
| `docs/images/install.svg` | 安装三步配图（矢量） |
| `docs/images/habits.svg` | 12 条习惯配图（矢量） |

> 说明：`docs/images/*.png` 是 SVG 的渲染预览，可选上传（README 引用 `.png`，若只传 SVG 请把 README 中图片后缀改为 `.svg`）。建议两个格式都传，兼容性最好。

---

## 🚫 从不上传（已被 .gitignore 排除）

| 类别 | 典型文件 | 原因 |
|---|---|---|
| 本机配置 | `scripts/zw_config.json` | 含本机绝对路径、代理设置 |
| 虚拟环境 | `venv/` `whisper_venv/` | 体积大，由安装脚本重建 |
| 缓存 | `scripts/audio/`、`.subtitle.txt`、`.transcript.txt` | 转写原文与音频，可能含未公开内容 |
| 生成笔记 | 处理产出的 `.md`、`keyframes/` | 使用者自己的产物，非 skill 本体 |
| 备份 | `.backup-*/` | 本机备份，含旧版本 |
| Python 产物 | `__pycache__/`、`*.pyc` | 编译缓存 |
| 系统文件 | `.DS_Store`、`*.log` | 无意义 |

---

## 📤 上传方式（三选一）

**方式 A：解压压缩包后网页上传**
解压 `video-distill-v1.0.0.zip`，在 GitHub 新建 repo 后把上述 19 个文件拖入。

**方式 B：命令行**

```bash
cd video-distill
git init
git add .                 # .gitignore 会自动排除不该传的
git commit -m "feat: video-distill v1.0.0"
git remote add origin https://github.com/<你的用户名>/video-distill.git
git push -u origin main
```

**方式 C：直接上传 zip 到 Release**
GitHub 仓库 → Releases → 新建版本 → 把 zip 作为附件上传，适合作为「可下载安装包」分发。

> 提示：上传前用 `git status` 看一眼，确认没有 `zw_config.json`、`audio/`、`.backup-*` 混进来。
