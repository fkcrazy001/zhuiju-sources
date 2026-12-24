#!/usr/bin/env bash
# 把本目录发布到你的 GitHub 仓库（首次推送 / 之后更新都可用）
#
# 用法:
#   ./publish.sh https://github.com/fkcrazy001/zhuiju-sources.git
#   ./publish.sh git@github.com:fkcrazy001/zhuiju-sources.git
set -euo pipefail
cd "$(dirname "$0")"

REMOTE="${1:-}"
if [ -z "$REMOTE" ]; then
  echo "用法: ./publish.sh <GitHub 仓库地址>" >&2
  echo "示例: ./publish.sh git@github.com:someone/zhuiju-sources.git" >&2
  exit 1
fi

if [ ! -d .git ]; then
  git init -b main
fi

if git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin "$REMOTE"
else
  git remote add origin "$REMOTE"
fi

git add -A
if git diff --cached --quiet; then
  echo "没有需要提交的改动"
else
  git commit -m "sync: update zhuiju source generator $(date -u +%Y-%m-%dT%H:%M:%SZ)"
fi
git branch -M main
git push -u origin main

# 解析 owner/repo 用于打印 Pages 地址
slug="${REMOTE%.git}"
case "$slug" in
  git@github.com:*) slug="${slug#git@github.com:}" ;;
  https://github.com/*) slug="${slug#https://github.com/}" ;;
  http://github.com/*) slug="${slug#http://github.com/}" ;;
esac
owner="${slug%%/*}"
repo="${slug#*/}"
if [ "$repo" = "${owner}.github.io" ]; then
  base="https://${owner}.github.io"
else
  base="https://${owner}.github.io/${repo}"
fi

cat <<EOF

已推送到 $REMOTE

接下来（只需一次）:
  1. 确认仓库是公开的（Settings → General → Visibility = Public）
  2. 仓库 Settings → Pages → Build and deployment → Source 选 "GitHub Actions"
  3. Actions → "Sync zhuiju sources & deploy Pages" → Run workflow
  4. 成功后电视 WebHomeTV 填配置地址:
       透传: ${base}/zhuiju-vod-multi.json
       清洗: ${base}/zhuiju-vod-clean-multi.json
       直播: ${base}/zhuiju-live.json
EOF
