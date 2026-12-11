#!/usr/bin/env bash
# video-distill 一键安装（macOS / Linux）
# 用法：bash install.sh  [目标skills目录，默认 ~/.workbuddy/skills]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${1:-${HOME}/.workbuddy/skills}"
SKILL_NAME="video-distill"
DEST="${TARGET}/${SKILL_NAME}"

echo "=== video-distill 安装 ==="
echo "包来源: ${SCRIPT_DIR}"
echo "安装到: ${DEST}"

# 找可用 Python（>=3.10）
PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1; then
    ver=$("$cand" -c 'import sys;print(sys.version_info[0]*10+sys.version_info[1])' 2>/dev/null || echo 0)
    if [ "$ver" -ge 310 ] 2>/dev/null; then PY="$cand"; break; fi
  fi
done
if [ -z "$PY" ]; then
  echo "❌ 未找到 Python 3.10+，请先安装 Python（brew install python@3.11 或系统包管理器）"
  exit 1
fi
echo "✓ 使用 Python: $PY ($($PY --version 2>&1))"

# 目标已存在则先备份（不删旧文件）
if [ -e "$DEST" ]; then
  BK="${DEST}.backup-$(date +%Y-%m-%d-%H%M%S)"
  echo "⚠️  目标已存在，先备份到: ${BK}"
  cp -R "$DEST" "$BK"
fi

# 复制包到目标（排除备份目录）
mkdir -p "$TARGET"
if command -v rsync >/dev/null 2>&1; then
  rsync -a --exclude '.backup-*' --exclude '__pycache__' --exclude '*.pyc' "${SCRIPT_DIR}/" "${DEST}/"
else
  cp -R "${SCRIPT_DIR}/." "${DEST}/"
fi

# 运行 bootstrap 安装依赖
echo "→ 安装依赖…"
"$PY" "${DEST}/bootstrap/bootstrap.py"

echo "=== 安装完成 ==="
echo "用法示例："
echo "  python ${DEST}/scripts/zw_summary.py '<视频链接>'"
echo "  python ${DEST}/bootstrap/bootstrap.py --check   # 自检"
